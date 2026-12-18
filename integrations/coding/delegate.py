#!/usr/bin/env python3
"""Bounded, opt-in coding worker launcher. No automatic provider fallback."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

BLOCKED = {"freebuff": "Official automated interface and owner authentication not verified.",
           "zcode": "Official headless command and owner authentication not verified.",
           "openrouter": "Explicit free-only model and credential not configured."}
BASE = "https://ai.bchbenjamin.in/codex/v1"
MODELS = ("ai-gateway", "ai-gateway-fast")

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True, stderr=subprocess.DEVNULL).strip()

def check_worktree(path):
    path = path.resolve(strict=True)
    if Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path:
        raise ValueError("Use the root of a dedicated linked git worktree.")
    gitdir = Path(git(path, "rev-parse", "--absolute-git-dir")).resolve()
    common = Path(git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    if gitdir == common or git(path, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Use a clean dedicated linked git worktree, not a primary checkout.")
    return path

def opencode_config(model):
    if model not in MODELS:
        raise ValueError("Only explicit normal gateway models are supported by this worker.")
    return {"$schema": "https://opencode.ai/config.json",
            "model": "hermes-gateway/" + model,
            "small_model": "hermes-gateway/" + model,
            "providers": {"hermes-gateway": {"env": ["AI_GATEWAY_API_KEY"],
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": BASE},
                "models": {model: {"name": model}}}}}

def command(agent, exe, prompt, timeout, edit, model):
    if agent == "agy":
        return [exe, "--mode", "accept-edits" if edit else "plan", "--sandbox",
                "--print-timeout", str(timeout) + "s", "-p", prompt]
    if agent == "opencode":
        if edit:
            raise ValueError("OpenCode edit mode requires separate live permission validation.")
        return [exe, "run", "--agent", "plan", "--model", "hermes-gateway/" + model, prompt]
    raise ValueError(BLOCKED.get(agent, "Unknown worker."))

def memory_ok():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) >= 1048576
    return False

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("agent", choices=["agy", "opencode", *BLOCKED])
    p.add_argument("worktree", type=Path)
    p.add_argument("prompt")
    p.add_argument("--timeout", type=int, default=90, choices=range(10, 301), metavar="10..300")
    p.add_argument("--edit", action="store_true")
    p.add_argument("--model", choices=MODELS, default="ai-gateway")
    a = p.parse_args()
    if a.agent in BLOCKED:
        p.error(BLOCKED[a.agent])
    exe = shutil.which(a.agent)
    if not exe:
        p.error("Worker executable not installed: " + a.agent)
    try:
        cwd = check_worktree(a.worktree)
        if not memory_ok():
            raise ValueError("Less than 1 GiB available; use a development worker.")
        env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "LC_ALL", "TERM",
               "USER", "LOGNAME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME") if k in os.environ}
        if a.agent == "opencode":
            if not os.environ.get("AI_GATEWAY_API_KEY"):
                raise ValueError("Set the existing inference-only AI_GATEWAY_API_KEY in the worker environment.")
            env["AI_GATEWAY_API_KEY"] = os.environ["AI_GATEWAY_API_KEY"]
            cfg = opencode_config(a.model)
            cfg["permission"] = {"*": "deny", "read": "allow", "glob": "allow", "grep": "allow"}
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg)
        cmd = command(a.agent, exe, a.prompt, a.timeout, a.edit, a.model)
        lockdir = Path.home()/".cache"/"hermes-delegate"
        lockdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (lockdir/"worker.lock").open("a") as lock, tempfile.TemporaryFile() as out:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("A delegated worker is already running.")
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=out, start_new_session=True)
            try:
                status = proc.wait(timeout=a.timeout + 5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                status = 124
            out.seek(0, 2)
            out.seek(max(0, out.tell() - 16000))
            result = out.read().decode("utf-8", errors="replace")
            if a.agent == "opencode":
                result = result.replace(env["AI_GATEWAY_API_KEY"], "[redacted]")
            print(json.dumps({"worker": a.agent, "exit_code": status,
                              "output_tail": result, "git_status": git(cwd, "status", "--short")}))
            return status
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        p.error(str(e))

if __name__ == "__main__":
    sys.exit(main())
