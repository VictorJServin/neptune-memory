# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Agent definitions: AgentDefine, AgentGet, and AgentAssume returning them.

The outcome under test: a fresh process with no local agent files runs
AgentDefine, then AgentAssume, and gets the agent's instructions, tools,
procedures, constraints and default scope back. Everything below runs on an
in-memory fake of the graph and of the typed Procedure/Resource tools.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

AG = "https://g.example/actor/AG-00000001"
SCOPE = "https://g.example/scope/S-00000001"
PR_SKILL = "https://g.example/procedure/PR-00000002"
CN_RULE = "https://g.example/constraint/CN-00000003"


class FakeGraph:
    """Nodes and agent edges, plus versioned Procedures and Resources."""

    def __init__(self):
        self.agents = {AG: {"name": "doc-writer", "description": ""}}
        self.scopes = {SCOPE: "Payments Service"}
        self.procedures = {PR_SKILL: {"title": "Release runbook", "summary": "how to release",
                                      "versions": ["steps"]}}
        self.constraints = {CN_RULE: "Never push to mainline."}
        self.resources = {}
        self.edges = {}                     # (agent, predicate) -> [target ids]
        self.calls = []
        self.n = 10

    # ── the graph ────────────────────────────────────────────────────────
    def read(self, q, params=None):
        from neptune_memory.vocab import (MEMORY_CAPABILITY_MANIFEST, MEMORY_CONSTRAINT,
                                          MEMORY_DEFAULT_SCOPE, MEMORY_HAS_CONSTRAINT,
                                          MEMORY_INSTRUCTIONS, MEMORY_PROCEDURE,
                                          MEMORY_USES_PROCEDURE)
        p = params or {}
        if "AS instructions_id" in q:
            a = self.agents.get(p["aid"])
            if a is None:
                return []
            one = lambda pred: (self.edges.get((p["aid"], pred)) or [None])[0]  # noqa: E731
            ds = one(MEMORY_DEFAULT_SCOPE)
            return [{"id": p["aid"], "name": a["name"], "description": a["description"],
                     "instructions_id": one(MEMORY_INSTRUCTIONS),
                     "manifest_id": one(MEMORY_CAPABILITY_MANIFEST),
                     "scope_id": ds, "scope_name": self.scopes.get(ds)}]
        if f"`{MEMORY_USES_PROCEDURE}`]->(p)" in q:
            return [{"id": i, "title": self.procedures[i]["title"],
                     "summary": self.procedures[i]["summary"]}
                    for i in sorted(self.edges.get((p["aid"], MEMORY_USES_PROCEDURE), []))]
        if f"`{MEMORY_HAS_CONSTRAINT}`]->(c)" in q:
            return [{"id": i, "text": self.constraints[i]}
                    for i in sorted(self.edges.get((p["aid"], MEMORY_HAS_CONSTRAINT), []))]
        if f"(t:`{MEMORY_PROCEDURE}`" in q:
            return [{"id": p["tid"]}] if p["tid"] in self.procedures else []
        if f"(t:`{MEMORY_CONSTRAINT}`" in q:
            return [{"id": p["tid"]}] if p["tid"] in self.constraints else []
        raise AssertionError(f"unexpected read: {q}")

    def write(self, q, params=None):
        from neptune_memory import graph
        graph._check_destructive(q)         # every write must pass the guard
        p = params or {}
        self.calls.append(q)
        if "DELETE r" in q:
            pred = q.split("[r:`", 1)[1].split("`", 1)[0]
            self.edges[(p["aid"], pred)] = []
            return []
        if "MERGE (a)-[:`" in q:
            pred = q.split("MERGE (a)-[:`", 1)[1].split("`", 1)[0]
            self.edges.setdefault((p["aid"], pred), [])
            if p["tid"] not in self.edges[(p["aid"], pred)]:
                self.edges[(p["aid"], pred)].append(p["tid"])
            return []
        if "SET a." in q:
            self.agents[p["aid"]]["description"] = p["d"]
            return []
        raise AssertionError(f"unexpected write: {q}")

    def new_id(self, kind):
        self.n += 1
        return f"https://g.example/{kind}/{'PR' if kind == 'procedure' else 'R'}-{self.n:08d}"

    # ── the typed tools AgentDefine writes through ──────────────────────
    def ProcedureCreate(self, title, body, scope_id=None, **_kw):
        pid = self.new_id("procedure")
        self.procedures[pid] = {"title": title, "summary": "", "versions": [body], "scope": scope_id}
        return json.dumps({"id": pid, "current_version": 1})

    def ProcedureUpdate(self, procedure_id, expected_version, body=None, **_kw):
        proc = self.procedures[procedure_id]
        assert expected_version == len(proc["versions"]), "CAS on the current version"
        proc["versions"].append(body)
        return json.dumps({"id": procedure_id, "current_version": len(proc["versions"])})

    def ProcedureGet(self, procedure_id, **_kw):
        proc = self.procedures[procedure_id]
        return json.dumps({"id": procedure_id, "body": proc["versions"][-1],
                           "current_version": len(proc["versions"])})

    def ResourceCreate(self, content_body=None, tags=None, **_kw):
        rid = self.new_id("resource")
        self.resources[rid] = {"versions": [content_body], "tags": tags}
        return json.dumps({"id": rid, "current_version": 1})

    def ResourceUpdate(self, resource_id, expected_version, content_body=None, **_kw):
        res = self.resources[resource_id]
        assert expected_version == len(res["versions"])
        res["versions"].append(content_body)
        return json.dumps({"id": resource_id, "current_version": len(res["versions"])})

    def ResourceGet(self, resource_id, include_content=False, **_kw):
        res = self.resources[resource_id]
        return json.dumps({"id": resource_id, "current_version": len(res["versions"]),
                           "version": {"body": res["versions"][-1]}})


@pytest.fixture
def fake(monkeypatch, tmp_path):
    from neptune_memory import graph, server
    monkeypatch.setattr(graph, "_endpoint", "https://g.example")   # @base of replies
    g = FakeGraph()
    monkeypatch.setattr(server, "_query_read", g.read)
    monkeypatch.setattr(server, "_query_write", g.write)
    for name in ("ProcedureCreate", "ProcedureUpdate", "ProcedureGet",
                 "ResourceCreate", "ResourceUpdate", "ResourceGet"):
        monkeypatch.setattr(server, name, getattr(g, name))
    monkeypatch.setattr(server, "_resolve_agent_arg",
                        lambda ref: ({"id": AG, "name": "doc-writer", "minted": False}, None))
    monkeypatch.setattr(server, "_resolve_scope_arg",
                        lambda ref: ({"id": SCOPE, "name": "Payments Service", "note": None}, None)
                        if ref in ("Payments Service", "S-00000001", SCOPE)
                        else (None, {"error": "scope not found"}))
    monkeypatch.setattr(server, "_resolve_id",
                        lambda ref: ref if ref.startswith("https://") else
                        {"PR-00000002": PR_SKILL, "CN-00000003": CN_RULE}.get(ref, ref))
    return g


TOOLS = [{"name": "GraphSearch", "server": "neptune-memory", "required": True,
          "probe": "GraphSearch('x', limit=1) returns results",
          "activation": {"kiro": "add neptune-memory to the agent's mcpServers",
                         "claude-code": "claude mcp add neptune-memory ...",
                         "codex": "add [mcp_servers.neptune-memory] to config.toml"}},
         {"name": "slack", "server": "slack-mcp", "required": False, "probe": "",
          "activation": {}}]


def _define(**kw):
    from neptune_memory import server
    return json.loads(server.AgentDefine("doc-writer", **kw))


def test_define_creates_every_part(fake):
    d = _define(instructions="# You write docs", tools=TOOLS, procedures=["PR-00000002"],
                constraints=["CN-00000003"], default_scope="Payments Service",
                description="writes the docs")
    assert d["instructions"]["text"] == "# You write docs"
    assert d["instructions"]["version"] == 1
    assert [t["name"] for t in d["tools"]] == ["GraphSearch", "slack"]
    assert d["tools"][0]["activation"]["codex"].startswith("add [mcp_servers")
    assert d["procedures"] == [{"id": PR_SKILL, "title": "Release runbook",
                                "summary": "how to release"}]
    assert d["constraints"] == [{"id": CN_RULE, "text": "Never push to mainline."}]
    assert d["default_scope"] == {"id": SCOPE, "name": "Payments Service"}
    assert d["description"] == "writes the docs"
    assert set(d["changed"]) == {"description", "instructions", "tools", "procedures",
                                 "constraints", "default_scope"}
    # The instructions Procedure is titled after the agent and lives in its scope;
    # the manifest is a Resource tagged capability-manifest.
    ins = fake.procedures[d["instructions"]["procedure_id"]]
    assert ins["title"] == "doc-writer instructions" and ins["scope"] == SCOPE
    (res,) = fake.resources.values()
    assert res["tags"] == ["capability-manifest"]


def test_changed_instructions_add_a_version_and_same_text_adds_none(fake):
    first = _define(instructions="v1")
    pid = first["instructions"]["procedure_id"]
    same = _define(instructions="v1")
    assert same["changed"] == [] and len(fake.procedures[pid]["versions"]) == 1
    second = _define(instructions="v2")
    assert second["instructions"] == {"procedure_id": pid, "version": 2, "text": "v2"}


def test_changed_tools_version_the_manifest(fake):
    _define(tools=TOOLS)
    assert _define(tools=TOOLS)["changed"] == []
    d = _define(tools=TOOLS[:1])
    (res,) = fake.resources.values()
    assert len(res["versions"]) == 2 and [t["name"] for t in d["tools"]] == ["GraphSearch"]


def test_sets_are_replaced_left_or_cleared(fake):
    _define(procedures=["PR-00000002"], constraints=["CN-00000003"])
    kept = _define(instructions="x")                  # None leaves them unchanged
    assert len(kept["procedures"]) == 1 and len(kept["constraints"]) == 1
    cleared = _define(procedures=[], constraints=[])
    assert cleared["procedures"] == [] and cleared["constraints"] == []


def test_unknown_procedure_is_refused(fake):
    from neptune_memory import server
    d = json.loads(server.AgentDefine("doc-writer", procedures=["PR-deadbeef"]))
    assert "procedure not found" in json.dumps(d)


def test_a_tool_without_a_name_is_refused(fake):
    from neptune_memory import server
    d = json.loads(server.AgentDefine("doc-writer", tools=[{"server": "x"}]))
    assert "each tool needs a name" in json.dumps(d)


def test_agent_get_shape(fake):
    from neptune_memory import server
    _define(instructions="role", tools=TOOLS, default_scope="Payments Service")
    d = json.loads(server.AgentGet("doc-writer"))
    for key in ("agent_id", "name", "description", "instructions", "tools",
                "procedures", "constraints", "default_scope"):
        assert key in d
    assert set(d["instructions"]) == {"procedure_id", "version", "text"}
    assert "tools_manifest" not in d


# ── AgentAssume ─────────────────────────────────────────────────────────

@pytest.fixture
def assume(fake, monkeypatch):
    """AgentAssume with the pane/run machinery replaced: what it binds is recorded."""
    from neptune_memory import server
    bound = {}

    def fake_pane(agent, scope, model):
        bound["agent"], bound["scope"] = agent, scope
        out = {"agent_id": agent["id"], "name": agent["name"], "stuck": True}
        if scope:
            out.update({"scope_id": scope["id"], "scope_name": scope["name"],
                        "agent_run_id": "https://g.example/agent-run/AR-00000009"})
        else:
            out.update({"agent_run_id": None, "note": "no scope bound"})
        return out
    monkeypatch.setattr(server, "_assume_pane", fake_pane)
    monkeypatch.setattr(server, "ConstraintList", lambda scope_id, scope_walk: json.dumps(
        {"constraints": [{"id": "https://g.example/constraint/CN-0000000a",
                          "description": "Scope rule."}]}))
    return bound


def test_a_fresh_process_becomes_the_defined_agent(fake, assume, tmp_path, monkeypatch):
    """THE outcome: define, then assume with no scope and no local files, and get
    the whole definition and the default scope back."""
    from neptune_memory import server
    monkeypatch.setenv("HOME", str(tmp_path))           # no local agent files at all
    _define(instructions="# You write docs", tools=TOOLS, procedures=["PR-00000002"],
            constraints=["CN-00000003"], default_scope="Payments Service")
    r = json.loads(server.AgentAssume("doc-writer"))
    assert assume["scope"]["id"] == SCOPE, "the agent's default scope is bound"
    assert r["scope_id"] == SCOPE
    d = r["definition"]
    assert d["instructions"]["text"] == "# You write docs"
    assert [t["name"] for t in d["tools"]] == ["GraphSearch", "slack"]
    assert d["procedures"][0]["id"] == PR_SKILL
    assert d["constraints"][0]["id"] == CN_RULE
    assert d["default_scope"]["id"] == SCOPE
    assert r["scope_constraints"] == [{"id": "https://g.example/constraint/CN-0000000a",
                                       "text": "Scope rule."}]
    assert r["note"].startswith("You are now doc-writer. Follow definition.instructions")


def test_an_explicit_scope_wins_over_the_default(fake, assume, monkeypatch):
    from neptune_memory import server
    other = {"id": "https://g.example/scope/S-0000000b", "name": "Other", "note": None}
    monkeypatch.setattr(server, "_resolve_scope_arg", lambda ref: (other, None))
    from neptune_memory.vocab import MEMORY_DEFAULT_SCOPE
    fake.edges[(AG, MEMORY_DEFAULT_SCOPE)] = [SCOPE]      # the agent has a default scope
    json.loads(server.AgentAssume("doc-writer", scope="Other"))
    assert assume["scope"]["id"] == other["id"]


def test_an_undefined_agent_still_assumes_and_is_told_how_to_define_itself(fake, assume):
    from neptune_memory import server
    r = json.loads(server.AgentAssume("doc-writer"))
    assert r["definition"]["instructions"]["text"] == ""
    assert r["definition"]["tools"] == []
    assert "no definition exists for it yet" in r["note"]
    assert "AgentDefine(" in r["note"]
    assert assume["scope"] is None, "no default scope, none bound"


def test_scope_reference_accepts_the_path_form_every_tool_prints(monkeypatch):
    """scope/S-xxxx (as printed by every tool and kept in projects.json) is an id,
    not a name: it must resolve the scope, not fall through to a name search."""
    from neptune_memory import graph, server
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://g.example")
    seen = {}

    def read(q, params=None):
        seen.update(params or {})
        return [{"id": "https://g.example/scope/S-0123456789ab", "name": "Dev"}]
    monkeypatch.setattr(server, "_query_read", read)
    for ref in ("scope/S-0123456789ab", "S-0123456789ab", "https://g.example/scope/S-0123456789ab"):
        found, err = server._resolve_scope_arg(ref)
        assert err is None and found["name"] == "Dev", ref
        assert seen["sid"].endswith("scope/S-0123456789ab")
