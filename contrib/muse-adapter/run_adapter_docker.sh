#!/bin/bash
# Run the read-only Muse adapter in the harnesses' Docker image.
# Publishes on the host's 127.0.0.1 only. Never prints the token.
# Image: NEPTUNE_MEMORY_IMAGE, else deployment.json. The write profile needs the identity tools
# (AgentAssume etc.), so use the same image as the harnesses (neptune-memory-codex:agent-definitions-dev).
# Usage: run_adapter_docker.sh [port] [public-host] [read|write]   (defaults: 8766, none, read)
set -euo pipefail
PORT="${1:-8766}"; PUBLIC_HOST="${2:-}"; PROFILE="${3:-read}"
HERE="$(cd "$(dirname "$0")" && pwd)"
DEP="$HOME/neptune-memory-local/codex-local/deployment.json"
TOKEN_FILE="$HOME/.neptune-memory/muse-adapter-token"
if [ ! -s "$TOKEN_FILE" ]; then
  umask 077; openssl rand -base64 32 | tr -d '\n' > "$TOKEN_FILE"; chmod 600 "$TOKEN_FILE"
fi
# Passed by name so the token never appears in the docker command line or ps output.
export NEPTUNE_MEMORY_MUSE_TOKEN="$(cat "$TOKEN_FILE")"
j() { python3 -c "import json,sys;print(json.load(open('$DEP')).get('$1',''))"; }
exec docker run --rm -i --init --name neptune-memory-muse-adapter \
  -p "127.0.0.1:${PORT}:${PORT}" \
  --mount type=volume,source=neptune-memory-muse-state,target=/data \
  --mount "type=bind,source=$(j credential_file),target=/run/aws/credentials,readonly" \
  --mount "type=bind,source=${HERE},target=/muse,readonly" \
  --mount "type=bind,source=$HOME/neptune-memory-local/codex-local/embedding-config.json,target=/run/neptune/embedding-config.json,readonly" \
  -e "NEPTUNE_GRAPH_ID=$(j graph_id)" -e "AWS_DEFAULT_REGION=$(j region)" \
  -e AWS_SHARED_CREDENTIALS_FILE=/run/aws/credentials \
  -e "AWS_PROFILE=$(j runtime_profile)" -e "NEPTUNE_MEMORY_AWS_PROFILE=$(j runtime_profile)" \
  -e NEPTUNE_MEMORY_USER_LOGIN=vjsz -e NEPTUNE_MEMORY_AGENT_NAME=muse-mac-studio \
  -e NEPTUNE_MEMORY_SURFACE_ID=muse-http-adapter -e NEPTUNE_MEMORY_SUMMARY_MODEL=off \
  -e NEPTUNE_MEMORY_EMBEDDING_CONFIG=/run/neptune/embedding-config.json \
  -e NEPTUNE_MEMORY_OLLAMA_URL=http://host.docker.internal:11435 \
  -e NEPTUNE_MEMORY_OLLAMA_ALLOW_DOCKER_HOST=1 \
  -e "NEPTUNE_MEMORY_MUSE_PROFILE=${PROFILE}" -e NEPTUNE_MEMORY_BIND=0.0.0.0 -e "NEPTUNE_MEMORY_HTTP_PORT=${PORT}" \
  -e "NEPTUNE_MEMORY_PUBLIC_HOST=${PUBLIC_HOST}" \
  -e NEPTUNE_MEMORY_MUSE_TOKEN \
  --entrypoint python "${NEPTUNE_MEMORY_IMAGE:-$(j image)}" /muse/mcp_server_http.py
