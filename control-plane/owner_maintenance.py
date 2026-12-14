"""Owner-approved production maintenance request contract."""
import re

OPERATION = "owner_maintenance"
TARGET = "oracle"
ACTION = "deploy_hermes_control_plane"  # Backwards-compatible alias for control-plane upgrades.
TASKS_ACTION = "deploy_coneale_tasks"
TASKS_REPOSITORY = "bchbenjamin/coneale-tasks"
TASKS_ARTIFACT = "coneale-tasks-native-preview-x64"
BEEPER_EXECUTOR_ACTION = "deploy_beeper_cli_executor"
APPROVED_STATUS = "queued"

def validate_request(target, payload):
    if target != TARGET or not isinstance(payload, dict):
        raise ValueError("Use target oracle and an approved maintenance payload")
    if payload.get("action") == ACTION:
        if set(payload) != {"action", "release"} or not isinstance(payload["release"], str) or not re.fullmatch(r"[0-9a-f]{40}", payload["release"]):
            raise ValueError("Use deploy_hermes_control_plane and a full reviewed Git commit SHA")
        return payload
    if payload.get("action") == BEEPER_EXECUTOR_ACTION:
        if set(payload) != {"action", "release"} or not isinstance(payload["release"], str) or not re.fullmatch(r"[0-9a-f]{40}", payload["release"]):
            raise ValueError("Use deploy_beeper_cli_executor and a full reviewed Git commit SHA")
        return payload
    if payload.get("action") == TASKS_ACTION:
        expected = {"action", "repository", "revision", "workflow_run_id", "artifact", "artifact_sha256"}
        if set(payload) != expected:
            raise ValueError("Coneale Tasks deployment requires exactly the reviewed repository, revision, workflow run, artifact, and SHA-256")
        if payload["repository"] != TASKS_REPOSITORY or payload["artifact"] != TASKS_ARTIFACT:
            raise ValueError("Only the canonical Coneale Tasks x64 preview artifact can be deployed")
        if not isinstance(payload["revision"], str) or not re.fullmatch(r"[0-9a-f]{40}", payload["revision"]):
            raise ValueError("Use a full reviewed Coneale Tasks main commit SHA")
        run_id = payload["workflow_run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9]{1,16}", run_id):
            raise ValueError("Use the exact successful native-preview workflow run ID")
        if not isinstance(payload["artifact_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", payload["artifact_sha256"]):
            raise ValueError("Use the artifact's full SHA-256")
        return payload
    raise ValueError("Unsupported owner-maintenance action")

def owner_message(task):
    payload = task.get("payload") if isinstance(task, dict) else None
    if isinstance(payload, dict) and payload.get("action") == TASKS_ACTION:
        return ("Deploys the exact reviewed Coneale Tasks main release and x64 artifact after its GitHub run and checksum are verified. "
                "The installer backs up SQLite, preserves the current service and rolls back if liveness, OAuth discovery, MCP authentication, revision, or database integrity checks fail. "
                "Approve or reject once in the existing Telegram message; no code or browser step is required.")
    if isinstance(payload, dict) and payload.get("action") == BEEPER_EXECUTOR_ACTION:
        return (f"Deploys the Beeper CLI executor from exact reviewed Coneale release {payload.get('release', 'unknown')[:40]} "
                "to the existing Oracle Beeper VM. The action replaces only the fixed executor, preserves the Beeper profile and operation database, "
                "backs up the prior executor, verifies its SHA-256 and runs a read-only account-list smoke check; it rolls back if verification fails. "
                "Approve or reject once in this Telegram message; no authenticator code or follow-up confirmation is required.")
    return ("This legacy owner_action_required request cannot be executed or approved in place. "
            "Submit a fresh request for the exact reviewed Coneale control-plane release. "
            "The current Telegram approval bridge can authorize that request with one button; "
            "the constrained Oracle executor verifies the release, backs up current files, "
            "runs health checks, and rolls back on failure.")
