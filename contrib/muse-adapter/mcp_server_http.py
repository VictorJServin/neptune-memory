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
from guard import PROFILES, READ_ONLY_TOOLS, ReadOnlyGuard, transport_security  # noqa: E402


# 127.0.0.1 by default. Inside Docker the launcher sets 0.0.0.0 and publishes the port
# on the host's 127.0.0.1 only, so the tunnel is still the sole ingress.
BIND = os.environ.get("NEPTUNE_MEMORY_BIND", "127.0.0.1")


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


def build_app(mcp, token, public_hosts=(), port=8765, profile="read"):
    allowed = PROFILES[profile]
    tools = prune_to_allowlist(mcp, allowed)
    mcp.settings.host, mcp.settings.port = BIND, port
    # Set before streamable_http_app(): the session manager reads it once, lazily.
    mcp.settings.transport_security = transport_security(public_hosts)
    return ReadOnlyGuard(mcp.streamable_http_app(), token, allowed), tools


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = os.environ.get("NEPTUNE_MEMORY_MUSE_TOKEN", "")
    port = int(os.environ.get("NEPTUNE_MEMORY_HTTP_PORT", "8765"))
    hosts = os.environ.get("NEPTUNE_MEMORY_PUBLIC_HOST", "").split(",")
    # Same contract as the harness launcher (codex-local/launch.py): a fresh run
    # directory with its own session id, which the server requires before serving.
    import tempfile
    from pathlib import Path
    from neptune_memory.session_identity import mint_session_id, write_session_file
    os.umask(0o077)
    import shutil
    from neptune_memory.console_scripts import files_root
    helpers = Path.home() / ".neptune-memory" / "bin"
    helpers.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(Path(files_root()) / "bin" / "tmux" / "nm-run-state", helpers / "nm-run-state")
    root = Path.home() / "sessions"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    run_dir = Path(tempfile.mkdtemp(prefix="muse-", dir=root))
    write_session_file(run_dir, mint_session_id())
    os.chdir(run_dir)
    from neptune_memory.server import (
        mcp, _startup_credential_check, _startup_session_check)
    try:
        _startup_credential_check()
        _startup_session_check()
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    profile = os.environ.get("NEPTUNE_MEMORY_MUSE_PROFILE", "read")
    if profile not in PROFILES:
        print(f"unknown NEPTUNE_MEMORY_MUSE_PROFILE {profile!r}", file=sys.stderr)
        return 1
    app, tools = build_app(mcp, token, hosts, port, profile)
    logging.getLogger("neptune-memory-muse").info("profile=%s serving %d tools: %s", profile, len(tools), ", ".join(tools))
    import uvicorn
    uvicorn.run(app, host=BIND, port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
