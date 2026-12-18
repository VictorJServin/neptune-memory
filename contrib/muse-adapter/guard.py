"""Shared pieces of the Muse read-only HTTP adapter: bearer guard and host policy.

Pure ASGI; no NeptuneMemory imports, so it is unit-testable on its own.
"""
from __future__ import annotations

import hmac
import json
import logging

log = logging.getLogger("neptune-memory-muse")

MAX_BODY_BYTES = 1_048_576

# Read tools only. AgentGet is excluded on purpose: given a name that matches
# nothing it mints a new agent node (a graph write). GraphQuery is excluded
# until its read-only guard is proven.
READ_ONLY_TOOLS = frozenset({
    "ScopeList", "GraphSearch", "ResourceGet", "ProcedureGet", "IBISGetIssue",
    "ScopeGetIssues", "ConstraintList", "TaskList", "TaskGet", "ServerVersion",
})


# Added by the "write" profile. Muse acts through these as muse-mac-studio.
# Still excluded: Submit, Claim, ProcedureRun, TaskAwait (start workers on the Mac),
# GraphQuery, ConsultExpert, MCACritique, AgentDefine, ConstraintAdd/Update,
# ProcedureCreate/Update, ScopeAdd*/Remove* and Actor* edits, CreateEntity, RoomPost, SteeringRule*.
WRITE_TOOLS = frozenset({
    "AgentAssume", "AgentRelease", "SetModel",
    "EpisodeCreate", "TaskCreate", "TaskUpdate", "TaskCancel",
    "ResourceCreate", "ResourceUpdate",
    "IBISCreateIssue", "IBISAddPosition", "IBISAddArgument", "IBISAddEvidence",
    "DecisionRecord",
    "ScopeCreate",
})

PROFILES = {"read": READ_ONLY_TOOLS, "write": READ_ONLY_TOOLS | WRITE_TOOLS}

# Arguments that make the server read a local file, an s3 object or a URL on the
# caller's behalf. ResourceCreate(source="file:///run/aws/credentials",
# copy_to_s3=True) would copy the container's AWS keys into S3, readable back via
# ResourceGet. Only content_body is allowed.
BLOCKED_ARGS = {
    "ResourceCreate": frozenset({"source", "uri", "copy_to_s3"}),
    "ResourceUpdate": frozenset({"source", "uri", "copy_to_s3"}),
}


def transport_security(public_hosts):
    """DNS-rebinding policy that also accepts the tunnel's hostname(s).

    FastMCP defaults to localhost-only Host headers, which makes every request
    through a tunnel fail with 421 'Invalid Host header'.
    """
    from mcp.server.transport_security import TransportSecuritySettings
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    for h in public_hosts:
        h = h.strip()
        if h:
            hosts += [h, f"{h}:*"]
            origins.append(f"https://{h}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts, allowed_origins=origins)


class ReadOnlyGuard:
    """Bearer token (constant-time) plus a tools/call allowlist, as ASGI middleware."""

    def __init__(self, app, token: str, allowed_tools=READ_ONLY_TOOLS, blocked_args=BLOCKED_ARGS):
        if not token:
            raise ValueError("bearer token is required; refusing to start open")
        self.app = app
        self._token = token.encode()
        self.allowed_tools = frozenset(allowed_tools)
        self.blocked_args = blocked_args

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        auth = headers.get("authorization", "")
        presented = auth[7:].encode() if auth[:7].lower() == "bearer " else b""
        if not hmac.compare_digest(presented, self._token):
            log.warning("401 %s %s", scope["method"], scope["path"])
            await self._reject(send, 401, None, "unauthorized",
                               [(b"www-authenticate", b'Bearer realm="neptune-memory"')])
            return
        if scope["method"] != "POST":
            await self.app(scope, receive, send)
            return

        body, messages = b"", []
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            if len(body) > MAX_BODY_BYTES:
                await self._reject(send, 413, None, "request too large")
                return
            if not message.get("more_body"):
                break

        verdict = self._check(body)
        if verdict:
            status, rpc_id, reason = verdict
            log.warning("%s %s: %s", status, scope["path"], reason)
            await self._reject(send, status, rpc_id, reason)
            return

        replay = iter(messages)

        async def replay_receive():
            try:
                return next(replay)
            except StopIteration:
                return await receive()

        # Audit line per allowed tool call: name and HTTP status only, never
        # the arguments or the token. Lets the owner match a ledger to the log.
        names = self._tool_names(body)
        if names:
            log.info("CALL %s", ",".join(names))

        async def audit_send(message):
            if names and message["type"] == "http.response.start":
                log.info("DONE %s http=%s", ",".join(names), message["status"])
            await send(message)

        await self.app(scope, replay_receive, audit_send)

    @staticmethod
    def _tool_names(body: bytes):
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return []
        out = []
        for entry in (payload if isinstance(payload, list) else [payload]):
            if isinstance(entry, dict) and entry.get("method") == "tools/call":
                out.append(str((entry.get("params") or {}).get("name")))
        return out

    def _check(self, body: bytes):
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return 400, None, "invalid JSON"
        for entry in (payload if isinstance(payload, list) else [payload]):
            if not isinstance(entry, dict):
                return 400, None, "invalid JSON-RPC entry"
            if entry.get("method") == "tools/call":
                name = (entry.get("params") or {}).get("name")
                if name not in self.allowed_tools:
                    return 403, entry.get("id"), f"tool not allowed: {name!r}"
                args = (entry.get("params") or {}).get("arguments") or {}
                for key in self.blocked_args.get(name, ()):
                    if isinstance(args, dict) and args.get(key) not in (None, "", False):
                        return 403, entry.get("id"), f"argument not allowed: {name}.{key}"
        return None

    @staticmethod
    async def _reject(send, status, rpc_id, reason, extra=()):
        body = json.dumps({"jsonrpc": "2.0", "id": rpc_id,
                           "error": {"code": -32000, "message": reason}}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()), *extra]})
        await send({"type": "http.response.body", "body": body})
