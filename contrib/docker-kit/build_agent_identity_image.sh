#!/usr/bin/env bash
# Build a NeptuneMemory image from THIS checkout, for a Docker-based kit.
#   build_agent_identity_image.sh <kit-root> [tag]
# Base: the kit's current image (Python, dependencies, the local-embedding setup).
# On top: this checkout's neptune_memory package (agent identity and definitions,
# plus whatever else this branch contains). deployment.json is not touched; use the
# result per harness with: run_mcp.py --image <tag>.
set -euo pipefail
KIT=${1:?path to the kit root (the folder with codex-local/ and bin/)}
TAG=${2:-neptune-memory-codex:agent-definitions-dev}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BASE_IMAGE=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['image'])" "$KIT/codex-local/deployment.json")
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
cp -R "$REPO/neptune_memory" "$W/neptune_memory"
find "$W" -name __pycache__ -prune -exec rm -rf {} +
printf 'FROM %s\nCOPY neptune_memory/ /usr/local/lib/python3.12/site-packages/neptune_memory/\nLABEL neptune-memory.agent-identity="2"\n' "$BASE_IMAGE" > "$W/Dockerfile"
docker build -q -f "$W/Dockerfile" -t "$TAG" "$W"
docker run --rm --entrypoint python "$TAG" -c "import neptune_memory.server as s; names=('AgentAssume','AgentRelease','SetModel','AgentDefine','AgentGet'); assert all(hasattr(s,n) for n in names), names; print('ok', '$TAG')"
