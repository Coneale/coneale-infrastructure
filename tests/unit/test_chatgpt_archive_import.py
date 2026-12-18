"""Tests for encrypted, resumable, deduplicated ChatGPT history import and AwareSpan isolation."""

from __future__ import annotations

import hashlib
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from control_plane.chatgpt_import import (
    AWARESPAN_PRIVATE_PROJECT,
    ChatGPTImportError,
    delete_chatgpt_import,
    generate_archive_key,
    get_chatgpt_archive_entry,
    import_chatgpt_export_zip,
    list_chatgpt_import_jobs,
    load_or_create_archive_key,
    reindex_chatgpt_import,
)
from control_plane.storage import SQLiteStore


def _make_export_zip(path, conversations_by_part: dict[str, list[dict]]) -> str:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, convs in conversations_by_part.items():
            archive.writestr(name, json.dumps(convs))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sample_conversation(conv_id: str, title: str, text: str, *, ts: float = 1730000000.0) -> dict:
    return {
        "conversation_id": conv_id,
        "title": title,
        "create_time": ts,
        "update_time": ts + 120.0,
        "mapping": {
            "root": {"message": None, "children": ["m1"]},
            "m1": {
                "message": {
                    "id": "m1",
                    "author": {"role": "user"},
                    "create_time": ts + 10.0,
                    "content": {"parts": [text, {"asset_pointer": "file-service://file-abc123", "name": "notes.pdf", "mime_type": "application/pdf", "size_bytes": 4096}]},
                    "metadata": {"attachments": [{"id": "att-1", "name": "diagram.png", "mimeType": "image/png", "size": 1024}]},
                },
                "children": ["m2"],
            },
            "m2": {
                "message": {
                    "id": "m2",
                    "author": {"role": "assistant"},
                    "create_time": ts + 60.0,
                    "content": {"parts": ["Response acknowledging historical context."]},
                },
                "children": [],
            },
        },
    }


def test_encrypted_import_redacts_credentials_and_enforces_visibility(tmp_path):
    store = SQLiteStore(str(tmp_path / "mem.sqlite3"))
    key = load_or_create_archive_key(tmp_path / "archive.key")
    zip_path = tmp_path / "export.zip"
    secret_tok = "sk-testsecretvalue1234567890"
    bearer_tok = "Bearer supersecretbearertoken123456"
    c1 = _sample_conversation(
        "conv-secret-1",
        "Architecture planning",
        f"Discuss Coneale topology. Do not leak {secret_tok} or {bearer_tok} or password=mysecretpw.",
    )
    archive_sha = _make_export_zip(zip_path, {"conversations-001.json": [c1]})

    res = import_chatgpt_export_zip(
        store,
        zip_path,
        key=key,
        owner_identity="owner",
        client_id="client-a",
        visibility="restricted",
    )
    assert res["status"] == "completed"
    assert res["imported_count"] == 1
    assert res["archive_sha256"] == archive_sha

    # Verify ciphertext in SQLite does not expose plaintext conversation text.
    with store.connect() as db:
        raw_row = db.execute("SELECT ciphertext, nonce FROM chatgpt_archive_entries WHERE conversation_id='conv-secret-1'").fetchone()
    assert raw_row is not None
    assert b"Coneale topology" not in bytes(raw_row["ciphertext"])

    # Credentials must never be searchable in context_documents.
    assert store.query_context(secret_tok, 10, client_id="client-a", user_identity="owner", is_admin=True) == []
    assert store.query_context("mysecretpw", 10, client_id="client-a", user_identity="owner", is_admin=True) == []

    # Admin owner can retrieve both redacted index and decrypted archive entry with attachments + provenance.
    hits = store.query_context("Coneale topology", 10, client_id="client-a", user_identity="owner", is_admin=True)
    assert len(hits) == 1
    assert "[REDACTED]" in hits[0]["snippet"]
    assert secret_tok not in hits[0]["snippet"]
    assert "untrusted reference data" in hits[0]["snippet"].lower()

    # External-brain (is_admin=False) cannot see restricted archive documents.
    assert store.query_context("Coneale topology", 10, client_id="ext-1", user_identity="owner", is_admin=False) == []
    with pytest.raises(PermissionError):
        get_chatgpt_archive_entry(store, key=key, owner_identity="owner", conversation_id="conv-secret-1", client_id="ext-1", is_admin=False)

    # Decrypted archive entry has chronology, provenance, and attachment references; wrong key fails.
    decrypted = get_chatgpt_archive_entry(store, key=key, owner_identity="owner", conversation_id="conv-secret-1", is_admin=True)
    assert decrypted is not None
    assert decrypted["payload"]["provenance"]["archive_sha256"] == archive_sha
    assert len(decrypted["payload"]["attachment_refs"]) == 2
    assert len(decrypted["payload"]["messages"]) == 2
    with pytest.raises(ChatGPTImportError, match="decrypt"):
        get_chatgpt_archive_entry(store, key=generate_archive_key(), owner_identity="owner", conversation_id="conv-secret-1", is_admin=True)


def test_decimal_epoch_timestamps_produce_deterministic_dedup_hash():
    from decimal import Decimal
    from control_plane.chatgpt_import import normalize_conversation

    raw_float = _sample_conversation("conv-dec", "Decimal test", "Body", ts=1730000000.0)
    raw_dec = _sample_conversation("conv-dec", "Decimal test", "Body", ts=1730000000.0)
    raw_dec["create_time"] = Decimal("1730000000.0")
    raw_dec["update_time"] = Decimal("1730000120.0")
    raw_dec["mapping"]["m1"]["message"]["create_time"] = Decimal("1730000010.0")
    raw_dec["mapping"]["m2"]["message"]["create_time"] = Decimal("1730000060.0")
    n1 = normalize_conversation(raw_float, archive_sha256="a" * 64)
    n2 = normalize_conversation(raw_dec, archive_sha256="a" * 64)
    assert n1["content_sha256"] == n2["content_sha256"]
    assert n1["created_at"] == n2["created_at"]


def test_resumable_deduplicated_import_and_restart_recovery(tmp_path):
    store = SQLiteStore(str(tmp_path / "resume.sqlite3"))
    key = generate_archive_key()
    zip_path = tmp_path / "export.zip"
    c1 = _sample_conversation("conv-1", "First chat", "Alpha synthetic memory")
    c2 = _sample_conversation("conv-2", "Second chat", "Beta synthetic memory", ts=1730001000.0)
    c3 = _sample_conversation("conv-3", "Third chat", "Gamma synthetic memory", ts=1730002000.0)
    _make_export_zip(zip_path, {"conversations-001.json": [c1, c2], "conversations-002.json": [c3]})

    # Interrupt after importing 1 conversation.
    with pytest.raises(RuntimeError, match="Simulated interruption"):
        import_chatgpt_export_zip(
            store, zip_path, key=key, visibility="client_private", client_id="client-x", fail_after_n=1
        )
    jobs = list_chatgpt_import_jobs(store, owner_identity="owner")
    assert len(jobs) == 1
    assert jobs[0]["status"] == "failed"
    assert jobs[0]["processed_conversations"] == 1
    assert jobs[0]["imported_count"] == 1

    # Reopen SQLiteStore (simulating restart) and resume the same archive import.
    reopened = SQLiteStore(str(tmp_path / "resume.sqlite3"))
    resumed = import_chatgpt_export_zip(
        reopened, zip_path, key=key, visibility="client_private", client_id="client-x"
    )
    assert resumed["status"] == "completed"
    assert resumed["processed_conversations"] == 3
    assert resumed["imported_count"] == 3
    assert resumed["deduplicated_count"] == 0

    # Re-importing identical export deduplicates all 3 conversations without duplicating docs.
    dedup = import_chatgpt_export_zip(
        reopened, zip_path, key=key, visibility="client_private", client_id="client-x", job_id="imp_dedup_check"
    )
    assert dedup["imported_count"] == 0
    assert dedup["deduplicated_count"] == 3
    hits = reopened.query_context("synthetic memory", 10, client_id="client-x", user_identity="owner", is_admin=False)
    assert len(hits) == 3
    # Other client cannot see client_private imported conversations.
    assert reopened.query_context("synthetic memory", 10, client_id="client-y", user_identity="owner", is_admin=False) == []


def test_awarespan_isolation_reindex_deletion_and_malformed_archives(tmp_path):
    store = SQLiteStore(str(tmp_path / "awarespan.sqlite3"))
    key = generate_archive_key()
    zip_path = tmp_path / "export.zip"
    c1 = _sample_conversation("conv-aw-1", "Private AwareSpan research", "Isolated owner notes on model evaluation")
    archive_sha = _make_export_zip(zip_path, {"conversations.json": [c1]})

    # Non-owner and shared visibilities are blocked from AwareSpan private namespace.
    with pytest.raises(PermissionError):
        import_chatgpt_export_zip(store, zip_path, key=key, owner_identity="collaborator", awarespan_namespace=True)
    with pytest.raises(ChatGPTImportError, match="restricted or client_private"):
        import_chatgpt_export_zip(store, zip_path, key=key, owner_identity="owner", visibility="owner_shared", awarespan_namespace=True)

    res = import_chatgpt_export_zip(
        store, zip_path, key=key, owner_identity="owner", client_id="owner-cli",
        visibility="client_private", awarespan_namespace=True,
    )
    assert res["project"] == AWARESPAN_PRIVATE_PROJECT

    # Owner client can retrieve; other clients and anonymous queries cannot.
    assert len(store.query_context("model evaluation", 10, client_id="owner-cli", user_identity="owner", is_admin=False)) == 1
    assert store.query_context("model evaluation", 10, client_id="other-cli", user_identity="owner", is_admin=False) == []
    assert store.query_context("model evaluation", 10) == []

    # Reindex to restricted without needing the original ZIP.
    zip_path.unlink()
    reindexed = reindex_chatgpt_import(store, key=key, owner_identity="owner", archive_sha256=archive_sha, visibility="restricted")
    assert reindexed["reindexed"] == 1
    assert store.query_context("model evaluation", 10, client_id="owner-cli", user_identity="owner", is_admin=False) == []
    assert len(store.query_context("model evaluation", 10, client_id="owner-cli", user_identity="owner", is_admin=True)) == 1

    # Delete removes both encrypted entries and searchable documents.
    deleted = delete_chatgpt_import(store, owner_identity="owner", archive_sha256=archive_sha)
    assert deleted["deleted_entries"] == 1
    assert deleted["deleted_documents"] == 1
    assert store.query_context("model evaluation", 10, client_id="owner-cli", user_identity="owner", is_admin=True) == []
    assert get_chatgpt_archive_entry(store, key=key, owner_identity="owner", conversation_id="conv-aw-1", is_admin=True) is None

    # Malformed archives fail safely.
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.json", "[]")
    with pytest.raises(ChatGPTImportError, match="unsafe member path"):
        import_chatgpt_export_zip(store, bad_zip, key=key)

    bad_json_zip = tmp_path / "bad_json.zip"
    with zipfile.ZipFile(bad_json_zip, "w") as zf:
        zf.writestr("conversations.json", "{not-an-array")
    with pytest.raises(ChatGPTImportError):
        import_chatgpt_export_zip(store, bad_json_zip, key=key)


def test_context_imports_api_routes_enforce_admin_and_delete(tmp_path, monkeypatch):
    import personal_ai_api.auth.middleware as middleware
    from personal_ai_api.server.app import app

    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "api.sqlite3"))
    store = SQLiteStore(str(tmp_path / "api.sqlite3"))
    monkeypatch.setattr("control_plane.storage._store", store)
    monkeypatch.setattr("control_plane.storage._store_path", str(tmp_path / "api.sqlite3"))
    monkeypatch.setattr(middleware, "token_manager", store)

    admin_tok = store.issue_token("admin-cli", "admin", "owner", {"context:read", "context:write", "nodes:admin"})
    ext_tok = store.issue_token("ext-cli", "external-brain", "owner", {"context:read", "context:write"})

    key = generate_archive_key()
    zip_path = tmp_path / "api_export.zip"
    archive_sha = _make_export_zip(zip_path, {"conversations.json": [_sample_conversation("c-api-1", "API import", "Synthetic API memory")]})
    import_chatgpt_export_zip(store, zip_path, key=key, owner_identity="owner", client_id="admin-cli", visibility="restricted")

    with TestClient(app) as client:
        assert client.get("/v1/context/imports", headers={"Authorization": f"Bearer {ext_tok}"}).status_code == 403
        listed = client.get("/v1/context/imports", headers={"Authorization": f"Bearer {admin_tok}"})
        assert listed.status_code == 200
        assert listed.json()["count"] == 1

        q_ext = client.post("/v1/context/query", headers={"Authorization": f"Bearer {ext_tok}"}, json={"query": "Synthetic API memory"})
        assert q_ext.status_code == 200
        assert q_ext.json()["results"] == []

        q_adm = client.post("/v1/context/query", headers={"Authorization": f"Bearer {admin_tok}"}, json={"query": "Synthetic API memory"})
        assert q_adm.status_code == 200
        assert len(q_adm.json()["results"]) == 1

        deleted = client.delete(f"/v1/context/imports/{archive_sha}", headers={"Authorization": f"Bearer {admin_tok}"})
        assert deleted.status_code == 200
        assert deleted.json()["deleted_entries"] == 1
        assert client.post("/v1/context/query", headers={"Authorization": f"Bearer {admin_tok}"}, json={"query": "Synthetic API memory"}).json()["results"] == []
