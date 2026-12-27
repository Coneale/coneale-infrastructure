"""Tests for bounded, resumable, SHA-256-verified Beeper artifact transfers and acceptance flows."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid

import pytest

from integrations.beeper import cli_executor as m
from pai_mcp import integrations


def _configure_temp_state(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "IDEMPOTENCY_DB", tmp_path / "ops.sqlite3")
    monkeypatch.setattr(m, "ARTIFACT_DIR", tmp_path / "artifacts")


def test_resumable_chunked_upload_sha256_and_idempotent_delivery(monkeypatch, tmp_path):
    _configure_temp_state(monkeypatch, tmp_path)
    payload = (b"PDF-synthetic-document-" * 200)  # ~4.6 KiB
    file_sha = hashlib.sha256(payload).hexdigest()
    req_begin = str(uuid.uuid4())

    # Size bounds validation
    with pytest.raises(m.RequestError, match="between 1 byte and 6 MiB"):
        m.execute("begin_artifact_upload", {
            "filename": "doc.pdf", "total_bytes": 0, "sha256": file_sha, "request_id": req_begin,
        })
    with pytest.raises(m.RequestError, match="between 1 byte and 6 MiB"):
        m.execute("begin_artifact_upload", {
            "filename": "doc.pdf", "total_bytes": m.MAX_FILE + 1, "sha256": file_sha, "request_id": req_begin,
        })

    # Begin upload with 1024-byte chunks
    started = m.execute("begin_artifact_upload", {
        "filename": "../nested/report.pdf",
        "mime_type": "application/pdf",
        "total_bytes": len(payload),
        "sha256": file_sha,
        "chunk_size": 1024,
        "request_id": req_begin,
        "owner_client_id": "client-a",
    })
    aid = started["artifact_id"]
    total_chunks = started["total_chunks"]
    assert total_chunks == (len(payload) + 1023) // 1024
    assert started["status"] == "staging"

    # Upload first two chunks, then simulate interruption and resume
    for idx in range(2):
        chunk = payload[idx * 1024:(idx + 1) * 1024]
        up = m.execute("upload_artifact_chunk", {
            "artifact_id": aid,
            "chunk_index": idx,
            "content_base64": base64.b64encode(chunk).decode("ascii"),
            "chunk_sha256": hashlib.sha256(chunk).hexdigest(),
            "owner_client_id": "client-a",
        })
        assert up["status"] == "staging"

    resumed = m.execute("begin_artifact_upload", {
        "filename": "../nested/report.pdf",
        "mime_type": "application/pdf",
        "total_bytes": len(payload),
        "sha256": file_sha,
        "chunk_size": 1024,
        "request_id": req_begin,
        "owner_client_id": "client-a",
    })
    assert resumed["resumed"] is True
    assert resumed["artifact_id"] == aid
    assert resumed["received_chunks"] == [0, 1]
    assert resumed["missing_chunks"] == list(range(2, total_chunks))

    # Another client cannot access or upload to client-a's artifact
    with pytest.raises(m.RequestError, match="another owner client"):
        m.execute("upload_artifact_chunk", {
            "artifact_id": aid,
            "chunk_index": 2,
            "content_base64": base64.b64encode(payload[2048:3072]).decode("ascii"),
            "chunk_sha256": hashlib.sha256(payload[2048:3072]).hexdigest(),
            "owner_client_id": "client-b",
        })

    # Upload remaining chunks
    for idx in resumed["missing_chunks"]:
        chunk = payload[idx * 1024:(idx + 1) * 1024]
        last = m.execute("upload_artifact_chunk", {
            "artifact_id": aid,
            "chunk_index": idx,
            "content_base64": base64.b64encode(chunk).decode("ascii"),
            "chunk_sha256": hashlib.sha256(chunk).hexdigest(),
            "owner_client_id": "client-a",
        })
    assert last["status"] == "ready"
    assert last["sha256"] == file_sha

    # Send assembled artifact with reply_to and verify idempotent replay
    cli_calls = []

    def fake_run(argv, timeout=60, binary=False):
        cli_calls.append(argv)
        return json.dumps({"messageID": "msg-art-1"}).encode("utf-8")

    monkeypatch.setattr(m, "_run", fake_run)
    send_req = str(uuid.uuid4())
    sent = m.execute("send_artifact", {
        "artifact_id": aid,
        "chat_id": "!self:beeper.local",
        "caption": "Synthetic PDF delivery",
        "reply_to": "msg-parent-1",
        "request_id": send_req,
        "owner_client_id": "client-a",
    })
    assert sent["accepted"] is True
    assert sent["sha256"] == file_sha
    assert sent["byte_length"] == len(payload)
    assert sent["message_id"] == "msg-art-1"
    assert any(a == "--reply-to=msg-parent-1" for a in cli_calls[0])
    assert any(a == "--filename=report.pdf" for a in cli_calls[0])
    # Staged files are cleaned up after delivery
    assert not (tmp_path / "artifacts" / aid).exists()

    # Replay with same request_id returns cached result without calling _run again
    replayed = m.execute("send_artifact", {
        "artifact_id": aid,
        "chat_id": "!self:beeper.local",
        "caption": "Synthetic PDF delivery",
        "reply_to": "msg-parent-1",
        "request_id": send_req,
        "owner_client_id": "client-a",
    })
    assert replayed["duplicate_request"] is True
    assert replayed["message_id"] == "msg-art-1"
    assert len(cli_calls) == 1


def test_assembled_file_sha256_mismatch_fails_and_cleans_up(monkeypatch, tmp_path):
    _configure_temp_state(monkeypatch, tmp_path)
    payload = b"PNG-synthetic-image-" * 100
    wrong_sha = "0" * 64
    started = m.execute("begin_artifact_upload", {
        "filename": "img.png",
        "mime_type": "image/png",
        "total_bytes": len(payload),
        "sha256": wrong_sha,
        "chunk_size": 1024,
        "request_id": str(uuid.uuid4()),
        "owner_client_id": "client-a",
    })
    aid = started["artifact_id"]
    for idx in range(started["total_chunks"] - 1):
        c = payload[idx * 1024:(idx + 1) * 1024]
        m.execute("upload_artifact_chunk", {
            "artifact_id": aid, "chunk_index": idx,
            "content_base64": base64.b64encode(c).decode("ascii"),
            "chunk_sha256": hashlib.sha256(c).hexdigest(),
            "owner_client_id": "client-a",
        })
    last_idx = started["total_chunks"] - 1
    last_c = payload[last_idx * 1024:]
    with pytest.raises(m.RequestError, match="Assembled artifact SHA-256 mismatch"):
        m.execute("upload_artifact_chunk", {
            "artifact_id": aid, "chunk_index": last_idx,
            "content_base64": base64.b64encode(last_c).decode("ascii"),
            "chunk_sha256": hashlib.sha256(last_c).hexdigest(),
            "owner_client_id": "client-a",
        })
    assert not (tmp_path / "artifacts" / aid).exists()


def test_stage_attachment_chunked_download_expiry_and_cleanup(monkeypatch, tmp_path):
    _configure_temp_state(monkeypatch, tmp_path)
    raw_img = b"\x89PNG\r\n\x1a\n" + b"image-bytes-" * 200
    expected_sha = hashlib.sha256(raw_img).hexdigest()
    dl_calls = 0

    def fake_run(argv, timeout=60, binary=False):
        nonlocal dl_calls
        dl_calls += 1
        assert binary is True
        return raw_img

    monkeypatch.setattr(m, "_run", fake_run)
    staged = m.execute("stage_attachment", {
        "url": "mxc://beeper.local/media123",
        "chunk_size": 1024,
        "ttl_seconds": 120,
        "owner_client_id": "client-a",
    })
    aid = staged["artifact_id"]
    assert staged["sha256"] == expected_sha
    assert staged["byte_length"] == len(raw_img)
    assert dl_calls == 1

    # Re-staging same URL for same owner hits cache
    cached = m.execute("stage_attachment", {
        "url": "mxc://beeper.local/media123",
        "chunk_size": 1024,
        "owner_client_id": "client-a",
    })
    assert cached["cached"] is True and cached["artifact_id"] == aid
    assert dl_calls == 1

    # Cross-client read is forbidden
    with pytest.raises(m.RequestError, match="another owner client"):
        m.execute("read_artifact_chunk", {"artifact_id": aid, "chunk_index": 0, "owner_client_id": "client-b"})

    # Reassemble downloaded chunks and verify SHA-256
    buf = bytearray()
    for idx in range(staged["total_chunks"]):
        part = m.execute("read_artifact_chunk", {"artifact_id": aid, "chunk_index": idx, "owner_client_id": "client-a"})
        chunk = base64.b64decode(part["content_base64"])
        assert hashlib.sha256(chunk).hexdigest() == part["chunk_sha256"]
        buf.extend(chunk)
    assert hashlib.sha256(bytes(buf)).hexdigest() == expected_sha

    # Cleanup removes staged file
    cleaned = m.execute("cleanup_artifact", {"artifact_id": aid, "owner_client_id": "client-a"})
    assert cleaned["status"] == "deleted"
    assert not (tmp_path / "artifacts" / aid).exists()

    # Expiry check purges expired artifact automatically
    staged2 = m.execute("stage_attachment", {
        "url": "mxc://beeper.local/media456",
        "ttl_seconds": 60,
        "owner_client_id": "client-a",
    })
    aid2 = staged2["artifact_id"]
    monkeypatch.setattr(m.time, "time", lambda: staged2["expires_at"] + 10)
    with pytest.raises(m.RequestError, match="not found|expired"):
        m.execute("read_artifact_chunk", {"artifact_id": aid2, "chunk_index": 0, "owner_client_id": "client-a"})
    assert not (tmp_path / "artifacts" / aid2).exists()


def test_mcp_wrapper_enforces_beeper_write_and_injects_owner_client_id(monkeypatch):
    seen = []

    def fake_ssh(tool, arguments, *, timeout_seconds):
        seen.append((tool, arguments))
        return {"ok": True}

    monkeypatch.setattr(integrations, "_beeper_executor_ready", lambda: True)
    monkeypatch.setattr(integrations, "_beeper_ssh_call", fake_ssh)

    # Read-only client cannot call send_message, send_artifact, or begin_artifact_upload
    with pytest.raises(PermissionError, match="Beeper write scope required"):
        asyncio.run(integrations.call_beeper_write(
            "send_artifact",
            {"artifact_id": "art_" + "a" * 24, "chat_id": "!self", "request_id": str(uuid.uuid4())},
            {"beeper:read"},
            owner_client_id="client-a",
        ))

    # Caller-supplied owner_client_id is overwritten by authenticated server client_id
    asyncio.run(integrations.call_readonly(
        "beeper",
        "stage_attachment",
        {"url": "mxc://beeper/1", "owner_client_id": "spoofed-client"},
        {"beeper:read"},
        owner_client_id="real-client-a",
    ))
    assert seen[-1][1]["owner_client_id"] == "real-client-a"

    # Authorized write with reply_to passes through cleanly
    req_id = str(uuid.uuid4())
    asyncio.run(integrations.call_beeper_write(
        "send_message",
        {"chat_id": "!self:beeper.local", "text": "Synthetic reply", "reply_to": "msg-1", "request_id": req_id},
        {"beeper:write"},
        owner_client_id="real-client-a",
    ))
    assert seen[-1][0] == "send_message"
    assert seen[-1][1]["reply_to"] == "msg-1"
