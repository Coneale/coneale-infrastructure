import subprocess
from pathlib import Path
import pytest
from integrations.coding.delegate import check_worktree, command, opencode_config

def run(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)

def test_requires_clean_linked_worktree(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    run(root, "init")
    run(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "init")
    with pytest.raises(ValueError):
        check_worktree(root)
    worker = tmp_path / "worker"
    run(root, "worktree", "add", "--detach", str(worker))
    assert check_worktree(worker) == worker.resolve()
    (worker / "dirty").write_text("dirty")
    with pytest.raises(ValueError):
        check_worktree(worker)

def test_agy_safe_modes():
    args = command("agy", "/bin/agy", "review", 90, False, "ai-gateway")
    assert "--sandbox" in args and "plan" in args
    assert "--dangerously-skip-permissions" not in args
    assert "accept-edits" in command("agy", "/bin/agy", "edit", 90, True, "ai-gateway")

def test_opencode_is_inference_only():
    config = opencode_config("ai-gateway")
    provider = config["providers"]["hermes-gateway"]
    assert provider["env"] == ["AI_GATEWAY_API_KEY"]
    assert provider["settings"]["baseURL"] == "https://ai.bchbenjamin.in/codex/v1"
    with pytest.raises(ValueError):
        opencode_config("uncensored")
    with pytest.raises(ValueError):
        command("opencode", "/bin/opencode", "edit", 90, True, "ai-gateway")

@pytest.mark.parametrize("worker", ["freebuff", "zcode", "openrouter"])
def test_unverified_workers_fail_closed(worker):
    with pytest.raises(ValueError):
        command(worker, "/bin/fake", "review", 90, False, "ai-gateway")
