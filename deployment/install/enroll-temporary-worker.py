#!/usr/bin/env python3
"""Foreground-only temporary laptop worker launcher (Fedora KDE / Windows 11).

Runs without installing systemd user units, linger, or Windows Scheduled Tasks.
Cleans up temporary credentials on exit, expiry, or central revocation.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import httpx

ALLOWED_MODES = ("AUTOMATIC", "BROWSER_ONLY", "FULL_DESKTOP")


def build_temporary_registration(
    node_id: str,
    *,
    ttl_seconds: int = 3600,
    allowed_modes: list[str] | None = None,
    tailscale_ip: str | None = None,
) -> dict:
    modes = allowed_modes or ["AUTOMATIC"]
    invalid = [m for m in modes if m not in ALLOWED_MODES]
    if invalid:
        raise ValueError(f"Unsupported desktop/browser modes: {', '.join(invalid)}")
    if not 300 <= ttl_seconds <= 86400:
        raise ValueError("ttl_seconds must be between 300 and 86400")
    caps = ["terminal"]
    if any(m in {"AUTOMATIC", "BROWSER_ONLY", "FULL_DESKTOP"} for m in modes):
        caps.append("browser")
    if "FULL_DESKTOP" in modes:
        caps.append("graphical")
    return {
        "node_id": node_id,
        "hostname": platform.node() or node_id,
        "architecture": platform.machine() or "unknown",
        "ram_mb": 0,
        "tier": "temporary_worker",
        "capabilities": caps,
        "tailscale_ip": tailscale_ip,
        "ephemeral": True,
        "ttl_seconds": ttl_seconds,
        "allowed_modes": modes,
        "metadata": {
            "temporary": True,
            "os": platform.system().lower(),
            "allowed_modes": modes,
        },
    }


def run_foreground_worker(
    controller_url: str,
    node_id: str,
    node_token: str,
    *,
    ttl_seconds: int = 3600,
    allowed_modes: list[str] | None = None,
    heartbeat_interval: float = 30.0,
    max_cycles: int | None = None,
) -> int:
    base = controller_url.rstrip("/")
    modes = allowed_modes or ["AUTOMATIC"]
    stop = False

    def _handle_sig(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    stage_dir = Path(tempfile.mkdtemp(prefix=f"coneale-temp-{node_id}-"))
    os.chmod(stage_dir, 0o700)
    token_path = stage_dir / "node-token"
    fd = os.open(token_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(node_token)

    deadline = time.monotonic() + ttl_seconds
    cycles = 0
    try:
        with httpx.Client(timeout=15.0, trust_env=False) as client:
            while not stop and time.monotonic() < deadline:
                if max_cycles is not None and cycles >= max_cycles:
                    break
                tok = token_path.read_text(encoding="utf-8").strip()
                resp = client.post(
                    f"{base}/v1/nodes/{node_id}/heartbeat",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={
                        "temporary": True,
                        "os": platform.system().lower(),
                        "allowed_modes": modes,
                    },
                )
                if resp.status_code in {401, 403, 404}:
                    return 0
                resp.raise_for_status()
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                time.sleep(min(heartbeat_interval, max(0.1, deadline - time.monotonic())))
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller", required=True)
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--ttl-seconds", type=int, default=3600)
    parser.add_argument("--mode", action="append", dest="modes", choices=ALLOWED_MODES, default=None)
    args = parser.parse_args()
    token = getpass.getpass("Temporary node token (hidden): ").strip()
    if not token.startswith("pai_node_"):
        print("Invalid temporary node token format.", file=sys.stderr)
        return 2
    return run_foreground_worker(
        args.controller,
        args.node_id,
        token,
        ttl_seconds=args.ttl_seconds,
        allowed_modes=args.modes or ["AUTOMATIC"],
    )


if __name__ == "__main__":
    raise SystemExit(main())
