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
    policy = node.get("access_policy")
    if policy is not None:
        from control_plane.device_access import execution_decision
        allowed, reason = execution_decision(policy)
        blocked = blocked or not allowed
    else:
        reason = "control_plane_only" if blocked else "legacy_unmanaged"
    return {"execution_allowed": not blocked, "execution_role": "control_plane_only" if is_control_plane_node(node) else ("worker" if not blocked else "not_assigned"), "execution_policy_reason": reason}

PLACEMENT_POLICY = {
    "control_plane_only": "Oracle Hermes (hermes-network-vnic)",
    "default_worker": "pi5 (or any eligible enrolled worker when unpinned via target_node='auto')",
    "development": "Use pi5, instabox, or another eligible enrolled worker; use Codespaces for heavy builds if authorized.",
    "offline_behavior": "Check list_nodes/get_node_status or preview_worker_placement for live availability. If the requested node is offline, report it and do not silently fall back to Oracle or another device.",
    "maintenance": "Use the independent owner-authorized production deployment path only.",
}


def online_execution_nodes(nodes):
    from control_plane.device_access import execution_decision
    result = []
    for node in nodes:
        if node.get("status") != "online" or is_control_plane_node(node):
            continue
        policy = node.get("access_policy")
        if policy is not None and not execution_decision(policy)[0]:
            continue
        result.append(node)
    return result


def _worker_capabilities(node: dict[str, Any]) -> set[str]:
    caps = {str(c).strip().lower() for c in (node.get("capabilities") or []) if c}
    meta = node.get("metadata") or {}
    if meta.get("browser_available"):
        caps.add("browser")
    if meta.get("desktop_available"):
        caps.add("graphical")
        caps.add("desktop")
    return caps


def _worker_operational_tools(node: dict[str, Any]) -> tuple[set[str], dict[str, str]]:
    meta = node.get("metadata") or {}
    installed = meta.get("installed_tools") or {}
    tool_status: dict[str, str] = {}
    operational: set[str] = set()
    if isinstance(installed, dict):
        for name, present in installed.items():
            if present:
                operational.add(str(name).lower())
                tool_status[str(name).lower()] = "installed"
    for item in meta.get("cli_capabilities") or []:
        if not isinstance(item, dict) or not item.get("cli"):
            continue
        cli_name = str(item["cli"]).lower()
        st = str(item.get("status") or "")
        tool_status[cli_name] = st
        if st in {"operational", "authenticated", "connected"}:
            operational.add(cli_name)
        elif st in {"missing", "runtime_incompatible", "off_path", "unauthenticated"}:
            # CLI telemetry overrides generic shutil.which bool when explicit probe failed runtime/auth.
            if st in {"missing", "runtime_incompatible"}:
                operational.discard(cli_name)
    return operational, tool_status


def explain_worker_placement(
    nodes: list[dict[str, Any]],
    *,
    target_node: str = "auto",
    required_capabilities: list[str] | None = None,
    required_tools: list[str] | None = None,
    preferred_node: str | None = None,
    architecture: str | None = None,
    os_name: str | None = None,
    min_ram_mb: int = 0,
    min_storage_mb: int = 0,
    require_browser: bool = False,
    require_desktop: bool = False,
) -> dict[str, Any]:
    """Evaluate pinned or capability-based worker placement with clear diagnostics."""
    pinned = bool(target_node and target_node != "auto")
    req_caps = {c.strip().lower() for c in (required_capabilities or []) if c and c.strip()}
    if require_browser:
        req_caps.add("browser")
    if require_desktop:
        req_caps.add("graphical")
    req_tools = {t.strip().lower() for t in (required_tools or []) if t and t.strip()}
    req_arch = architecture.strip().lower() if architecture else None
    req_os = os_name.strip().lower() if os_name else None

    if pinned and is_control_plane_node_id(target_node):
        return {
            "selected_node": None,
            "pinned": True,
            "requested_node": target_node,
            "eligible_workers": [],
            "rejected_workers": [{"node_id": target_node, "status": "control_plane_only", "reasons": [PLACEMENT_ERROR]}],
            "missing_requirements": ["execution_worker"],
            "reason_code": "control_plane_forbidden",
            "explanation": PLACEMENT_ERROR,
        }

    eligible: list[tuple[tuple[int, int, int, int, str], dict[str, Any]]] = []
    rejected: list[dict[str, Any]] = []
    missing_summary: set[str] = set()

    for node in nodes:
        nid = str(node.get("node_id") or "")
        if is_control_plane_node(node):
            continue
        policy = node.get("access_policy")
        if policy is not None:
            from control_plane.device_access import execution_decision
            policy_allowed, policy_reason = execution_decision(policy)
            if not policy_allowed:
                if pinned:
                    rejected.append({"node_id": nid, "status": "access_blocked", "reasons": [policy_reason]})
                    missing_summary.add("device_access_policy")
                continue
        if pinned and nid != target_node:
            continue
        status = str(node.get("status") or "offline")
        meta = node.get("metadata") or {}
        reasons: list[str] = []

        if status != "online":
            reasons.append(f"worker_offline (status={status}, last_seen={node.get('last_seen') or 'never'})")
            missing_summary.add("online_worker")
        caps = _worker_capabilities(node)
        missing_caps = sorted(req_caps - caps)
        if missing_caps:
            reasons.append("missing_capabilities: " + ", ".join(missing_caps))
            missing_summary.update(f"capability:{c}" for c in missing_caps)

        node_tools, tool_statuses = _worker_operational_tools(node)
        for tool in sorted(req_tools):
            if tool not in node_tools:
                st = tool_statuses.get(tool, "missing")
                reasons.append(f"tool:{tool}={st}")
                missing_summary.add(f"tool:{tool}:{st}")

        node_arch = str(node.get("architecture") or "").lower()
        if req_arch and node_arch != req_arch:
            reasons.append(f"architecture_mismatch (have={node_arch or 'unknown'}, need={req_arch})")
            missing_summary.add(f"architecture:{req_arch}")

        node_plat = str(meta.get("platform") or "").lower()
        if req_os and req_os not in node_plat and req_os not in caps:
            reasons.append(f"os_mismatch (platform={meta.get('platform') or 'unknown'}, need={req_os})")
            missing_summary.add(f"os:{req_os}")

        avail_ram_mb = int(meta.get("memory_available_kb") or 0) // 1024
        if not avail_ram_mb and node.get("ram_mb"):
            avail_ram_mb = int(node.get("ram_mb") or 0)
        if min_ram_mb and avail_ram_mb < min_ram_mb:
            reasons.append(f"insufficient_ram (available={avail_ram_mb}MiB, need={min_ram_mb}MiB)")
            missing_summary.add(f"ram_mb>={min_ram_mb}")

        avail_disk_mb = int(meta.get("storage_available_mb") or 0)
        if min_storage_mb and avail_disk_mb < min_storage_mb:
            reasons.append(f"insufficient_storage (available={avail_disk_mb}MiB, need={min_storage_mb}MiB)")
            missing_summary.add(f"storage_mb>={min_storage_mb}")

        if reasons:
            rejected.append({"node_id": nid, "status": status, "reasons": reasons})
            continue

        busy = 1 if meta.get("active_task_id") else 0
        pref_rank = 0 if preferred_node and nid == preferred_node else 1
        low_disk_rank = 1 if meta.get("low_disk_warning") else 0
        sort_key = (pref_rank, busy, low_disk_rank, -avail_ram_mb, nid)
        eligible.append(
            (
                sort_key,
                {
                    "node_id": nid,
                    "status": status,
                    "architecture": node.get("architecture"),
                    "ram_available_mb": avail_ram_mb,
                    "storage_available_mb": avail_disk_mb,
                    "low_disk_warning": bool(meta.get("low_disk_warning")),
                    "browser_available": bool(meta.get("browser_available")),
                    "desktop_available": bool(meta.get("desktop_available")),
                    "active_task_id": meta.get("active_task_id"),
                    "capabilities": sorted(caps),
                },
            )
        )

    eligible.sort(key=lambda item: item[0])
    eligible_rows = [item[1] for item in eligible]

    if eligible_rows:
        chosen = eligible_rows[0]["node_id"]
        note = f"Selected {'pinned ' if pinned else ''}worker '{chosen}' matching requirements"
        if not pinned and preferred_node and chosen != preferred_node:
            note += f" (preferred '{preferred_node}' unavailable or unsuitable)"
        return {
            "selected_node": chosen,
            "pinned": pinned,
            "requested_node": target_node,
            "eligible_workers": eligible_rows,
            "rejected_workers": rejected,
            "missing_requirements": [],
            "reason_code": "eligible",
            "explanation": note,
        }

    if pinned and not rejected:
        reason_code = "worker_offline"
        explanation = f"Target node '{target_node}' is not registered."
    elif any("runtime_incompatible" in m for m in missing_summary):
        reason_code = "runtime_incompatible"
        explanation = f"No eligible worker: incompatible runtime ({', '.join(sorted(missing_summary))})."
    elif any(m.startswith("tool:") or m.startswith("capability:") or m.startswith("architecture:") or m.startswith("os:") for m in missing_summary):
        reason_code = "pinned_worker_unsuitable" if pinned else "worker_unsuitable"
        explanation = f"No eligible worker satisfies requirements: {', '.join(sorted(missing_summary))}."
    elif any(m.startswith(("ram_mb", "storage_mb")) for m in missing_summary):
        reason_code = "insufficient_resources"
        explanation = f"No eligible worker has sufficient free resources ({', '.join(sorted(missing_summary))})."
    else:
        reason_code = "pinned_worker_offline" if pinned else "worker_offline"
        explanation = (
            f"Pinned execution node '{target_node}' is offline; not silently falling back to another device."
            if pinned
            else NO_WORKERS
        )

    return {
        "selected_node": None,
        "pinned": pinned,
        "requested_node": target_node,
        "eligible_workers": [],
        "rejected_workers": rejected,
        "missing_requirements": sorted(missing_summary),
        "reason_code": reason_code,
        "explanation": explanation,
    }


def select_worker(
    nodes: list[dict[str, Any]],
    *,
    required_capabilities: list[str] | None = None,
    preferred_node: str | None = None,
    required_tools: list[str] | None = None,
) -> dict[str, Any] | None:
    """Select an online worker matching required capabilities and free capacity.

    Never silently falls back to Oracle or substitutes an offline node.
    """
    decision = explain_worker_placement(
        nodes,
        target_node=preferred_node if preferred_node else "auto",
        required_capabilities=required_capabilities,
        required_tools=required_tools,
        preferred_node=preferred_node,
    )
    chosen_id = decision.get("selected_node")
    if not chosen_id:
        return None
    return next((n for n in nodes if n.get("node_id") == chosen_id), None)


NO_WORKERS = "No execution nodes are online."
