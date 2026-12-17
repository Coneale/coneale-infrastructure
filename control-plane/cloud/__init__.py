"""Central cloud provider adapters, CLI capability diagnostics, and resource inventory."""

from control_plane.cloud.registry import (
    AUTH_STATES,
    CLI_SPECS,
    SUPPORTED_PROVIDERS,
    CloudProviderAdapter,
    CloudflareAdapter,
    GCPAdapter,
    GitHubAdapter,
    NeonAdapter,
    OCIAdapter,
    RenderAdapter,
    TursoAdapter,
    VercelAdapter,
    check_cli_capabilities,
    get_adapter,
    list_adapters,
    register_adapter,
)

__all__ = [
    "AUTH_STATES",
    "CLI_SPECS",
    "SUPPORTED_PROVIDERS",
    "CloudProviderAdapter",
    "CloudflareAdapter",
    "GCPAdapter",
    "GitHubAdapter",
    "NeonAdapter",
    "OCIAdapter",
    "RenderAdapter",
    "TursoAdapter",
    "VercelAdapter",
    "check_cli_capabilities",
    "get_adapter",
    "list_adapters",
    "register_adapter",
]
