"""Runtime configuration helpers with Coneale-first, legacy-compatible names."""

from __future__ import annotations

import os
from collections.abc import Mapping

LEGACY_DEFAULT_API_URL = "https://api.hermes.bchbenjamin.in"
DEFAULT_TASK_TIMEOUT_SECONDS = 300
MAX_TASK_TIMEOUT_SECONDS = 3600
DEFAULT_TASK_LEASE_SECONDS = 120
DEFAULT_TASK_RETENTION_DAYS = 30


def _bounded_int(environ: Mapping[str, str], keys: tuple[str, ...], default: int, minimum: int, maximum: int) -> int:
    for key in keys:
        raw = environ.get(key)
        if raw is not None and raw.strip():
            try:
                value = int(raw.strip())
                return max(minimum, min(maximum, value))
            except ValueError:
                break
    return default


def api_base_url(environ: Mapping[str, str] | None = None) -> str:
    """Resolve the Coneale API URL while preserving PAI_API_URL deployments."""
    env = os.environ if environ is None else environ
    value = env.get("CONEALE_API_URL") or env.get("PAI_API_URL") or LEGACY_DEFAULT_API_URL
    return value.rstrip("/")


def default_task_timeout_seconds(environ: Mapping[str, str] | None = None) -> int:
    """Return the default execution timeout for worker tasks."""
    env = os.environ if environ is None else environ
    return _bounded_int(
        env,
        ("CONEALE_DEFAULT_TASK_TIMEOUT", "PAI_DEFAULT_TASK_TIMEOUT"),
        DEFAULT_TASK_TIMEOUT_SECONDS,
        1,
        max_task_timeout_seconds(env),
    )


def max_task_timeout_seconds(environ: Mapping[str, str] | None = None) -> int:
    """Return the maximum configurable execution timeout for worker tasks."""
    env = os.environ if environ is None else environ
    return _bounded_int(
        env,
        ("CONEALE_MAX_TASK_TIMEOUT", "PAI_MAX_TASK_TIMEOUT"),
        MAX_TASK_TIMEOUT_SECONDS,
        60,
        86400,
    )


def task_lease_seconds(environ: Mapping[str, str] | None = None) -> int:
    """Return the worker heartbeat lease duration for active tasks."""
    env = os.environ if environ is None else environ
    return _bounded_int(
        env,
        ("CONEALE_TASK_LEASE_SECONDS", "PAI_TASK_LEASE_SECONDS"),
        DEFAULT_TASK_LEASE_SECONDS,
        30,
        900,
    )


def task_retention_days(environ: Mapping[str, str] | None = None) -> int:
    """Return the retention period in days for completed tasks and logs."""
    env = os.environ if environ is None else environ
    return _bounded_int(
        env,
        ("CONEALE_TASK_RETENTION_DAYS", "PAI_TASK_RETENTION_DAYS"),
        DEFAULT_TASK_RETENTION_DAYS,
        1,
        365,
    )
