#!/usr/bin/env bash
set -euo pipefail
cd /opt/app-root/src

# Optional browser-facing origin for deployments reached through a VM or Route
# origin instead of loopback (for example the bootc VM address).
public_base_url="${APME_PUBLIC_BASE_URL:-}"
public_base_url="${public_base_url%/}"
if [[ -n "$public_base_url" ]]; then
  export APP_CONFIG_app_baseUrl="$public_base_url"
  export APP_CONFIG_backend_baseUrl="$public_base_url"
  export APP_CONFIG_backend_cors_origin="$public_base_url"
fi

exec node --no-node-snapshot packages/backend \
  --config containers/ui/app-config.yaml \
  --config dynamic-plugins-root/app-config.dynamic-plugins.yaml
