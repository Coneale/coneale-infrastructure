#!/usr/bin/env python3
"""Publish only the bounded Oracle owner SOUL file to the isolated MCP account."""
from __future__ import annotations

import os
import pathlib
import pwd
import stat
import tempfile

SOURCE = pathlib.Path("/home/opc/.hermes-pi/SOUL.md")
DESTINATION = pathlib.Path("/var/lib/pai-mcp/owner/SOUL.md")
# Keep the owner-maintained profile bounded while allowing the current 14 KB
# Oracle source of truth to be published to the isolated MCP service.
MAX_BYTES = 16_384


def main() -> None:
    if os.geteuid() != 0:
        raise SystemExit("Owner SOUL synchronizer must run as root")
    owner_uid = pwd.getpwnam("opc").pw_uid
    profile_dir = SOURCE.parent
    if profile_dir.is_symlink() or not profile_dir.is_dir():
        raise SystemExit("Oracle owner profile directory is not a real directory")
    fd = os.open(SOURCE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or info.st_nlink != 1 or info.st_size > MAX_BYTES):
            raise SystemExit("Owner SOUL must be a bounded, owner-owned regular file")
        with os.fdopen(fd, "rb", closefd=False) as source:
            data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise SystemExit("Owner SOUL exceeds the 16 KiB limit")
        data.decode("utf-8")
    finally:
        os.close(fd)

    DESTINATION.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    directory = DESTINATION.parent.lstat()
    expected_gid = pwd.getpwnam("pai-mcp").pw_gid
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0
            or directory.st_gid != expected_gid
            or stat.S_IMODE(directory.st_mode) != 0o750):
        raise SystemExit("MCP SOUL destination directory has unsafe ownership or permissions")
    temp_fd, temp_name = tempfile.mkstemp(prefix=".SOUL.", dir=DESTINATION.parent)
    try:
        os.fchown(temp_fd, 0, expected_gid)
        os.fchmod(temp_fd, 0o640)
        with os.fdopen(temp_fd, "wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_name, DESTINATION)
        dir_fd = os.open(DESTINATION.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    main()
