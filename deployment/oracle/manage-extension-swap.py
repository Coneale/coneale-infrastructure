#!/usr/bin/env python3
"""Manage only the dedicated 4 GiB swapfile on the Oracle control plane."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile

FSTAB = Path("/etc/fstab")
MOUNT = Path("/var/oled")
SWAP = MOUNT / "coneale-capacity.swap"
BACKUP = Path("/var/backups/coneale-swap")
STATE = Path("/var/lib/coneale-maintenance")
ENTRY = f"{SWAP} none swap defaults 0 0\n"
GIB = 1024 ** 3
SIZE = 4 * GIB
REQUIRED_FREE = SIZE + 5 * GIB
SERVICES = (
    "personal-ai-api.service", "personal-ai-mcp.service", "hermes-auth.service",
    "coneale-origin-proxy.service", "coneale-cloudflared.service",
)


def run(*argv):
    return subprocess.run(
        argv, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=20,
    ).stdout.strip()


def swaps():
    entries = {}
    for line in Path("/proc/swaps").read_text().splitlines()[1:]:
        path, kind, size, used, priority = line.split()
        if path in entries:
            raise RuntimeError("Ambiguous path in kernel swap inventory")
        entries[path] = (kind, int(size), int(used), int(priority))
    return entries


def extension_swap(entries):
    target = str(SWAP)
    alias = "/" + SWAP.name
    if alias not in entries:
        return entries.get(target)
    # Linux can show a mount-relative name after the activating service's
    # private mount namespace exits. Require systemd to identify the exact
    # fstab-generated swap before trusting usage from that entry.
    if target in entries or Path(alias).exists() or Path(alias).is_symlink():
        raise RuntimeError("Ambiguous namespace-relative swap entry")
    expected_file()
    unit = run("systemd-escape", "--path", "--suffix=swap", target)
    properties = set(run("systemctl", "show", unit, "--property=What,SourcePath,ActiveState").splitlines())
    if properties != {f"What={target}", f"SourcePath={FSTAB}", "ActiveState=active"}:
        raise RuntimeError("Systemd did not confirm the managed namespace-relative swap entry")
    info = entries[alias]
    if info[0] != "file" or not SIZE - 64 * 1024 <= info[1] * 1024 <= SIZE:
        raise RuntimeError("Kernel reported an unexpected managed swap size")
    return info


def fstab_entries(text):
    return [line for line in text.splitlines(keepends=True)
            if line.split() and line.split()[0] == str(SWAP)]


def replace_fstab(expected, replacement):
    """Preserve fstab ownership, permissions and extended attributes."""
    with tempfile.NamedTemporaryFile(dir=FSTAB.parent, prefix=".coneale-fstab-", delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            original = FSTAB.lstat()
            if not stat.S_ISREG(original.st_mode) or original.st_uid != 0:
                raise RuntimeError("fstab must be an existing root-owned regular file")
            if FSTAB.read_text() != expected:
                raise RuntimeError("fstab changed during maintenance")
            tmp.write(replacement.encode())
            tmp.flush()
            os.fchown(tmp.fileno(), original.st_uid, original.st_gid)
            shutil.copystat(FSTAB, temporary, follow_symlinks=False)
            os.fsync(tmp.fileno())
            os.replace(temporary, FSTAB)
            sync_directory(FSTAB.parent)
        finally:
            temporary.unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def healthy():
    for service in SERVICES:
        run("systemctl", "is-active", "--quiet", service)


def expected_file():
    candidate = SWAP.lstat()
    if not (stat.S_ISREG(candidate.st_mode) and candidate.st_uid == 0
            and stat.S_IMODE(candidate.st_mode) == 0o600
            and candidate.st_nlink == 1 and candidate.st_size == SIZE):
        raise RuntimeError("Unexpected swapfile metadata")


def save_fstab(text):
    BACKUP.mkdir(mode=0o700, exist_ok=True)
    meta = BACKUP.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o077:
        raise RuntimeError("Unsafe fstab backup directory")
    with tempfile.NamedTemporaryFile(dir=BACKUP, prefix="fstab.", delete=False) as output:
        output.write(text.encode())
        output.flush()
        os.fsync(output.fileno())
    sync_directory(BACKUP)
    return output.name


def activate():
    before = swaps()
    original = FSTAB.read_text()
    entries = fstab_entries(original)
    target = str(SWAP)
    healthy()
    existing = extension_swap(before)
    if existing and entries == [ENTRY]:
        expected_file()
        return {"state": "already-active", "swap_kib": existing[1], "priority": existing[3]}
    if entries or existing or SWAP.exists() or SWAP.is_symlink():
        raise RuntimeError("Competing swapfile, kernel state or fstab entry")
    if run("findmnt", "-rn", "-o", "FSTYPE", "--mountpoint", str(MOUNT)) != "xfs":
        raise RuntimeError("Dedicated Oracle data filesystem must be mounted as XFS")
    mount = MOUNT.lstat()
    if not stat.S_ISDIR(mount.st_mode) or mount.st_uid != 0 or mount.st_mode & 0o022:
        raise RuntimeError("Swap directory must be controlled by root")
    if shutil.disk_usage(MOUNT).free < REQUIRED_FREE:
        raise RuntimeError("Insufficient space for 4 GiB swap plus 5 GiB volume reserve")
    backup = save_fstab(original)
    replacement = original + ("" if original.endswith("\n") else "\n") + ENTRY
    changed = False
    created = False
    try:
        fd = os.open(SWAP, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            created = True
            os.posix_fallocate(output.fileno(), 0, SIZE)
            os.fsync(output.fileno())
        expected_file()
        sync_directory(MOUNT)
        run("mkswap", "--", target)
        run("swapon", "--", target)
        current = swaps()
        info = current.get(target)
        if (not info or info[0] != "file" or info[1] * 1024 < SIZE - 64 * 1024
                or any(p not in current or current[p][3] != value[3] for p, value in before.items())
                or any(info[3] >= value[3] for value in before.values())):
            raise RuntimeError("Live swap capacity or device priority did not verify")
        replace_fstab(original, replacement)
        changed = True
        run("systemctl", "daemon-reload")
        healthy()
        return {"state": "active", "swap_kib": info[1], "priority": info[3], "fstab_backup": backup}
    except Exception:
        # Preserve the file if swapoff cannot safely drain it.
        active = swaps().get(target)
        if active:
            available = next(
                int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                if line.startswith("MemAvailable:")
            )
            if active[2] > max(0, available - 128 * 1024):
                raise RuntimeError("Automatic rollback deferred because extension swap has resident pages")
            run("swapoff", "--", target)
        # Inspect actual state in case replacing fstab succeeded before fsync failed.
        if changed or FSTAB.read_text() == replacement:
            replace_fstab(replacement, original)
            run("systemctl", "daemon-reload")
        if created:
            SWAP.unlink()
            sync_directory(MOUNT)
        raise


def deactivate():
    target = str(SWAP)
    original = FSTAB.read_text()
    entries = fstab_entries(original)
    info = extension_swap(swaps())
    if not entries and not info and not SWAP.exists() and not SWAP.is_symlink():
        return {"state": "already-inactive"}
    if entries != [ENTRY] or not info:
        raise RuntimeError("Swapfile or persistence differs from the managed state")
    expected_file()
    if info[2] != 0:
        raise RuntimeError("Swapfile has resident pages; drain during a planned maintenance window")
    healthy()
    backup = save_fstab(original)
    replacement = "".join(line for line in original.splitlines(keepends=True) if line != ENTRY)
    run("swapoff", "--", target)
    try:
        replace_fstab(original, replacement)
        run("systemctl", "daemon-reload")
        healthy()
    except Exception:
        if FSTAB.read_text() == replacement:
            replace_fstab(replacement, original)
        run("swapon", "--", target)
        run("systemctl", "daemon-reload")
        raise
    SWAP.unlink()
    sync_directory(MOUNT)
    return {"state": "inactive", "fstab_backup": backup}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["activate", "deactivate"])
    operation = parser.parse_args().operation
    if os.geteuid() != 0 or socket.gethostname().split(".")[0] != "hermes-network-vnic":
        raise RuntimeError("Only the owner-approved Oracle maintenance service can run this operation")
    os.umask(0o077)
    lock = os.open("/run/lock/coneale-oracle-swap.lock",
                   os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        evidence = activate() if operation == "activate" else deactivate()
        with tempfile.NamedTemporaryFile(dir=STATE, prefix=".swap-result-", delete=False) as result:
            temporary = Path(result.name)
            try:
                result.write(json.dumps(evidence).encode("ascii"))
                result.flush()
                os.fsync(result.fileno())
                os.replace(temporary, STATE / f"swap-{operation}.json")
                sync_directory(STATE)
            finally:
                temporary.unlink(missing_ok=True)
        print(json.dumps(evidence))
    finally:
        os.close(lock)


if __name__ == "__main__":
    main()
