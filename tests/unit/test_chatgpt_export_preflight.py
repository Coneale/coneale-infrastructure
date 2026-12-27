import hashlib
import json
import zipfile

import pytest

pytest.importorskip("ijson")

from tools.chatgpt_export.preflight import ExportError, inspect_export


def test_preflight_counts_shards_branches_and_duplicates(tmp_path):
    archive_path = tmp_path / "export.zip"
    conversation = {
        "conversation_id": "synthetic-id",
        "mapping": {
            "root": {"message": None, "children": ["left", "right"]},
            "left": {"message": {"content": {"parts": ["sample private text"]}}, "children": []},
            "right": {"message": {"content": {"parts": ["another branch"]}}, "children": []},
        },
    }
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations-001.json", json.dumps([conversation]))
        archive.writestr("conversations-002.json", json.dumps([conversation, {"mapping": {}}]))
        archive.writestr("synthetic-attachment.txt", "attachment")
    summary = inspect_export(archive_path)
    assert summary.archive_sha256 == hashlib.sha256(archive_path.read_bytes()).hexdigest()
    assert summary.member_count == 3
    assert summary.conversation_files == 2
    assert summary.conversations == 3
    assert summary.messages == 4
    assert summary.branch_points == 2
    assert summary.duplicate_conversation_ids == 1
    assert summary.conversations_missing_id == 1
    assert "private text" not in repr(summary)


@pytest.mark.parametrize("member", ["../outside", "nested/../escape", "/absolute", "C:/drive"])
def test_preflight_rejects_unsafe_paths(tmp_path, member):
    archive_path = tmp_path / "export.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("conversations.json", "[]")
        archive.writestr(member, "")
    with pytest.raises(ExportError, match="unsafe member path"):
        inspect_export(archive_path)


def test_preflight_checks_expanded_size_and_schema(tmp_path):
    archive_path = tmp_path / "export.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("conversations.json", json.dumps({"unexpected_key": "a" * 5000}))
    with pytest.raises(ExportError, match="expanded byte limit"):
        inspect_export(archive_path, max_expanded_bytes=1000)
    with pytest.raises(ExportError, match="top-level array"):
        inspect_export(archive_path)
