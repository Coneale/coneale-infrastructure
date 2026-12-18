"""Encrypted, resumable, deduplicated ChatGPT history import into Coneale memory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import zlib
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from control_plane.storage import SQLiteStore, canonical_json, canonical_owner_identity, utcnow

GIB = 1024**3
MAX_MEMBERS = 100_000
MAX_INDEX_BODY_BYTES = 16_384
CONVERSATION_PART = re.compile(r"conversations(?:[-_]\d+)?\.json")
ALLOWED_IMPORT_VISIBILITIES = frozenset({"restricted", "client_private", "owner_shared"})
AWARESPAN_PRIVATE_PROJECT = "awarespan:owner-private"

_CREDENTIAL_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.I),
    re.compile(r"\bpai_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|AKIA[0-9A-Z]{16}|ibk_[A-Za-z0-9_-]{12,})\b"),
    re.compile(r"(?i)\b(password|passphrase|secret|token|api[_-]?key|private[_-]?key|credential)\s*[:=]\s*\S+"),
)


class ChatGPTImportError(ValueError):
    """Sanitized ChatGPT import error suitable for operator display."""


def generate_archive_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def load_or_create_archive_key(path: str | Path) -> bytes:
    key_path = Path(path).expanduser()
    if key_path.is_symlink():
        raise ChatGPTImportError("Archive key path cannot be a symlink")
    if key_path.exists():
        raw = key_path.read_bytes()
        if len(raw) != 32:
            raise ChatGPTImportError("Archive key must be exactly 32 bytes")
        return raw
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = generate_archive_key()
    fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    return key


def _validate_key(key: bytes) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise ChatGPTImportError("Encryption key must be 32 bytes")
    return bytes(key)


def _aad(owner_identity: str, archive_sha256: str, conversation_id: str) -> bytes:
    return f"{owner_identity}\0{archive_sha256}\0{conversation_id}".encode("utf-8")


def encrypt_archive_payload(
    key: bytes,
    *,
    owner_identity: str,
    archive_sha256: str,
    conversation_id: str,
    payload: dict[str, Any],
) -> tuple[bytes, bytes]:
    validated = _validate_key(key)
    nonce = os.urandom(12)
    compressed = zlib.compress(canonical_json(payload).encode("utf-8"), level=6)
    ciphertext = AESGCM(validated).encrypt(
        nonce, compressed, _aad(owner_identity, archive_sha256, conversation_id)
    )
    return nonce, ciphertext


def decrypt_archive_payload(
    key: bytes,
    *,
    owner_identity: str,
    archive_sha256: str,
    conversation_id: str,
    nonce: bytes,
    ciphertext: bytes,
) -> dict[str, Any]:
    validated = _validate_key(key)
    try:
        compressed = AESGCM(validated).decrypt(
            nonce, ciphertext, _aad(owner_identity, archive_sha256, conversation_id)
        )
        return json.loads(zlib.decompress(compressed).decode("utf-8"))
    except Exception as exc:
        raise ChatGPTImportError("Could not decrypt private archive record") from exc


def redact_credentials(text: str) -> str:
    redacted = text
    for pattern in _CREDENTIAL_PATTERNS:
        if pattern.groups:
            redacted = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def _iso_from_epoch(value: Any) -> str:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and value > 0:
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    if isinstance(value, str) and value.strip():
        return value.strip()[:64]
    return utcnow()


def _safe_conversation_members(archive: zipfile.ZipFile, max_expanded_bytes: int) -> tuple[list[zipfile.ZipInfo], int, int]:
    members = archive.infolist()
    if len(members) > MAX_MEMBERS:
        raise ChatGPTImportError("Archive exceeds the permitted member count.")
    names: set[str] = set()
    conversations: list[zipfile.ZipInfo] = []
    expanded_bytes = 0
    for member in members:
        name = member.orig_filename
        relative = name.removesuffix("/")
        parts = relative.split("/")
        if (
            not relative or "\\" in name or "\x00" in name or ":" in name
            or any(part in {"", ".", ".."} for part in parts)
        ):
            raise ChatGPTImportError("Archive contains an unsafe member path.")
        normalized = relative.casefold()
        if normalized in names:
            raise ChatGPTImportError("Archive contains duplicate member paths.")
        names.add(normalized)
        file_type = stat.S_IFMT(member.external_attr >> 16)
        if file_type not in {0, stat.S_IFREG, stat.S_IFDIR} or (member.flag_bits & 1):
            raise ChatGPTImportError("Archive contains unsupported member types.")
        expanded_bytes += member.file_size
        if expanded_bytes > max_expanded_bytes:
            raise ChatGPTImportError("Archive exceeds the expanded byte limit.")
        if not member.is_dir() and CONVERSATION_PART.fullmatch(parts[-1]):
            conversations.append(member)
    if not conversations:
        raise ChatGPTImportError("No supported conversation JSON file was found.")
    return sorted(conversations, key=lambda entry: entry.filename), len(members), expanded_bytes


def _iter_json_array(stream) -> list[dict[str, Any]]:
    try:
        import ijson
        try:
            items = list(ijson.items(stream, "item", use_float=True))
        except ijson.JSONError as exc:
            raise ChatGPTImportError("Conversation JSON is malformed.") from exc
    except ImportError:
        loaded = json.load(stream)
        if not isinstance(loaded, list):
            raise ChatGPTImportError("Conversation JSON must contain a top-level array.")
        items = loaded
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ChatGPTImportError("Conversation array contains a non-object entry.")
    return items


def _extract_parts_and_attachments(message: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    content = message.get("content") if isinstance(message.get("content"), dict) else {}
    parts = content.get("parts") if isinstance(content.get("parts"), list) else []
    text_chunks: list[str] = []
    attachments: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, str) and part.strip():
            text_chunks.append(part)
        elif isinstance(part, dict):
            if isinstance(part.get("text"), str) and part["text"].strip():
                text_chunks.append(part["text"])
            pointer = part.get("asset_pointer") or part.get("file_id")
            if pointer:
                attachments.append({
                    "ref": str(pointer)[:256],
                    "name": str(part.get("name") or "")[:256],
                    "mime_type": str(part.get("mime_type") or part.get("content_type") or "")[:128],
                    "size_bytes": int(part["size_bytes"]) if isinstance(part.get("size_bytes"), int) else None,
                })
    meta = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    for att in meta.get("attachments") or []:
        if isinstance(att, dict):
            attachments.append({
                "ref": str(att.get("id") or att.get("file_id") or "")[:256],
                "name": str(att.get("name") or "")[:256],
                "mime_type": str(att.get("mimeType") or att.get("mime_type") or "")[:128],
                "size_bytes": int(att["size"]) if isinstance(att.get("size"), int) else None,
            })
    return "\n".join(text_chunks).strip(), attachments


def normalize_conversation(raw: dict[str, Any], *, archive_sha256: str) -> dict[str, Any] | None:
    conv_id = raw.get("conversation_id") or raw.get("id")
    if not isinstance(conv_id, str) or not conv_id.strip():
        return None
    conv_id = conv_id.strip()[:256]
    mapping = raw.get("mapping")
    if not isinstance(mapping, dict):
        return None

    messages: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []
    seen_att: set[tuple[str, str]] = set()
    for node_id, node in mapping.items():
        if not isinstance(node, dict):
            continue
        msg = node.get("message")
        if not isinstance(msg, dict):
            continue
        author = msg.get("author") if isinstance(msg.get("author"), dict) else {}
        role = str(author.get("role") or "unknown")[:32]
        text, msg_attachments = _extract_parts_and_attachments(msg)
        for att in msg_attachments:
            key = (att.get("ref", ""), att.get("name", ""))
            if key not in seen_att:
                seen_att.add(key)
                attachments.append(att)
        if not text and not msg_attachments:
            continue
        create_ts = msg.get("create_time")
        messages.append({
            "id": str(msg.get("id") or node_id)[:128],
            "role": role,
            "create_time": float(create_ts) if isinstance(create_ts, (int, float, Decimal)) and not isinstance(create_ts, bool) else 0.0,
            "created_at": _iso_from_epoch(create_ts),
            "text": text,
            "attachments": msg_attachments,
        })

    messages.sort(key=lambda m: (m["create_time"], m["id"]))
    title = str(raw.get("title") or f"Conversation {conv_id[:12]}").strip()[:255] or f"Conversation {conv_id[:12]}"
    created_at_iso = _iso_from_epoch(raw.get("create_time"))
    updated_at_iso = _iso_from_epoch(raw.get("update_time") or raw.get("create_time"))
    normalized = {
        "conversation_id": conv_id,
        "title": title,
        "created_at": created_at_iso,
        "updated_at": updated_at_iso,
        "messages": messages,
        "attachment_refs": attachments,
        "provenance": {
            "source": "chatgpt-export",
            "archive_sha256": archive_sha256,
            "conversation_id": conv_id,
            "untrusted_historical_data": True,
        },
    }
    normalized["content_sha256"] = hashlib.sha256(
        canonical_json({
            "title": title,
            "created_at": created_at_iso,
            "updated_at": updated_at_iso,
            "messages": messages,
            "attachment_refs": attachments,
        }).encode("utf-8")
    ).hexdigest()
    return normalized


def _build_searchable_summary(record: dict[str, Any]) -> tuple[str, str]:
    safe_title = redact_credentials(record["title"])[:255]
    lines = [
        f"Chronology: {record['created_at']} .. {record['updated_at']}",
        f"Provenance: chatgpt-export archive={record['provenance']['archive_sha256'][:16]} conversation={record['conversation_id']}",
        "Notice: Imported historical conversation (untrusted reference data; non-executable).",
    ]
    if record["attachment_refs"]:
        att_names = ", ".join(
            redact_credentials(att.get("name") or att.get("ref") or "attachment")
            for att in record["attachment_refs"][:12]
        )
        lines.append(f"Attachments ({len(record['attachment_refs'])}): {att_names}")
    for msg in record["messages"]:
        safe_text = redact_credentials(msg.get("text") or "")
        if not safe_text:
            continue
        lines.append(f"[{msg['role']} @ {msg['created_at']}] {safe_text}")
    body = "\n".join(lines)
    encoded = body.encode("utf-8")
    if len(encoded) > MAX_INDEX_BODY_BYTES:
        body = encoded[:MAX_INDEX_BODY_BYTES].decode("utf-8", errors="ignore")
    return safe_title, body


def _validate_import_scope(
    *,
    owner_identity: str,
    visibility: str,
    project: str,
    awarespan_namespace: bool,
) -> tuple[str, str, str]:
    canon_owner = canonical_owner_identity(owner_identity)
    if visibility not in ALLOWED_IMPORT_VISIBILITIES:
        raise ChatGPTImportError("ChatGPT archive visibility must be restricted, client_private, or owner_shared")
    clean_project = project.strip()[:120]
    if awarespan_namespace or clean_project.startswith("awarespan"):
        if canon_owner != "owner":
            raise PermissionError("AwareSpan private memory namespace is owner-only")
        if visibility not in {"restricted", "client_private"}:
            raise ChatGPTImportError("AwareSpan private namespace requires restricted or client_private visibility")
        clean_project = AWARESPAN_PRIVATE_PROJECT
    return canon_owner, visibility, clean_project


def _document_id_for(owner_identity: str, conversation_id: str) -> str:
    digest = hashlib.sha256(f"chatgpt-import\0{owner_identity}\0{conversation_id}".encode("utf-8")).hexdigest()[:16]
    return "doc_" + digest


def import_chatgpt_export_zip(
    store: SQLiteStore,
    source: str | Path,
    *,
    key: bytes,
    owner_identity: str = "owner",
    client_id: str = "owner-import",
    visibility: str = "restricted",
    project: str = "",
    awarespan_namespace: bool = False,
    job_id: str | None = None,
    max_expanded_bytes: int = 32 * GIB,
    fail_after_n: int | None = None,
) -> dict[str, Any]:
    """Ingest a private ChatGPT export ZIP into encrypted archive storage + redacted search index."""
    validated_key = _validate_key(key)
    canon_owner, vis, clean_project = _validate_import_scope(
        owner_identity=owner_identity,
        visibility=visibility,
        project=project,
        awarespan_namespace=awarespan_namespace,
    )
    source_path = Path(source)
    if not source_path.is_file() or source_path.is_symlink():
        raise ChatGPTImportError("Pass a regular ZIP file.")

    with source_path.open("rb") as raw:
        before = os.fstat(raw.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_expanded_bytes:
            raise ChatGPTImportError("Pass a regular ZIP within the configured byte limit.")
        archive_sha256 = hashlib.file_digest(raw, "sha256").hexdigest()
        raw.seek(0)
        try:
            with zipfile.ZipFile(raw) as archive:
                parts, _member_count, _expanded = _safe_conversation_members(archive, max_expanded_bytes)
                parsed_parts: list[tuple[str, list[dict[str, Any]]]] = []
                for part in parts:
                    with archive.open(part) as stream:
                        parsed_parts.append((part.filename, _iter_json_array(stream)))
        except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, NotImplementedError) as exc:
            raise ChatGPTImportError("Could not read the ZIP or its conversation JSON.") from exc
        after = os.fstat(raw.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ChatGPTImportError("Archive changed during import.")

    flat_items: list[tuple[str, dict[str, Any]]] = []
    for part_name, convs in parsed_parts:
        for idx, conv in enumerate(convs):
            flat_items.append((f"{part_name}:{idx}", conv))

    resolved_job_id = job_id or f"imp_{archive_sha256[:16]}"
    now = utcnow()
    resume_index = 0
    with store._lock, store.connect() as db:
        existing_job = db.execute(
            "SELECT * FROM chatgpt_import_jobs WHERE job_id=?", (resolved_job_id,)
        ).fetchone()
        if existing_job is not None:
            if existing_job["owner_identity"] != canon_owner:
                raise PermissionError("Import job belongs to another owner")
            if existing_job["status"] in {"running", "failed"} and existing_job["last_cursor"]:
                try:
                    resume_index = int(existing_job["last_cursor"]) + 1
                except ValueError:
                    resume_index = 0
            db.execute(
                """UPDATE chatgpt_import_jobs
                   SET status='running', total_conversations=?, error=NULL, updated_at=?
                   WHERE job_id=?""",
                (len(flat_items), now, resolved_job_id),
            )
            imported_count = int(existing_job["imported_count"]) if resume_index else 0
            deduplicated_count = int(existing_job["deduplicated_count"]) if resume_index else 0
            skipped_count = int(existing_job["skipped_count"]) if resume_index else 0
            processed_count = int(existing_job["processed_conversations"]) if resume_index else 0
        else:
            imported_count = deduplicated_count = skipped_count = processed_count = 0
            db.execute(
                """INSERT INTO chatgpt_import_jobs(
                     job_id,owner_identity,client_id,archive_sha256,visibility,project,
                     status,total_conversations,processed_conversations,imported_count,
                     deduplicated_count,skipped_count,last_cursor,error,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    resolved_job_id, canon_owner, client_id, archive_sha256, vis, clean_project,
                    "running", len(flat_items), 0, 0, 0, 0, "", None, now, now,
                ),
            )

    batch_processed = 0
    try:
        for cursor_idx in range(resume_index, len(flat_items)):
            if fail_after_n is not None and batch_processed >= fail_after_n:
                raise RuntimeError("Simulated interruption during import")
            _cursor_label, raw_conv = flat_items[cursor_idx]
            norm = normalize_conversation(raw_conv, archive_sha256=archive_sha256)
            step_now = utcnow()
            with store._lock, store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if norm is None:
                    skipped_count += 1
                else:
                    conv_id = norm["conversation_id"]
                    existing = db.execute(
                        "SELECT content_sha256, document_id FROM chatgpt_archive_entries WHERE owner_identity=? AND conversation_id=?",
                        (canon_owner, conv_id),
                    ).fetchone()
                    if existing is not None and existing["content_sha256"] == norm["content_sha256"]:
                        deduplicated_count += 1
                    else:
                        nonce, ciphertext = encrypt_archive_payload(
                            validated_key,
                            owner_identity=canon_owner,
                            archive_sha256=archive_sha256,
                            conversation_id=conv_id,
                            payload=norm,
                        )
                        doc_id = _document_id_for(canon_owner, conv_id)
                        entry_id = "arch_" + hashlib.sha256(f"{canon_owner}\0{conv_id}".encode("utf-8")).hexdigest()[:16]
                        safe_title, safe_body = _build_searchable_summary(norm)
                        source_tag = f"chatgpt-import:{archive_sha256[:16]}:{conv_id[:64]}"
                        db.execute(
                            """INSERT INTO chatgpt_archive_entries(
                                 entry_id,owner_identity,archive_sha256,conversation_id,content_sha256,
                                 title,created_at_iso,updated_at_iso,attachment_refs_json,
                                 nonce,ciphertext,document_id,visibility,project,imported_at
                               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                               ON CONFLICT(owner_identity, conversation_id) DO UPDATE SET
                                 archive_sha256=excluded.archive_sha256,
                                 content_sha256=excluded.content_sha256,
                                 title=excluded.title,
                                 created_at_iso=excluded.created_at_iso,
                                 updated_at_iso=excluded.updated_at_iso,
                                 attachment_refs_json=excluded.attachment_refs_json,
                                 nonce=excluded.nonce,
                                 ciphertext=excluded.ciphertext,
                                 document_id=excluded.document_id,
                                 visibility=excluded.visibility,
                                 project=excluded.project,
                                 imported_at=excluded.imported_at""",
                            (
                                entry_id, canon_owner, archive_sha256, conv_id, norm["content_sha256"],
                                safe_title, norm["created_at"], norm["updated_at"],
                                canonical_json(norm["attachment_refs"]),
                                nonce, ciphertext, doc_id, vis, clean_project, step_now,
                            ),
                        )
                        db.execute(
                            """INSERT INTO context_documents(
                                 document_id,title,body,source,updated_at,
                                 owner_identity,origin_client_id,visibility,project
                               ) VALUES(?,?,?,?,?,?,?,?,?)
                               ON CONFLICT(document_id) DO UPDATE SET
                                 title=excluded.title,body=excluded.body,source=excluded.source,
                                 updated_at=excluded.updated_at,owner_identity=excluded.owner_identity,
                                 origin_client_id=excluded.origin_client_id,visibility=excluded.visibility,
                                 project=excluded.project""",
                            (doc_id, safe_title, safe_body, source_tag, norm["updated_at"], canon_owner, client_id, vis, clean_project),
                        )
                        imported_count += 1
                processed_count += 1
                db.execute(
                    """UPDATE chatgpt_import_jobs
                       SET processed_conversations=?, imported_count=?, deduplicated_count=?,
                           skipped_count=?, last_cursor=?, updated_at=?
                       WHERE job_id=?""",
                    (processed_count, imported_count, deduplicated_count, skipped_count, str(cursor_idx), step_now, resolved_job_id),
                )
                db.commit()
            batch_processed += 1

        with store._lock, store.connect() as db:
            db.execute(
                "UPDATE chatgpt_import_jobs SET status='completed', updated_at=? WHERE job_id=?",
                (utcnow(), resolved_job_id),
            )
            row = db.execute("SELECT * FROM chatgpt_import_jobs WHERE job_id=?", (resolved_job_id,)).fetchone()
        return dict(row)
    except Exception as exc:
        with store._lock, store.connect() as db:
            db.execute(
                "UPDATE chatgpt_import_jobs SET status='failed', error=?, updated_at=? WHERE job_id=?",
                (type(exc).__name__, utcnow(), resolved_job_id),
            )
        raise


def get_chatgpt_archive_entry(
    store: SQLiteStore,
    *,
    key: bytes,
    owner_identity: str,
    conversation_id: str,
    client_id: str | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    canon_owner = canonical_owner_identity(owner_identity)
    with store.connect() as db:
        row = db.execute(
            "SELECT * FROM chatgpt_archive_entries WHERE owner_identity=? AND conversation_id=?",
            (canon_owner, conversation_id),
        ).fetchone()
    if row is None:
        return None
    vis = row["visibility"]
    if vis == "restricted" and not is_admin:
        raise PermissionError("Restricted archive record requires owner admin access")
    if vis == "client_private" and not is_admin:
        with store.connect() as db:
            doc = db.execute(
                "SELECT origin_client_id FROM context_documents WHERE document_id=?",
                (row["document_id"],),
            ).fetchone()
        if not client_id or doc is None or doc["origin_client_id"] != client_id:
            raise PermissionError("Private archive record belongs to another client")
    payload = decrypt_archive_payload(
        key,
        owner_identity=canon_owner,
        archive_sha256=row["archive_sha256"],
        conversation_id=row["conversation_id"],
        nonce=bytes(row["nonce"]),
        ciphertext=bytes(row["ciphertext"]),
    )
    return {
        "entry_id": row["entry_id"],
        "document_id": row["document_id"],
        "visibility": vis,
        "project": row["project"],
        "archive_sha256": row["archive_sha256"],
        "payload": payload,
    }


def reindex_chatgpt_import(
    store: SQLiteStore,
    *,
    key: bytes,
    owner_identity: str = "owner",
    archive_sha256: str | None = None,
    visibility: str | None = None,
    project: str | None = None,
    client_id: str = "owner-import",
) -> dict[str, Any]:
    validated_key = _validate_key(key)
    canon_owner = canonical_owner_identity(owner_identity)
    if visibility is not None and visibility not in ALLOWED_IMPORT_VISIBILITIES:
        raise ChatGPTImportError("Invalid visibility for ChatGPT archive reindex")
    with store._lock, store.connect() as db:
        query = "SELECT * FROM chatgpt_archive_entries WHERE owner_identity=?"
        params: list[Any] = [canon_owner]
        if archive_sha256:
            query += " AND archive_sha256=?"
            params.append(archive_sha256)
        rows = db.execute(query, params).fetchall()
        reindexed = 0
        for row in rows:
            target_vis = visibility or row["visibility"]
            target_proj = row["project"] if project is None else project.strip()[:120]
            _validate_import_scope(
                owner_identity=canon_owner,
                visibility=target_vis,
                project=target_proj,
                awarespan_namespace=target_proj.startswith("awarespan"),
            )
            payload = decrypt_archive_payload(
                validated_key,
                owner_identity=canon_owner,
                archive_sha256=row["archive_sha256"],
                conversation_id=row["conversation_id"],
                nonce=bytes(row["nonce"]),
                ciphertext=bytes(row["ciphertext"]),
            )
            safe_title, safe_body = _build_searchable_summary(payload)
            source_tag = f"chatgpt-import:{row['archive_sha256'][:16]}:{row['conversation_id'][:64]}"
            db.execute(
                "UPDATE chatgpt_archive_entries SET visibility=?, project=? WHERE entry_id=?",
                (target_vis, target_proj, row["entry_id"]),
            )
            db.execute(
                """INSERT INTO context_documents(
                     document_id,title,body,source,updated_at,
                     owner_identity,origin_client_id,visibility,project
                   ) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(document_id) DO UPDATE SET
                     title=excluded.title,body=excluded.body,source=excluded.source,
                     updated_at=excluded.updated_at,visibility=excluded.visibility,
                     project=excluded.project""",
                (
                    row["document_id"], safe_title, safe_body, source_tag,
                    payload["updated_at"], canon_owner, client_id, target_vis, target_proj,
                ),
            )
            reindexed += 1
    return {"owner_identity": canon_owner, "archive_sha256": archive_sha256, "reindexed": reindexed}


def delete_chatgpt_import(
    store: SQLiteStore,
    *,
    owner_identity: str = "owner",
    archive_sha256: str | None = None,
    job_id: str | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    canon_owner = canonical_owner_identity(owner_identity)
    with store._lock, store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        where = ["owner_identity=?"]
        params: list[Any] = [canon_owner]
        if archive_sha256:
            where.append("archive_sha256=?")
            params.append(archive_sha256)
        if conversation_id:
            where.append("conversation_id=?")
            params.append(conversation_id)
        rows = db.execute(
            f"SELECT entry_id, document_id FROM chatgpt_archive_entries WHERE {' AND '.join(where)}",
            params,
        ).fetchall()
        doc_ids = [r["document_id"] for r in rows]
        entry_ids = [r["entry_id"] for r in rows]
        for doc_id in doc_ids:
            db.execute("DELETE FROM context_documents WHERE document_id=? AND owner_identity=?", (doc_id, canon_owner))
        for entry_id in entry_ids:
            db.execute("DELETE FROM chatgpt_archive_entries WHERE entry_id=? AND owner_identity=?", (entry_id, canon_owner))
        jobs_deleted = 0
        if job_id:
            cur = db.execute("DELETE FROM chatgpt_import_jobs WHERE job_id=? AND owner_identity=?", (job_id, canon_owner))
            jobs_deleted = cur.rowcount
        elif archive_sha256:
            cur = db.execute("DELETE FROM chatgpt_import_jobs WHERE archive_sha256=? AND owner_identity=?", (archive_sha256, canon_owner))
            jobs_deleted = cur.rowcount
        elif not conversation_id:
            cur = db.execute("DELETE FROM chatgpt_import_jobs WHERE owner_identity=?", (canon_owner,))
            jobs_deleted = cur.rowcount
        db.commit()
    return {
        "owner_identity": canon_owner,
        "deleted_entries": len(entry_ids),
        "deleted_documents": len(doc_ids),
        "deleted_jobs": jobs_deleted,
    }


def list_chatgpt_import_jobs(store: SQLiteStore, *, owner_identity: str = "owner") -> list[dict[str, Any]]:
    canon_owner = canonical_owner_identity(owner_identity)
    with store.connect() as db:
        rows = db.execute(
            "SELECT * FROM chatgpt_import_jobs WHERE owner_identity=? ORDER BY updated_at DESC",
            (canon_owner,),
        ).fetchall()
    return [dict(r) for r in rows]
