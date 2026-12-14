import os
import stat
from types import SimpleNamespace

import pytest
from pai_mcp import server as m


def test_owner_soul_requires_only_context_read_and_never_uses_worker(monkeypatch, tmp_path):
    path = tmp_path / "SOUL.md"
    path.write_text("Owner preferences\n")
    monkeypatch.setattr(m, "OWNER_SOUL_PATH", path)
    monkeypatch.setattr(m, "client_capabilities", lambda: {"scopes": ["context:read"]})
    monkeypatch.setattr(m, "submit_task", lambda *args: pytest.fail("must not execute on a worker"))
    monkeypatch.setattr(m.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=2001))
    real_fstat = os.fstat
    monkeypatch.setattr(m.os, "fstat", lambda fd: SimpleNamespace(
        st_mode=stat.S_IFREG | 0o640, st_uid=0, st_gid=2001,
        st_size=path.stat().st_size))

    result = m.read_owner_soul()
    assert result["source"] == "/home/opc/.hermes-pi/SOUL.md"
    assert result["owner_preferences"] == "Owner preferences\n"
    assert len(result["sha256"]) == 64
    monkeypatch.setattr(m.os, "fstat", real_fstat)


def test_owner_soul_rejects_without_context_read(monkeypatch):
    monkeypatch.setattr(m, "client_capabilities", lambda: {"scopes": ["terminal:execute"]})
    with pytest.raises(PermissionError, match="context:read"):
        m.read_owner_soul()


def test_owner_soul_rejects_symlink(monkeypatch, tmp_path):
    target = tmp_path / "source"
    target.write_text("not the authoritative file")
    link = tmp_path / "SOUL.md"
    link.symlink_to(target)
    monkeypatch.setattr(m, "OWNER_SOUL_PATH", link)
    monkeypatch.setattr(m, "client_capabilities", lambda: {"scopes": ["context:read"]})
    with pytest.raises(OSError):
        m.read_owner_soul()


def test_owner_soul_accepts_bounded_current_profile_size(monkeypatch, tmp_path):
    path = tmp_path / "SOUL.md"
    path.write_bytes(b"x" * 14_106)
    monkeypatch.setattr(m, "OWNER_SOUL_PATH", path)
    monkeypatch.setattr(m, "client_capabilities", lambda: {"scopes": ["context:read"]})
    monkeypatch.setattr(m.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=2001))
    monkeypatch.setattr(m.os, "fstat", lambda fd: SimpleNamespace(
        st_mode=stat.S_IFREG | 0o640, st_uid=0, st_gid=2001,
        st_size=14_106))

    result = m.read_owner_soul()
    assert len(result["owner_preferences"].encode("utf-8")) == 14_106
    assert m.OWNER_SOUL_MAX_BYTES == 16_384


def test_owner_sync_helper_has_fixed_paths_and_bounded_source():
    from pathlib import Path
    helper = Path(__file__).resolve().parents[2] / "deployment/oracle/sync-owner-soul.py"
    source = helper.read_text()
    assert 'SOURCE = pathlib.Path("/home/opc/.hermes-pi/SOUL.md")' in source
    assert 'DESTINATION = pathlib.Path("/var/lib/pai-mcp/owner/SOUL.md")' in source
    assert "MAX_BYTES = 16_384" in source
    assert "O_NOFOLLOW" in source
    assert "st_nlink != 1" in source
    assert "os.replace(temp_name, DESTINATION)" in source
