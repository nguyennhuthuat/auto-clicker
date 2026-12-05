#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Avoid noisy Mesa/Vulkan Wayland VK_SUBOPTIMAL_KHR swapchain warnings in GTK4
export GSK_RENDERER="${GSK_RENDERER:-gl}"

exec /usr/bin/python3 -m auto_clicker "$@"

