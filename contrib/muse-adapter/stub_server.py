"""Stub MCP server for the Muse connector trial. Touches no graph, no AWS, no data.

One fixed tool. Purpose: learn whether Muse accepts a custom Streamable HTTP
URL, which auth it performs, and whether a second surface reaches it.

Env: NEPTUNE_MEMORY_MUSE_TOKEN (required), NEPTUNE_MEMORY_PUBLIC_HOST
(tunnel hostname, no scheme), NEPTUNE_MEMORY_HTTP_PORT (default 8765).
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guard import ReadOnlyGuard, transport_security  # noqa: E402

from mcp.server.fastmcp import FastMCP  # noqa: E402


def build(public_hosts=(), token="x", port=8765):
    mcp = FastMCP("neptune-memory-stub", host="127.0.0.1", port=port,
                  transport_security=transport_security(public_hosts))

    @mcp.tool()
    def stub_ping(note: str = "") -> str:
        """Return a fixed marker. Reads nothing and writes nothing."""
        return "stub-ok: neptune-memory-stub reached; no graph, no AWS, no data"

    return ReadOnlyGuard(mcp.streamable_http_app(), token, {"stub_ping"})


def main():
    logging.basicConfig(level=logging.INFO)
    token = os.environ.get("NEPTUNE_MEMORY_MUSE_TOKEN", "")
    port = int(os.environ.get("NEPTUNE_MEMORY_HTTP_PORT", "8765"))
    hosts = os.environ.get("NEPTUNE_MEMORY_PUBLIC_HOST", "").split(",")
    import uvicorn
    uvicorn.run(build(hosts, token, port), host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
