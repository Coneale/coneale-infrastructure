"""Report cgroup-v2 limits without confusing host capacity with guest quotas."""

from pathlib import Path
import os


def limits(root="/sys/fs/cgroup"):
    p = Path(root)
    result = {
        "cgroup_limits_verified": False,
        "effective_cpu_count": None,
        "memory_limit_bytes": None,
        "memory_current_bytes": None,
    }
    try:
        quota, period = (p / "cpu.max").read_text().split()
        result["effective_cpu_count"] = (
            min(os.cpu_count() or 1, float(quota) / int(period))
            if quota != "max"
            else os.cpu_count()
        )
        raw = (p / "memory.max").read_text().strip()
        result["memory_limit_bytes"] = int(raw) if raw != "max" else None
        result["memory_current_bytes"] = int((p / "memory.current").read_text().strip())
        result["cgroup_limits_verified"] = True
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return result
