import base64
import hashlib
import pytest
from integrations.files import transfers as t


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def transfer(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(t, "ROOTS", {"workspace": root})

    def call(
        action,
        *,
        principal="client-a:node-1",
        scopes=("files:read", "files:write"),
        now=100,
        **kw,
    ):
        return t.operate(
            {"action": action, **kw},
            principal,
            scopes,
            state=tmp_path / "state",
            now=now,
        )

    return root, call, tmp_path / "state"


def begin(call, data, path="fixture.bin"):
    return call(
        "begin",
        direction="upload",
        root="workspace",
        path=path,
        size=len(data),
        sha256=sha(data),
    )["transfer_id"]


def chunk(call, tid, data, offset=0, **kw):
    return call(
        "chunk",
        transfer_id=tid,
        offset=offset,
        data=base64.b64encode(data).decode(),
        sha256=sha(data),
        **kw,
    )


def test_binary_resume_duplicate_and_download_snapshot(transfer):
    root, call, state = transfer
    data = bytes(range(256)) * 33
    tid = begin(call, data)
    chunk(call, tid, data[:4096])
    assert chunk(call, tid, data[:4096])["offset"] == 4096
    assert call("status", transfer_id=tid)["offset"] == 4096
    with pytest.raises(ValueError, match="Conflicting"):
        chunk(call, tid, b"X" * 4096)
    with pytest.raises(ValueError, match="incomplete"):
        call("finish", transfer_id=tid)
    chunk(call, tid, data[4096:8192], offset=4096)
    chunk(call, tid, data[8192:], offset=8192)
    assert call("finish", transfer_id=tid)["sha256"] == sha(data)
    assert call("finish", transfer_id=tid)["status"] == "complete"
    assert (root / "fixture.bin").read_bytes() == data
    down = call("begin", direction="download", root="workspace", path="fixture.bin")
    (root / "fixture.bin").write_bytes(b"changed after snapshot")
    out = bytearray()
    for offset in range(0, len(data), 4096):
        page = call("read", transfer_id=down["transfer_id"], offset=offset)
        raw = base64.b64decode(page["data"])
        assert sha(raw) == page["sha256"]
        out.extend(raw)
    assert bytes(out) == data
    assert call("finish", transfer_id=down["transfer_id"])["sha256"] == sha(data)


@pytest.mark.parametrize(
    "path", ["../secret", ".env", "a/../x", "/etc/passwd", "a//b", "x/"]
)
def test_traversal_and_hidden_paths(transfer, path):
    _, call, _ = transfer
    with pytest.raises(ValueError):
        begin(call, b"x", path)


def test_symlink_escape_and_no_overwrite(transfer, tmp_path):
    root, call, _ = transfer
    (root / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        begin(call, b"x", "link/file")
    (root / "existing").write_bytes(b"owner work")
    with pytest.raises(ValueError, match="exists"):
        begin(call, b"x", "existing")
    (root / "symlink").symlink_to(root / "existing")
    with pytest.raises(OSError):
        call("begin", direction="download", root="workspace", path="symlink")


def test_authorization_expiry_limits_and_corruption(transfer, monkeypatch):
    _, call, state = transfer
    tid = begin(call, b"abc")
    for other in ["client-b:node-1", "client-a:node-2"]:
        with pytest.raises(ValueError, match="not owned"):
            call("status", transfer_id=tid, principal=other)
    with pytest.raises(PermissionError):
        call("status", transfer_id=tid, scopes=["files:read"])
    with pytest.raises(ValueError, match="checksum"):
        call("chunk", transfer_id=tid, offset=0, data="YWJj", sha256="0" * 64)
    chunk(call, tid, b"abc")
    (state / tid).write_bytes(b"bad")
    with pytest.raises(ValueError, match="checksum"):
        call("finish", transfer_id=tid)
    with pytest.raises(ValueError, match="expired"):
        call("status", transfer_id=tid, now=4000)
    assert not (state / tid).exists()
    with pytest.raises(ValueError, match="size"):
        call(
            "begin",
            direction="upload",
            root="workspace",
            path="big",
            size=t.MAX_FILE + 1,
            sha256="0" * 64,
        )
    monkeypatch.setattr(t, "MAX_CLIENT", 1)
    tid = begin(call, b"")
    with pytest.raises(ValueError, match="limit"):
        begin(call, b"", "another")
    assert call("abort", transfer_id=tid)["status"] == "aborted"


def test_finalize_after_lost_ack_and_changed_parent(transfer):
    root, call, _ = transfer
    tid = begin(call, b"hello")
    chunk(call, tid, b"hello")
    (root / "fixture.bin").write_bytes(
        b"hello"
    )  # Publication before lost DB acknowledgement.
    assert call("finish", transfer_id=tid)["status"] == "complete"
    tid = begin(call, b"hello", "second")
    chunk(call, tid, b"hello")
    (root / "second").write_bytes(b"unrelated")
    with pytest.raises(ValueError, match="conflicts"):
        call("finish", transfer_id=tid)
    assert (root / "second").read_bytes() == b"unrelated"


def test_out_of_order_empty_and_unknown_root(transfer):
    root, call, _ = transfer
    tid = begin(call, b"x" * 8192)
    with pytest.raises(ValueError, match="earlier"):
        chunk(call, tid, b"x" * 4096, offset=4096)
    with pytest.raises(ValueError):
        chunk(call, tid, b"x" * 8192)
    empty = begin(call, b"", "empty")
    assert call("finish", transfer_id=empty)["status"] == "complete"
    assert (root / "empty").read_bytes() == b""
    with pytest.raises(ValueError):
        call(
            "begin",
            direction="upload",
            root="home",
            path="secret",
            size=0,
            sha256=sha(b""),
        )
