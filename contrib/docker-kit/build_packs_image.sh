#!/usr/bin/env bash
# Build a NeptuneMemory image from THIS checkout with packs enabled, for a Docker-based kit.
#   build_packs_image.sh <kit-root> [tag] [packs]
# Base: the kit's current image (Python, dependencies, the local-embedding setup).
# On top: this checkout's neptune_memory package and server entry script, the
# server side of contrib/packs/code (no graphify: that runs where the code is), and
# NEPTUNE_MEMORY_PACKS. deployment.json is not touched; use the result per harness
# with: run_mcp.py --image <tag>. To switch packs off again, use the previous image.
set -euo pipefail
KIT=${1:?path to the kit root (the folder with codex-local/ and bin/)}
TAG=${2:-neptune-memory-codex:packs-code-dev}
PACKS=${3:-code}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
SITE=/usr/local/lib/python3.12/site-packages
BASE_IMAGE=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['image'])" "$KIT/codex-local/deployment.json")
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
cp -R "$REPO/neptune_memory" "$W/neptune_memory"
cp "$REPO/bin/mcp-server" "$W/mcp-server"
cp -R "$REPO/contrib/packs/code/neptune_memory_pack_code" "$W/neptune_memory_pack_code"
find "$W" -name __pycache__ -prune -exec rm -rf {} +
D="$W/neptune_memory_pack_code-0.1.0.dist-info"; mkdir "$D"
printf 'Metadata-Version: 2.1\nName: neptune-memory-pack-code\nVersion: 0.1.0\n' > "$D/METADATA"
printf '[neptune_memory.packs]\ncode = neptune_memory_pack_code:CodePack\n' > "$D/entry_points.txt"
cat > "$W/Dockerfile" <<DOCKER
FROM $BASE_IMAGE
COPY neptune_memory/ $SITE/neptune_memory/
COPY mcp-server $SITE/neptune_memory/_files/bin/mcp-server
COPY neptune_memory_pack_code/ $SITE/neptune_memory_pack_code/
COPY neptune_memory_pack_code-0.1.0.dist-info/ $SITE/neptune_memory_pack_code-0.1.0.dist-info/
ENV NEPTUNE_MEMORY_PACKS=$PACKS
LABEL neptune-memory.agent-identity="2" neptune-memory.packs="$PACKS"
DOCKER
docker build -q -f "$W/Dockerfile" -t "$TAG" "$W"
docker run --rm --entrypoint python -e NEPTUNE_GRAPH_ID=local "$TAG" -c "
import neptune_memory.server as s
assert all(hasattr(s, n) for n in ('AgentAssume', 'AgentRelease', 'SetModel', 'AgentDefine', 'AgentGet'))
out = s._startup_packs()
names = {t.name for t in s.mcp._tool_manager.list_tools()}
assert out['packs'] == '$PACKS'.split(','), out
assert set(out['tools']) <= names
src = open('$SITE/neptune_memory/_files/bin/mcp-server').read()
assert '_startup_packs()' in src
print('ok', '$TAG', 'packs', out['packs'], 'tools', len(names))"
