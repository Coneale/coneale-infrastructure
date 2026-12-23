import runpy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from control_plane.owner_maintenance import SWAP_ACTIVATE_ACTION, SWAP_DEACTIVATE_ACTION, validate_request


@pytest.fixture
def swap_fixture(tmp_path, monkeypatch):
    script = Path(__file__).parents[1] / "deployment/oracle/manage-extension-swap.py"
    code = runpy.run_path(str(script))
    variables = code["activate"].__globals__
    mount = tmp_path / "volume"
    mount.mkdir()
    mount.chmod(0o755)
    swap = mount / "extension.swap"
    fstab = tmp_path / "fstab"
    original = "/.swapfile none swap defaults 0 0\n"
    fstab.write_text(original)
    current = {"/.swapfile": ("file", 512, 42, -2)}
    commands = []

    def run(*argv):
        commands.append(argv)
        if argv[0] == "findmnt":
            return "xfs"
        if argv[0] == "swapon":
            current[str(swap)] = ("file", 128, 0, -3)
        if argv[0] == "swapoff":
            path = str(swap) if str(swap) in current else "/" + swap.name
            del current[path]
        if argv[0] == "systemd-escape":
            return "fixture.swap"
        if argv[:2] == ("systemctl", "show"):
            return f"What={swap}\nSourcePath={fstab}\nActiveState=active"

    def replace(expected, replacement):
        assert fstab.read_text() == expected
        fstab.write_text(replacement)

    monkeypatch.setitem(variables, "MOUNT", mount)
    monkeypatch.setitem(variables, "SWAP", swap)
    monkeypatch.setitem(variables, "FSTAB", fstab)
    monkeypatch.setitem(variables, "SIZE", 128 * 1024)
    monkeypatch.setitem(variables, "REQUIRED_FREE", 256 * 1024)
    monkeypatch.setitem(variables, "ENTRY", f"{swap} none swap defaults 0 0\n")
    monkeypatch.setitem(variables, "run", run)
    monkeypatch.setitem(variables, "swaps", lambda: dict(current))
    monkeypatch.setitem(variables, "save_fstab", lambda _: "fixture-backup")
    monkeypatch.setitem(variables, "replace_fstab", replace)
    monkeypatch.setitem(variables, "expected_file", lambda: None)
    lstat = Path.lstat

    def root_mount(path):
        if path == mount:
            return SimpleNamespace(st_uid=0, st_mode=lstat(path).st_mode)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", root_mount)
    return SimpleNamespace(
        activate=code["activate"], deactivate=code["deactivate"], variables=variables,
        swap=swap, fstab=fstab, original=original, current=current, commands=commands,
    )


def test_exact_release_and_no_caller_controlled_parameters():
    for action in (SWAP_ACTIVATE_ACTION, SWAP_DEACTIVATE_ACTION):
        payload = {"action": action, "release": "a" * 40}
        assert validate_request("oracle", payload) == payload
        with pytest.raises(ValueError):
            validate_request("oracle", {**payload, "path": "/etc/passwd"})
        with pytest.raises(ValueError):
            validate_request("pi5", payload)


def test_apply_idempotence_and_rollback_preserve_existing_swap(swap_fixture):
    case = swap_fixture
    assert case.activate()["state"] == "active"
    assert case.swap.stat().st_mode & 0o777 == 0o600
    assert case.activate()["state"] == "already-active"
    unrelated = "# unrelated entry made after activation\n"
    with case.fstab.open("a") as fstab:
        fstab.write(unrelated)
    assert case.deactivate()["state"] == "inactive"
    assert case.fstab.read_text() == case.original + unrelated
    assert case.current == {"/.swapfile": ("file", 512, 42, -2)}
    assert not case.swap.exists()


def test_failure_rolls_back_and_preserves_fstab(swap_fixture, monkeypatch):
    case = swap_fixture
    run = case.variables["run"]
    failed = False

    def fail_first_reload(*args):
        nonlocal failed
        if args == ("systemctl", "daemon-reload") and not failed:
            failed = True
            raise RuntimeError("injected reload failure")
        return run(*args)

    monkeypatch.setitem(case.variables, "run", fail_first_reload)
    with pytest.raises(RuntimeError, match="injected reload failure"):
        case.activate()
    assert case.fstab.read_text() == case.original
    assert not case.swap.exists()
    assert str(case.swap) not in case.current


def test_rollback_defers_when_swap_contains_pages(swap_fixture):
    case = swap_fixture
    case.activate()
    case.current[str(case.swap)] = ("file", 128, 15, -3)
    with pytest.raises(RuntimeError, match="resident pages"):
        case.deactivate()
    assert case.swap.exists()
    assert case.variables["ENTRY"] in case.fstab.read_text()


def test_active_unit_and_fstab_identify_namespaced_swap_for_rollback(swap_fixture):
    case = swap_fixture
    case.activate()
    case.current["/" + case.swap.name] = case.current.pop(str(case.swap))
    assert case.activate()["state"] == "already-active"
    assert case.deactivate()["state"] == "inactive"
    assert case.fstab.read_text() == case.original
    assert case.current == {"/.swapfile": ("file", 512, 42, -2)}


@pytest.mark.parametrize("same_release", [False, True])
def test_executor_starts_only_matching_installed_service(tmp_path, monkeypatch, same_release):
    root = Path(__file__).parents[1]
    source = runpy.run_path(str(root / "deployment/oracle/maintenance-executor.py"))["execute"]
    values = source.__globals__
    for variable, original in (
        ("INSTALLED_SWAP_INSTALLER", values["SWAP_INSTALLER"]),
        ("INSTALLED_SWAP_UNIT", values["SWAP_UNIT"]),
    ):
        installed = tmp_path / Path(original).name
        installed.write_bytes((root / original).read_bytes())
        monkeypatch.setitem(values, variable, installed)
    if not same_release:
        values["INSTALLED_SWAP_UNIT"].write_text("unapproved unit")
    monkeypatch.setitem(values, "SWAP_STATE_DIRECTORY", tmp_path)
    monkeypatch.setitem(values, "STAGE_ROOT", tmp_path)
    monkeypatch.setitem(values, "require_protected_staging", lambda _: None)
    monkeypatch.setitem(values, "stage_release", lambda _: (root, tmp_path / "release.tar", "digest"))
    monkeypatch.setitem(values, "audit", lambda *args: None)
    monkeypatch.setattr(values["os"], "geteuid", lambda: tmp_path.stat().st_uid)
    results = []
    store = SimpleNamespace(finish_task=lambda _task, result, **kw: results.append((result, kw)) or True)
    monkeypatch.setitem(values, "get_store", lambda: store)
    receipt = tmp_path / "swap-activate.json"
    receipt.write_text('{"state":"stale"}')
    receipt.chmod(0o600)
    calls = []

    def start(argv, *, timeout):
        calls.append(argv)
        assert not receipt.exists()
        receipt.write_text(json.dumps({"state": "active", "swap_kib": 4194300, "priority": -4}))
        receipt.chmod(0o600)
        return ""

    original_lstat = Path.lstat

    def root_receipt(path):
        meta = original_lstat(path)
        return SimpleNamespace(st_uid=0, st_mode=meta.st_mode) if path == receipt else meta

    monkeypatch.setattr(Path, "lstat", root_receipt)
    monkeypatch.setitem(values, "run_checked", start)
    source({
        "task_id": "task_fixture", "operation": "owner_maintenance", "target_node": "oracle",
        "status": "running", "approved": True, "requires_approval": True,
        "required_scope": "deploy:execute", "claimed_at": "now",
        "payload": {"action": SWAP_ACTIVATE_ACTION, "release": "a" * 40},
    })
    if same_release:
        assert calls == [["systemctl", "start", "coneale-oracle-extension-swap@activate.service"]]
        assert results[0][0]["swap"] == {"state": "active", "swap_kib": 4194300, "priority": -4}
    else:
        assert not calls
        assert "differs from the approved release" in results[0][1]["error"]
