# Muse read-only HTTP adapter (trial, not for upstream)

Files: `guard.py` (bearer + tool allowlist + host policy), `stub_server.py` (one fixed tool, no graph),
`mcp_server_http.py` (real server pruned to 10 read tools), `test_muse_adapter.py` (offline tests).

Run tests: `python -m pytest contrib/muse-adapter/test_muse_adapter.py -q`

Stage A (stub, no data): `NEPTUNE_MEMORY_MUSE_TOKEN=<token> NEPTUNE_MEMORY_PUBLIC_HOST=<tunnel host> python contrib/muse-adapter/stub_server.py`
Stage B (real, read-only IAM keys only): same variables plus the usual NEPTUNE_GRAPH_ID / AWS settings,
NEPTUNE_MEMORY_AGENT_NAME=muse-mac-studio and a distinct NEPTUNE_MEMORY_SURFACE_ID.

Binds 127.0.0.1 only; a tunnel is the sole ingress. Never use the neptune-memory-runtime profile here.
Excluded on purpose: AgentGet (mints agents by name), GraphQuery, Submit/Claim/ProcedureRun, every write tool.
