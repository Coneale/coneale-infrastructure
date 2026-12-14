import importlib.util
import io
import subprocess
import tarfile
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "coneale_maintenance_executor",
    ROOT / "deployment/oracle/maintenance-executor.py",
)
assert SPEC and SPEC.loader
EXECUTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EXECUTOR)


def archive_with(*entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, kind, link in entries:
            member = tarfile.TarInfo(name)
            if kind == "file":
                member.size = 1
                tar.addfile(member, io.BytesIO(b"x"))
            elif kind == "dir":
                member.type = tarfile.DIRTYPE
                tar.addfile(member)
            else:
                member.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                member.linkname = link
                tar.addfile(member)
    stream.seek(0)
    return tarfile.open(fileobj=stream, mode="r:")


def test_git_archive_internal_symlinks_are_allowed():
    with archive_with(
        ("control-plane/", "dir", ""),
        ("control-plane/storage.py", "file", ""),
        ("control_plane", "symlink", "control-plane"),
        ("node-agent/system_management", "symlink", "system-management"),
    ) as tar:
        EXECUTOR.validate_archive(tar)


def test_bootstrap_git_archive_omits_compatibility_links_and_passes_current_executor():
    data = subprocess.check_output(
        ["git", "archive", "--format=tar", "HEAD"], cwd=ROOT
    )
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        assert not any(member.issym() or member.islnk() for member in tar.getmembers())
        assert tar.getmember("deployment/oracle/update-owner-controls.sh").isfile()
        assert tar.getmember("deployment/oracle/update-beeper-cli-executor.sh").isfile()
        EXECUTOR.validate_archive(tar)


@pytest.mark.parametrize(
    "entry",
    [
        ("../escape", "file", ""),
        ("/absolute", "file", ""),
        ("out", "symlink", "../../etc"),
        ("out", "symlink", "/etc"),
        ("hard", "hardlink", "inside"),
    ],
)
def test_archive_escape_paths_and_hardlinks_are_rejected(entry):
    with archive_with(entry) as tar, pytest.raises(RuntimeError):
        EXECUTOR.validate_archive(tar)
