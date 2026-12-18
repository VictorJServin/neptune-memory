"""NeptuneMemory read-only Streamable HTTP adapter for the Muse trial.

Serves the real server's tools, pruned to READ_ONLY_TOOLS, on 127.0.0.1 only.
Run with dedicated read-only AWS credentials, never the shared runtime profile.

Env: NEPTUNE_MEMORY_MUSE_TOKEN (required), NEPTUNE_MEMORY_PUBLIC_HOST,
NEPTUNE_MEMORY_HTTP_PORT (default 8765), NEPTUNE_MEMORY_AGENT_NAME=muse-mac-studio,
NEPTUNE_MEMORY_SURFACE_ID, plus the usual NEPTUNE_GRAPH_ID / AWS settings.
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from guard import READ_ONLY_TOOLS, ReadOnlyGuard, transport_security  # noqa: E402


def prune_to_allowlist(mcp, allowed=READ_ONLY_TOOLS):
    """Remove every other tool; raise unless the registry is exactly *allowed*."""
    registry = mcp._tool_manager._tools
    missing = set(allowed) - set(registry)
    if missing:
        raise RuntimeError(f"allowlisted tools not registered: {sorted(missing)}")
    for name in sorted(set(registry) - set(allowed)):
        mcp.remove_tool(name)
    if set(registry) != set(allowed):
        raise RuntimeError(f"pruning failed; remaining={sorted(registry)}")
    return sorted(registry)


def build_app(mcp, token, public_hosts=(), port=8765):
    tools = prune_to_allowlist(mcp)
    mcp.settings.host, mcp.settings.port = "127.0.0.1", port
    # Set before streamable_http_app(): the session manager reads it once, lazily.
    mcp.settings.transport_security = transport_security(public_hosts)
    return ReadOnlyGuard(mcp.streamable_http_app(), token), tools


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = os.environ.get("NEPTUNE_MEMORY_MUSE_TOKEN", "")
    port = int(os.environ.get("NEPTUNE_MEMORY_HTTP_PORT", "8765"))
    hosts = os.environ.get("NEPTUNE_MEMORY_PUBLIC_HOST", "").split(",")
    from neptune_memory.server import (
        mcp, _startup_credential_check, _startup_session_check)
    try:
        _startup_credential_check()
        _startup_session_check()
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    app, tools = build_app(mcp, token, hosts, port)
    logging.getLogger("neptune-memory-muse").info("serving read-only tools: %s", ", ".join(tools))
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
