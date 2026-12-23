import runpy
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
            del current[str(swap)]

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
