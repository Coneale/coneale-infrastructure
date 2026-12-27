#!/usr/bin/env bash
# Coneale OpenCode Provisioner
# Automatically provisions OpenCode on eligible execution nodes

set -euo pipefail

# Configuration
OPENCODE_VERSION="v2.6.7"
CONEALE_MCP_URL="http://127.0.0.1:8765/mcp"
CONEALE_GATEWAY_URL="https://api.coneale.internal/v1"
CONFIG_DIR="$HOME/.config/opencode"
BIN_PATH="$HOME/.local/bin/opencode"

# Detect architecture
ARCH=$(uname -m)
echo "Detected architecture: $ARCH"

# Check if OpenCode is already installed
if [ -x "$BIN_PATH" ]; then
    INSTALLED_VERSION=$("$BIN_PATH" --version 2>&1 | head -1)
    echo "OpenCode already installed: $INSTALLED_VERSION"
    # Check version compatibility
    if ! echo "$INSTALLED_VERSION" | grep -q "$OPENCODE_VERSION"; then
        echo "Warning: Version mismatch. Consider upgrading."
    fi
    echo "Using existing OpenCode installation"
    exit 0
fi

echo "Installing OpenCode $OPENCODE_VERSION for $ARCH..."

# Download and install OpenCode
WORK_DIR=$(mktemp -d)
trap "rm -rf $WORK_DIR" EXIT

cd "$WORK_DIR"
curl -sL "https://opencode.ai/v2/install/opencode-v2.6.7-linux-x86_64.tar.gz" -o opencode.tar.gz || {
    echo "Failed to download OpenCode installer"
    exit 1
}

# Extract and install
tar -xzf opencode.tar.gz
# Move binary to local bin
mkdir -p "$HOME/.local/bin"
# The installer may place opencode in different locations
find . -name "opencode" -type f | head -1 | while read binary; do
    cp "$binary" "$BIN_PATH"
    chmod +x "$BIN_PATH"
    echo "Installed OpenCode to $BIN_PATH"
done

# Configure Coneale-managed OpenCode config
mkdir -p "$CONFIG_DIR"

# Write the Coneale-managed opencode.json
cat > "$CONFIG_DIR/opencode.json" << CONFIG_EOF
{
  "$schema": "https://opencode.ai/config.json",
  "provider_id": "my-provider",
  "settings": {
    "baseURL": "https://www.freeai.com/api/v1",
    "apiKey": "{env:OPENAI_API_KEY}"
  },
  "models": {
    "auto/coding:free": {
      "name": "FreeAI Auto Coding"
    }
  },
  "mcp": {
    "servers": {
      "coneale": {
        "type": "remote",
        "url": "$CONEALE_MCP_URL"
      }
    }
  },
  "coneale_managed": {
    "version": "1.0.0",
    "mcp_endpoint": "$CONEALE_MCP_URL",
    "gateway_provider": "coneale-gateway",
    "skills_namespace": "coneale",
    "automatic_updates": true
  },
  "coneale": {
    "mcp_auth": {
      "type": "bearer",
      "source": "env:PAI_MCP_TOKEN_ORCODE",
      "description": "Bearer token for Coneale MCP authentication"
    },
    "gateway": {
      "base_url": "$CONEALE_GATEWAY_URL",
      "timeout": 30
    }
  }
}
CONFIG_EOF

chmod 600 "$CONFIG_DIR/opencode.json"
echo "Configured Coneale-managed OpenCode configuration"

# Verify installation
if [ -x "$BIN_PATH" ]; then
    "$BIN_PATH" debug config > /dev/null 2>&1 && echo "OpenCode configuration verified" || echo "Warning: OpenCode configuration check failed"
else
    echo "Warning: OpenCode binary not found at $BIN_PATH"
fi

echo "Coneale OpenCode provisioning complete"
