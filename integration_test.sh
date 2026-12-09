#!/usr/bin/env bash
# integration_test.sh -- end-to-end check of the harness (run inside `nix develop`).
#   boot a listen server on a map, verify the console channel, join a team
#   and class, load a custom .bsp, take screenshots, stop.
#
# Usage: ./integration_test.sh [map] [custom.bsp]
#   custom.bsp defaults to a renamed copy of koth_sawmill (proves the path
#   based custom-map loading without needing a real custom map).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
MAP="${1:-itemtest}"
T=(uv run --quiet tf2h --tag integration)
trap '"${T[@]}" stop >/dev/null 2>&1 || true' EXIT
step() { printf '\n== %s\n' "$*"; }

step "start on $MAP"
"${T[@]}" start --map "$MAP" --size 1024x576 >/dev/null
"${T[@]}" cmd --retry 3 status | grep -q "map     : $MAP" || { echo "FAIL: not on $MAP"; exit 1; }

step "console round-trip"
[[ "$("${T[@]}" cmd 'echo integration-ok')" == *integration-ok* ]] || { echo "FAIL: console"; exit 1; }

step "join red soldier"
"${T[@]}" join red soldier
sleep 5
"${T[@]}" shot

step "custom map from a path"
CUSTOM="${2:-}"
if [[ -z "$CUSTOM" ]]; then
  root=$(uv run --quiet python -c 'from tf2h.session import find_tf2_root; print(find_tf2_root())')
  CUSTOM="$(pwd)/runs/integration/tf2h_integration_custom.bsp"
  cp "$root/tf/maps/koth_sawmill.bsp" "$CUSTOM"
fi
"${T[@]}" map "$CUSTOM"
name=$(basename "$CUSTOM" .bsp)
"${T[@]}" cmd --retry 3 status | grep -q "map     : $name" || { echo "FAIL: custom map"; exit 1; }
"${T[@]}" join blue scout
sleep 5
"${T[@]}" shot

echo
echo "INTEGRATION_PASS (screenshots in runs/integration/shots/)"
