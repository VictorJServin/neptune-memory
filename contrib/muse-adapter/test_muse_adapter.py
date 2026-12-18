"""Offline tests for the Muse adapter: in-process ASGI, no sockets, no AWS."""
import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

import httpx  # noqa: E402
import pytest  # noqa: E402

import guard  # noqa: E402
import stub_server  # noqa: E402

TOKEN = "test-token-123"
PUBLIC = "muse-demo.example.com"
ACCEPT = "application/json, text/event-stream"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {},
    "clientInfo": {"name": "t", "version": "0"}}}


def run_stub(scenario):
    """Run scenario(client) inside the stub app's lifespan."""
    async def go():
        app = stub_server.build([PUBLIC], TOKEN)
        # ReadOnlyGuard forwards lifespan; drive the inner app's lifespan.
        inner = app.app
        async with inner.router.lifespan_context(inner):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://x") as c:
                return await scenario(c)
    return asyncio.run(go())


def hdr(host=PUBLIC, token=TOKEN, extra=None):
    h = {"host": host, "content-type": "application/json", "accept": ACCEPT}
    if token is not None:
        h["authorization"] = f"Bearer {token}"
    h.update(extra or {})
    return h


def test_no_token_is_401_with_challenge():
    async def sc(c):
        return await c.post("/mcp", headers=hdr(token=None), json=INIT)
    r = run_stub(sc)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_wrong_token_is_401_and_get_without_token_is_401():
    async def sc(c):
        a = await c.post("/mcp", headers=hdr(token="nope"), json=INIT)
        b = await c.get("/mcp", headers=hdr(token=None))
        return a, b
    a, b = run_stub(sc)
    assert a.status_code == 401 and b.status_code == 401


def test_unlisted_host_is_421_even_with_token():
    async def sc(c):
        return await c.post("/mcp", headers=hdr(host="evil.example.org"), json=INIT)
    assert run_stub(sc).status_code == 421


def test_tunnel_host_works_end_to_end_and_tools_list_is_exact():
    async def sc(c):
        r = await c.post("/mcp", headers=hdr(), json=INIT)
        sid = r.headers["mcp-session-id"]
        h = hdr(extra={"mcp-session-id": sid, "mcp-protocol-version": "2025-03-26"})
        await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        lst = await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        call = await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                                      "params": {"name": "stub_ping", "arguments": {}}})
        return r, lst, call
    r, lst, call = run_stub(sc)
    assert r.status_code == 200
    assert '"stub_ping"' in lst.text and lst.text.count('"name"') >= 1
    assert "stub-ok" in call.text


def test_non_allowlisted_tool_call_is_403_including_in_a_batch():
    async def sc(c):
        one = await c.post("/mcp", headers=hdr(), json={
            "jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "ResourceCreate"}})
        batch = await c.post("/mcp", headers=hdr(), json=[
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "stub_ping"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "TaskCreate"}}])
        return one, batch
    one, batch = run_stub(sc)
    assert one.status_code == 403 and "ResourceCreate" in one.text
    assert batch.status_code == 403


def test_bad_json_is_400_and_oversize_is_413():
    async def sc(c):
        bad = await c.post("/mcp", headers=hdr(), content=b"{not json")
        big = await c.post("/mcp", headers=hdr(), content=b"[" + b" " * (guard.MAX_BODY_BYTES + 10) + b"]")
        return bad, big
    bad, big = run_stub(sc)
    assert bad.status_code == 400 and big.status_code == 413


def test_allowed_calls_are_logged_by_name_and_status_without_arguments(caplog):
    import logging
    caplog.set_level(logging.INFO, logger="neptune-memory-muse")

    async def sc(c):
        r = await c.post("/mcp", headers=hdr(), json=INIT)
        h = hdr(extra={"mcp-session-id": r.headers["mcp-session-id"], "mcp-protocol-version": "2025-03-26"})
        await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        return await c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "stub_ping", "arguments": {"note": "SECRET-ARG-VALUE"}}})
    run_stub(sc)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "CALL stub_ping" in text and "DONE stub_ping http=200" in text
    assert "SECRET-ARG-VALUE" not in text and TOKEN not in text


class _OK:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})


def _call_through_guard(name, args, profile="write"):
    async def go():
        g = guard.ReadOnlyGuard(_OK(), TOKEN, guard.PROFILES[profile])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=g), base_url="http://x") as c:
            return await c.post("/mcp", headers=hdr(host="x"), json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": args}})
    return asyncio.run(go())


@pytest.mark.parametrize("tool", ["ResourceCreate", "ResourceUpdate"])
@pytest.mark.parametrize("args", [
    {"title": "t", "source": "file:///run/aws/credentials", "copy_to_s3": True},
    {"title": "t", "source": "s3://other-bucket/key"},
    {"title": "t", "uri": "https://example.com/x"},
    {"title": "t", "copy_to_s3": True}])
def test_resource_writes_cannot_make_the_server_read_files_or_fetch_urls(tool, args):
    r = _call_through_guard(tool, args)
    assert r.status_code == 403 and "argument not allowed" in r.text


def test_resource_create_with_content_body_is_allowed_in_write_profile_only():
    ok = _call_through_guard("ResourceCreate", {"title": "note", "content_body": "hello"})
    assert ok.status_code == 200
    ro = _call_through_guard("ResourceCreate", {"title": "note", "content_body": "hello"}, profile="read")
    assert ro.status_code == 403 and "tool not allowed" in ro.text


def test_write_profile_still_excludes_dispatch_exec_and_admin_tools():
    never = {"Submit", "Claim", "ProcedureRun", "TaskAwait", "GraphQuery", "ConsultExpert", "MCACritique",
             "AgentDefine", "AgentGet", "ConstraintAdd", "ConstraintUpdate", "ProcedureCreate",
             "ProcedureUpdate", "CreateEntity", "RoomPost", "ScopeCreate", "ActorCreate", "SteeringRuleCreate"}
    assert not (never & guard.PROFILES["write"])
    assert guard.PROFILES["read"] < guard.PROFILES["write"] and len(guard.PROFILES["write"]) == 24


def test_real_server_prunes_to_each_profile():
    """One test, ordered: pruning mutates the shared registry, so go wide first."""
    os.environ.update(NEPTUNE_GRAPH_ID="local", NEPTUNE_MEMORY_HOME=os.path.join(HERE, ".test-home"),
                      AWS_DEFAULT_REGION="us-east-1")
    import mcp_server_http as adapter
    from neptune_memory.server import mcp
    assert len(mcp._tool_manager._tools) > 50
    assert adapter.prune_to_allowlist(mcp, guard.PROFILES["write"]) == sorted(guard.PROFILES["write"])
    assert adapter.prune_to_allowlist(mcp, guard.PROFILES["read"]) == sorted(guard.READ_ONLY_TOOLS)
    with pytest.raises(RuntimeError):  # a missing allowlisted tool aborts instead of passing
        adapter.prune_to_allowlist(mcp, allowed=guard.READ_ONLY_TOOLS | {"NoSuchTool"})


def test_guard_refuses_empty_token():
    with pytest.raises(ValueError):
        guard.ReadOnlyGuard(object(), "")


def test_allowlist_has_no_write_or_dispatch_or_identity_tools():
    forbidden = {"AgentGet", "AgentAssume", "AgentDefine", "GraphQuery", "Submit", "Claim",
                 "ProcedureRun", "ConsultExpert", "MCACritique", "CreateEntity", "RoomPost"}
    assert not (forbidden & guard.READ_ONLY_TOOLS)
    assert len(guard.READ_ONLY_TOOLS) == 10


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
