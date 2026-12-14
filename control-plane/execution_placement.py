"""Owner-maintained execution placement policy. Oracle is control-plane only."""
from typing import Any

CONTROL_PLANE_IDS = frozenset({
    "oracle", "oci-hermes", "hermes-agent", "hermes-network-vnic",
})
CONTROL_PLANE_HOSTS = CONTROL_PLANE_IDS | frozenset({
    "hermes-agent.tail7fd6e5.ts.net", "100.124.153.66", "10.0.1.42",
})
CONTROL_PLANE_TIERS = frozenset({"control_plane", "primary_control_plane", "control-plane", "primary-control-plane"})
PLACEMENT_ERROR = (
    "Oracle Hermes is a control-plane-only host. Run development, builds, tests, "
    "browser automation and ordinary execution on an enrolled worker (pi5 or another worker). "
    "Production installation and service maintenance use the separate owner administrator path."
)

def _norm(value: Any) -> str:
    return str(value or "").strip().lower().rstrip(".")

def is_control_plane_node_id(node_id: str) -> bool:
    return _norm(node_id) in CONTROL_PLANE_IDS

def is_control_plane_node(node: Any) -> bool:
    if node is None:
        return False
    if not isinstance(node, dict):
        node = vars(node)
    return (
        is_control_plane_node_id(node.get("node_id"))
        or _norm(node.get("hostname")) in CONTROL_PLANE_HOSTS
        or _norm(node.get("tailscale_ip")) in CONTROL_PLANE_HOSTS
        or _norm(node.get("tier")) in CONTROL_PLANE_TIERS
    )

def placement_info(node: dict[str, Any]) -> dict[str, Any]:
    blocked = is_control_plane_node(node)
    return {"execution_allowed": not blocked, "execution_role": "control_plane_only" if blocked else "worker"}

PLACEMENT_POLICY = {
    "control_plane_only": "Oracle Hermes (hermes-network-vnic)",
    "default_worker": "pi5",
    "development": "Use pi5 or another enrolled worker; use Codespaces for heavy builds if authorized.",
    "offline_behavior": "Check list_nodes/get_node_status for live availability. If the requested node is offline, report it and do not silently fall back to Oracle or another device.",
    "maintenance": "Use the independent owner-authorized production deployment path only.",
}


def online_execution_nodes(nodes):
    return [n for n in nodes if n.get("status") == "online" and not is_control_plane_node(n)]

NO_WORKERS = "No execution nodes are online."
