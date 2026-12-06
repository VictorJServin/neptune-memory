# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Graph-independent tests for the AgentRun lifecycle and the identity tools."""

import json
from pathlib import Path

import pytest


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-secret-123")
    monkeypatch.setenv("NEPTUNE_MEMORY_SURFACE_KEY", "test-surface-key-32-bytes-minimum!!")
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_RUN_DIR", str(tmp_path / "runs"))
    return tmp_path / "runs"


def _same_pane_row(run_id, *, last_at="2026-08-08T14:59:00.000Z"):
    """A candidate row for an open run of THIS pane (the run_dir surface)."""
    from neptune_memory.agent_runs import surface_fingerprint
    return {"id": run_id, "surface": surface_fingerprint("surface-secret-123", key=b"test-key"),
            "last_at": last_at, "started": "2026-08-08T14:00:00.000Z", "same_session": False}


def test_surface_fingerprint_is_stable_and_pseudonymous(run_dir):
    from neptune_memory.agent_runs import surface_fingerprint

    first = surface_fingerprint("surface-secret-123", key=b"test-key")
    second = surface_fingerprint("surface-secret-123", key=b"test-key")

    assert first == second
    assert "surface-secret-123" not in first
    assert len(first) == 64


def test_context_fingerprint_is_order_independent():
    from neptune_memory.agent_runs import context_fingerprint

    left = context_fingerprint(
        procedure_versions=["PR-2/v/1", "PR-1/v/3"],
        manifest_versions=["R-1/v/2"],
        constraint_ids=["CN-b", "CN-a"],
        evaluation_taxonomy="quality-cost-speed/v1",
    )
    right = context_fingerprint(
        procedure_versions=["PR-1/v/3", "PR-2/v/1"],
        manifest_versions=["R-1/v/2"],
        constraint_ids=["CN-a", "CN-b"],
        evaluation_taxonomy="quality-cost-speed/v1",
    )

    assert left == right
    assert len(left) == 64


def test_start_agent_run_atomically_closes_predecessor_and_persists_active_run(run_dir):
    from neptune_memory.agent_runs import active_run_id, start_agent_run

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        if "RETURN open.id AS id" in cypher:
            return [_same_pane_row("https://graph.example/agent-run/AR-old")]
        return [{"id": "https://graph.example/agent-run/AR-new", "previous_id": "https://graph.example/agent-run/AR-old"}]

    result = start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        agent="Developer",
        harness="kiro-cli",
        harness_version="1.2.3",
        model="model-x",
        context_snapshot="ctx-123",
        query=query,
        run_id="https://graph.example/agent-run/AR-new",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-08-08T15:00:00+00:00",
        surface_key=b"test-key",
    )

    assert result["id"] == "https://graph.example/agent-run/AR-new"
    assert result["previous_id"] == "https://graph.example/agent-run/AR-old"
    assert active_run_id() == "https://graph.example/agent-run/AR-new"
    assert len(calls) == 2
    preflight, preflight_params = calls[0]
    cypher, params = calls[1]
    assert "RETURN open.id AS id" in preflight
    # Candidates are read by SCOPE; the pane (surface), plain-terminal
    # (session) and staleness checks are applied to what comes back.
    assert preflight_params["scope"] == params["scope"]
    assert preflight_params["session"] == params["session"]
    assert "surface" not in preflight_params
    assert params["close_ids"] == ["https://graph.example/agent-run/AR-old"]
    assert "AgentRun" in cypher
    assert "Activity" in cypher
    assert "endedAtTime" in cypher
    assert "wasInformedBy" in cypher
    assert "HarnessVersion" in cypher
    assert "ModelVersion" in cypher
    assert "ScopeContextSnapshot" in cypher
    assert params["surface"] != "surface-secret-123"
    assert params["model"] == "model-x"
    assert params["agent"] == "Developer"
    # The scope's name is not a run dimension at all: it never reaches Cypher.
    assert "scope_name" not in params


def test_start_agent_run_records_unknown_values_without_guessing(run_dir):
    from neptune_memory.agent_runs import start_agent_run

    captured = {}

    def query(cypher, params=None, **_kw):
        captured.update(params or {})
        return [{"id": "https://graph.example/agent-run/AR-unknown", "previous_id": None}]

    start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        query=query,
        run_id="https://graph.example/agent-run/AR-unknown",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-08-08T15:00:00+00:00",
        surface_key=b"test-key",
    )

    assert captured["harness"] == "(unknown)"
    assert captured["harness_version"] == "(unknown)"
    assert captured["model"] == "(unknown)"
    assert captured["agent"] == "(unknown)"
    assert captured["context"] == "(unknown)"


def test_close_agent_run_keeps_local_pointer_when_graph_close_fails(run_dir):
    from neptune_memory.agent_runs import close_agent_run, set_active_run_id

    set_active_run_id("agent-run/AR-live")

    def broken_query(cypher, params=None):
        raise RuntimeError("graph unavailable")

    with pytest.raises(RuntimeError, match="graph unavailable"):
        close_agent_run(query=broken_query, now="2026-08-08T15:05:00+00:00")

    from neptune_memory.agent_runs import active_run_id
    assert active_run_id() == "agent-run/AR-live"


def test_close_agent_run_closes_then_removes_local_pointer(run_dir):
    from neptune_memory.agent_runs import active_run_id, close_agent_run, set_active_run_id

    set_active_run_id("agent-run/AR-live")
    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "agent-run/AR-live"}]

    assert close_agent_run(query=query, now="2026-08-08T15:05:00+00:00") is True
    assert active_run_id() is None
    assert calls[0][1]["id"] == "agent-run/AR-live"
    assert "endedAtTime" in calls[0][0]


def _assume_env(monkeypatch, *, person="https://graph.example/actor/P-1",
                agent_rows=None, writes=None, reads=None):
    """Stub the graph and pane for AgentAssume / ScopeAssume.

    Scope-resolution reads return the Development scope; agent reads return
    `agent_rows` (default: one SoftwareAgent named writer-agent). Every Cypher
    sent is captured in `reads` / `writes` for assertions.
    """
    import neptune_memory.graph as graph
    import neptune_memory.server as server
    import neptune_memory.attribution as telemetry

    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-1")
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "writer-agent")
    monkeypatch.setenv("NEPTUNE_MEMORY_HARNESS", "kiro-cli")
    monkeypatch.setenv("NEPTUNE_MEMORY_HARNESS_VERSION", "2026.8")
    # Id resolution goes through graph._iri, which needs an endpoint. Without
    # this the test only passed when an earlier test happened to leak
    # NEPTUNE_GRAPH_ID into the process env.
    monkeypatch.setenv("NEPTUNE_GRAPH_ID", "test-graph")
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.delenv("NEPTUNE_MEMORY_PERSONA", raising=False)
    monkeypatch.delenv("NEPTUNE_MEMORY_AGENT_IRI", raising=False)
    agent_rows = ([{"id": "https://graph.example/actor/AG-1", "name": "writer-agent"}]
                  if agent_rows is None else agent_rows)
    reads = [] if reads is None else reads
    writes = [] if writes is None else writes
    scope_row = [{"id": "scope/S-deadbeef", "name": "Development"}]

    def read(cypher, params=None, **_kw):
        reads.append((cypher, params or {}))
        if graph.PROV_SOFTWARE_AGENT in cypher:
            return agent_rows
        return scope_row

    def write(cypher, params=None, **_kw):
        writes.append((cypher, params or {}))
        return [{"id": (params or {}).get("id")}]

    monkeypatch.setattr(server, "_query", read)
    monkeypatch.setattr(server, "_query_read", read)
    monkeypatch.setattr(server, "_query_write", write)
    monkeypatch.setattr(server, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(server, "_iri", lambda *a, **k: "agent-run/AR-1")
    monkeypatch.setattr(server, "_agent_node_id",
                        lambda: "https://graph.example/actor/AG-new")
    monkeypatch.setattr(graph, "_run_person_id", lambda: person)
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: person)
    monkeypatch.setattr(telemetry, "_pane_key", lambda: "surface-1")
    monkeypatch.setattr(telemetry, "_pane_agent_file", lambda: None)
    monkeypatch.setattr(telemetry, "_pane_scope_file", lambda: None)
    return reads, writes


def _record_bindings(monkeypatch, calls, *, run_previous=None):
    import neptune_memory.agent_runs as agent_runs
    import neptune_memory.attribution as telemetry

    monkeypatch.setattr(agent_runs, "start_agent_run",
                        lambda **kw: calls.append(("start", kw))
                        or {"id": kw["run_id"], "previous_id": run_previous})
    monkeypatch.setattr(agent_runs, "close_agent_run",
                        lambda **kw: calls.append(("close", kw)) or True)
    monkeypatch.setattr(telemetry, "set_pane_agent",
                        lambda iri, name="": calls.append(("agent", (iri, name)))
                        or "/tmp/agent")
    monkeypatch.setattr(telemetry, "set_pane_scope",
                        lambda scope_id: calls.append(("scope", scope_id)) or "/tmp/scope")
    monkeypatch.setattr(telemetry, "set_pane_model",
                        lambda model: calls.append(("model", model)) or "/tmp/model")


def test_agent_assume_starts_run_before_writing_sticky_binding(monkeypatch):
    import neptune_memory.server as server

    _assume_env(monkeypatch)
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("writer-agent", scope="S-deadbeef",
                                           model="model-x"))

    assert result["agent_run_id"] == "agent-run/AR-1"
    # agent_run_id is the field; agent_run_id is its pre-rename alias.
    assert result["agent_run_id"] == result["agent_run_id"]
    assert result["agent_id"] == "https://graph.example/actor/AG-1"
    assert result["name"] == "writer-agent"
    assert result["minted"] is False
    assert result["scope_id"] == "scope/S-deadbeef"
    assert result["scope_name"] == "Development"
    assert result["stuck"] is True
    assert "deprecated" not in result
    # Run first, then agent, then scope, then model.
    assert [call[0] for call in calls] == ["start", "agent", "scope", "model"]
    start = calls[0][1]
    assert start["scope_id"] == "scope/S-deadbeef"
    assert start["harness"] == "kiro-cli"
    assert start["model"] == "model-x"
    # Persona is the agent, by node, never the scope name ("Development").
    assert start["agent"] == "writer-agent"
    assert start["agent_iri"] == "https://graph.example/actor/AG-1"
    assert start["person_id"] == "https://graph.example/actor/P-1"
    assert "scope_name" not in start
    assert calls[1][1] == ("https://graph.example/actor/AG-1", "writer-agent")


def test_agent_assume_closes_run_when_a_binding_fails(monkeypatch):
    import neptune_memory.server as server
    import neptune_memory.attribution as telemetry

    _assume_env(monkeypatch)
    calls = []
    _record_bindings(monkeypatch, calls)
    monkeypatch.setattr(telemetry, "set_pane_scope",
                        lambda scope_id: calls.append(("scope", scope_id)) or None)
    monkeypatch.setattr(telemetry, "clear_pane_agent",
                        lambda: calls.append(("clear_agent", None)) or True)

    result = json.loads(server.AgentAssume("writer-agent", scope="S-deadbeef"))

    assert "error" in result
    assert [call[0] for call in calls] == ["start", "agent", "scope", "close",
                                           "clear_agent"]


def test_agent_assume_without_any_scope_binds_agent_but_starts_no_run(monkeypatch):
    import neptune_memory.server as server
    import neptune_memory.attribution as telemetry

    _assume_env(monkeypatch)
    monkeypatch.setattr(telemetry, "current_scope", lambda: None)
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("writer-agent"))

    assert [call[0] for call in calls] == ["agent"]
    assert result["stuck"] is True
    assert result["agent_run_id"] is None
    assert "starts when a scope is bound" in result["note"]


def test_agent_assume_keeps_the_pane_scope_when_none_is_given(monkeypatch):
    import neptune_memory.server as server
    import neptune_memory.attribution as telemetry

    _assume_env(monkeypatch)
    monkeypatch.setattr(telemetry, "current_scope", lambda: "scope/S-deadbeef")
    calls = []
    _record_bindings(monkeypatch, calls, run_previous="agent-run/AR-0")

    result = json.loads(server.AgentAssume("writer-agent"))

    # A successor run opens on the kept scope; the scope file is not rewritten.
    assert [call[0] for call in calls] == ["start", "agent"]
    assert calls[0][1]["scope_id"] == "https://graph.example/scope/S-deadbeef"
    assert result["previous_agent_run_id"] == "agent-run/AR-0"
    assert result["previous_agent_run_id"] == "agent-run/AR-0"
    assert result["scope_id"] == "https://graph.example/scope/S-deadbeef"


def test_agent_assume_by_id_requires_an_existing_software_agent(monkeypatch):
    import neptune_memory.server as server

    reads, writes = _assume_env(monkeypatch, agent_rows=[])
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("AG-0badf00d", scope="S-deadbeef"))

    assert result["error"] == "agent not found"
    assert calls == [] and writes == []
    agent_reads = [(c, p) for c, p in reads if "SoftwareAgent" in c]
    assert agent_reads and agent_reads[0][1]["aid"].endswith("/actor/AG-0badf00d")


def test_agent_assume_by_id_binds_that_node(monkeypatch):
    import neptune_memory.server as server

    _assume_env(monkeypatch, agent_rows=[
        {"id": "https://graph.example/actor/AG-0badf00d", "name": "doc-writer"}])
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume(
        "https://graph.example/actor/AG-0badf00d", scope="S-deadbeef"))

    assert result["agent_id"] == "https://graph.example/actor/AG-0badf00d"
    assert result["name"] == "doc-writer"
    assert calls[0][1]["agent"] == "doc-writer"
    assert calls[0][1]["agent_iri"] == "https://graph.example/actor/AG-0badf00d"


def test_agent_assume_name_resolves_only_among_the_persons_sessions(monkeypatch):
    import neptune_memory.server as server

    reads, _ = _assume_env(monkeypatch)
    calls = []
    _record_bindings(monkeypatch, calls)

    json.loads(server.AgentAssume("Writer-Agent", scope="S-deadbeef"))

    agent_reads = [(c, p) for c, p in reads if "SoftwareAgent" in c]
    cypher, params = agent_reads[0]
    assert "Session" in cypher and "wasAttributedTo" in cypher
    assert params["person"] == "https://graph.example/actor/P-1"
    assert params["name"] == "Writer-Agent"
    assert "toLower" in cypher


def test_agent_assume_ambiguous_name_returns_candidates(monkeypatch):
    import neptune_memory.server as server

    _, writes = _assume_env(monkeypatch, agent_rows=[
        {"id": "https://graph.example/actor/AG-1", "name": "doc-writer"},
        {"id": "https://graph.example/actor/AG-2", "name": "Doc-Writer"},
        {"id": "https://graph.example/actor/AG-2", "name": "Doc-Writer"},
    ])
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("doc-writer", scope="S-deadbeef"))

    assert result["error"] == "ambiguous agent name"
    # De-duplicated by id.
    assert [c["id"] for c in result["candidates"]] == [
        "https://graph.example/actor/AG-1", "https://graph.example/actor/AG-2"]
    assert calls == [] and writes == []


def test_agent_assume_mints_an_agent_when_no_name_matches(monkeypatch):
    import neptune_memory.graph as graph
    import neptune_memory.server as server

    _, writes = _assume_env(monkeypatch, agent_rows=[])
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("doc-writer", scope="S-deadbeef"))

    assert result["minted"] is True
    assert result["agent_id"] == "https://graph.example/actor/AG-new"
    creates = [(c, p) for c, p in writes if c.startswith("CREATE")]
    assert len(creates) == 1
    cypher, params = creates[0]
    assert graph.PROV_SOFTWARE_AGENT in cypher
    assert params["name"] == "doc-writer"
    # No delegation edge: the per-run wasAssociatedWith carries the person.
    assert not [c for c, _ in writes if "actedOnBehalfOf" in c]
    assert calls[0][1]["agent_iri"] == "https://graph.example/actor/AG-new"
    assert calls[0][1]["person_id"] == "https://graph.example/actor/P-1"


def test_agent_assume_own_agent_name_reuses_the_process_agent_node(monkeypatch):
    import neptune_memory.server as server

    _, writes = _assume_env(monkeypatch, agent_rows=[])
    monkeypatch.setattr(server, "_ensure_agent_node",
                        lambda: "https://graph.example/actor/AG-own")
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("writer-agent", scope="S-deadbeef"))

    assert result["minted"] is False
    assert result["agent_id"] == "https://graph.example/actor/AG-own"
    assert not [c for c, _ in writes if c.startswith("CREATE")]


def test_agent_assume_name_without_a_person_is_an_error(monkeypatch):
    import neptune_memory.server as server

    _, writes = _assume_env(monkeypatch, person=None)
    calls = []
    _record_bindings(monkeypatch, calls)

    result = json.loads(server.AgentAssume("doc-writer", scope="S-deadbeef"))

    assert "no person identity" in result["error"]
    assert "AG-" in result["hint"]
    assert calls == [] and writes == []


def test_set_model_starts_successor_before_updating_sticky_model(monkeypatch):
    import neptune_memory.agent_runs as agent_runs
    import neptune_memory.server as server
    import neptune_memory.attribution as telemetry

    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-1")
    # Same latent dependency as the ScopeAssume test above: id resolution needs
    # an endpoint, previously supplied only by env leakage between tests.
    monkeypatch.setenv("NEPTUNE_GRAPH_ID", "test-graph")
    import neptune_memory.graph as graph
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.setattr(telemetry, "_pane_key", lambda: "surface-1")
    monkeypatch.setattr(telemetry, "current_scope", lambda: "scope/S-1")
    monkeypatch.setattr(server, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(server, "_iri", lambda *a, **k: "agent-run/AR-2")
    monkeypatch.setattr(server, "_query", lambda *a, **k: [])
    monkeypatch.setattr(server, "_query_read", lambda *a, **k: [])
    monkeypatch.setattr(server, "_query_write", lambda *a, **k: [])
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(telemetry, "_pane_agent_file", lambda: None)
    monkeypatch.delenv("NEPTUNE_MEMORY_PERSONA", raising=False)
    monkeypatch.delenv("NEPTUNE_MEMORY_AGENT_IRI", raising=False)
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "writer-agent")

    calls = []
    monkeypatch.setattr(agent_runs, "start_agent_run",
                        lambda **kw: calls.append(("start", kw)) or {"id": kw["run_id"], "previous_id": "agent-run/AR-1"})
    monkeypatch.setattr(telemetry, "set_pane_model",
                        lambda model: calls.append(("model", model)) or "/tmp/model")

    result = json.loads(server.SetModel("model-y"))

    assert result["agent_run_id"] == "agent-run/AR-2"
    assert result["agent_run_id"] == "agent-run/AR-2"
    assert [call[0] for call in calls] == ["start", "model"]
    assert calls[0][1]["model"] == "model-y"
    assert calls[0][1]["agent"] == "writer-agent"
    assert calls[0][1]["person_id"] is None


def _release_env(monkeypatch, calls):
    import neptune_memory.agent_runs as agent_runs
    import neptune_memory.attribution as telemetry

    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-1")
    monkeypatch.setenv("NEPTUNE_GRAPH_ID", "test-graph")
    import neptune_memory.graph as graph
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.setattr(telemetry, "_pane_key", lambda: "surface-1")
    monkeypatch.setattr(agent_runs, "close_agent_run",
                        lambda **kw: calls.append(("close", kw)) or True)
    monkeypatch.setattr(telemetry, "clear_pane_agent",
                        lambda: calls.append(("agent", None)) or True)
    monkeypatch.setattr(telemetry, "clear_pane_scope",
                        lambda: calls.append(("scope", None)) or True)


def test_agent_release_closes_run_before_clearing_bindings(monkeypatch):
    import neptune_memory.server as server

    calls = []
    _release_env(monkeypatch, calls)

    result = json.loads(server.AgentRelease())

    assert result["agent_run_closed"] is True
    assert result["released"] is True
    assert result["agent_cleared"] is True and result["scope_cleared"] is True
    assert "deprecated" not in result
    assert [call[0] for call in calls] == ["close", "agent", "scope"]


def test_next_interaction_links_to_active_agent_run(monkeypatch):
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    # Attribution is stubbed out the same way the agent node is: these tests are
    # about the AgentRun linkage and the query SEQUENCE, and a live person MERGE
    # would add two unrelated calls to every count assertion below.
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")
    monkeypatch.setattr(agent_runs, "active_run_id", lambda: "agent-run/AR-1")
    monkeypatch.setattr(graph, "_active_agent_run", lambda *a, **k: "agent-run/AR-1")
    calls = []
    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "interaction/int-1"}] if "RETURN n.id AS id" in cypher else []

    monkeypatch.setattr(graph, "_query", query)
    monkeypatch.setattr(graph, "_query_read", query)
    monkeypatch.setattr(graph, "_query_write", query)

    assert graph._next_interaction("test") == "interaction/int-1"

    assert len(calls) == 2
    interaction_query, params = calls[1]
    assert params["run"] == "agent-run/AR-1"
    assert "AgentRun" in interaction_query
    assert "endedAtTime" in interaction_query
    assert "isPartOf" in interaction_query


def test_no_login_means_no_person_edge_rather_than_an_unknown_person(monkeypatch):
    """A Person named "unknown" would MERGE every unattributed agent on every
    host onto ONE shared identity — a wrong edge that reads as a fact. An absent
    edge is recoverable; that is not."""
    import neptune_memory.graph as graph

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")
    monkeypatch.setattr(graph, "_active_agent_run", lambda *a, **k: "")
    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "interaction/int-1"}] if "RETURN n.id AS id" in cypher else []

    monkeypatch.setattr(graph, "_query", query)
    monkeypatch.setattr(graph, "_query_read", query)
    monkeypatch.setattr(graph, "_query_write", query)
    assert graph._next_interaction("test") == "interaction/int-1"
    assert not [c for c, _ in calls if "count(s) AS cnt" in c]


def test_ensure_agent_node_writes_no_delegation_edge(monkeypatch):
    """The agent node is graph-wide (one per name), so an agent -> person
    actedOnBehalfOf edge would fan out to every human who runs that agent. The
    delegation record is per run (wasAssociatedWith -> person) instead."""
    import neptune_memory.graph as graph

    monkeypatch.setattr(graph, "_agent_node_id_cached", None)
    monkeypatch.setattr(graph, "_agent_node_id", lambda: "actor/AG-1")
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "writer-agent")
    person_lookups = []
    monkeypatch.setattr(graph, "_ensure_person_node",
                        lambda: person_lookups.append(1) or "actor/P-1")
    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "actor/AG-1"}]

    monkeypatch.setattr(graph, "_query", query)
    monkeypatch.setattr(graph, "_query_read", query)
    monkeypatch.setattr(graph, "_query_write", query)

    assert graph._ensure_agent_node() == "actor/AG-1"
    assert len(calls) == 1
    assert graph.PROV_SOFTWARE_AGENT in calls[0][0]
    assert not [c for c, _ in calls
                if graph.PROV_ACTED_ON_BEHALF in c or "actedOnBehalfOf" in c]
    assert not person_lookups, "no person lookup feeds a delegation write"


def test_episode_local_record_captures_active_agent_run(monkeypatch):
    import neptune_memory.agent_runs as agent_runs
    import neptune_memory.server as server

    monkeypatch.setenv("NEPTUNE_MEMORY_EPISODE_STORAGE", "local")
    monkeypatch.setenv("NEPTUNE_GRAPH_ID", "test-graph")
    import neptune_memory.graph as graph
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.setattr(agent_runs, "active_run_id", lambda: "agent-run/AR-1")
    monkeypatch.setattr(server, "_episode_id", lambda: "episode/E-1")
    monkeypatch.setattr(server, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(server, "_redact_secrets", lambda text: (text, []))
    monkeypatch.setattr(server, "daemon_index", lambda doc: None)
    captured = []
    monkeypatch.setattr(server, "episode_write", lambda doc: captured.append(doc))

    result = json.loads(server.EpisodeCreate("human", "agent", scope_id="scope/S-1"))

    assert result["agent_run_id"] == "agent-run/AR-1"
    assert captured[0]["memory:agent_run_id"] == "agent-run/AR-1"


def test_agent_run_schema_and_jsonld_context_are_synchronized():
    from neptune_memory import graph
    from neptune_memory.ia_schema import EDGE_SCHEMA, allowed_properties
    from neptune_memory.vocab import (
        MEMORY_CONTEXT_FINGERPRINT,
        MEMORY_AGENT_RUN,
        MEMORY_SURFACE_FINGERPRINT,
        PROV_ENDED_AT_TIME,
        PROV_STARTED_AT_TIME,
        PROV_USED,
        PROV_WAS_ASSOCIATED_WITH,
        PROV_WAS_INFORMED_BY,
    )

    props = allowed_properties(MEMORY_AGENT_RUN)
    assert MEMORY_SURFACE_FINGERPRINT in props
    assert PROV_STARTED_AT_TIME in props
    assert PROV_ENDED_AT_TIME in props
    assert PROV_USED in EDGE_SCHEMA
    assert PROV_WAS_ASSOCIATED_WITH in EDGE_SCHEMA
    assert PROV_WAS_INFORMED_BY in EDGE_SCHEMA
    assert graph._JSONLD_CONTEXT["startedAt"]["@id"] == PROV_STARTED_AT_TIME
    assert graph._JSONLD_CONTEXT["endedAt"]["@id"] == PROV_ENDED_AT_TIME
    assert graph._JSONLD_CONTEXT["context_fingerprint"] == MEMORY_CONTEXT_FINGERPRINT
    # A run is associated with the agent (either node shape) and the person.
    from neptune_memory.vocab import MEMORY_PERSONA, PROV_PERSON, PROV_SOFTWARE_AGENT
    domain, range_ = EDGE_SCHEMA[PROV_WAS_ASSOCIATED_WITH]
    assert domain == frozenset({MEMORY_AGENT_RUN})
    assert range_ == frozenset({MEMORY_PERSONA, PROV_SOFTWARE_AGENT, PROV_PERSON})
    assert allowed_properties(MEMORY_AGENT_RUN) == props


def test_resolve_context_fingerprint_uses_effective_versions_and_constraints():
    from neptune_memory.agent_runs import context_fingerprint, resolve_context_fingerprint

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{
            "procedure_versions": ["procedure/PR-2/v/1", "procedure/PR-1/v/3"],
            "manifest_versions": ["resource/R-1/v/2"],
            "constraint_ids": ["constraint/CN-b", "constraint/CN-a"],
        }]

    actual = resolve_context_fingerprint("scope/S-1", query=query)
    expected = context_fingerprint(
        procedure_versions=["procedure/PR-2/v/1", "procedure/PR-1/v/3"],
        manifest_versions=["resource/R-1/v/2"],
        constraint_ids=["constraint/CN-b", "constraint/CN-a"],
        evaluation_taxonomy="quality-cost-speed/v1",
    )

    assert actual == expected
    assert calls[0][1] == {"scope": "scope/S-1"}
    assert "latest-version" in calls[0][0]
    assert "capability-manifest" in calls[0][0]
    assert "Constraint" in calls[0][0]


def test_start_agent_run_uses_injected_factory_for_full_reference_iris(run_dir):
    from neptune_memory.agent_runs import start_agent_run

    captured = {}

    def query(cypher, params=None, **_kw):
        captured.update(params or {})
        return [{"id": "https://graph.example/agent-run/AR-1", "previous_id": None}]

    start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        agent="Developer",
        harness="kiro-cli",
        harness_version="1.2.3",
        model="model-x",
        context_snapshot="ctx-123",
        query=query,
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        run_id="https://graph.example/agent-run/AR-1",
        now="2026-08-08T15:00:00+00:00",
        surface_key=b"test-key",
    )

    assert captured["persona_id"].startswith("https://graph.example/persona/")
    assert captured["harness_id"].startswith("https://graph.example/harness-version/")
    assert captured["model_id"].startswith("https://graph.example/model-version/")
    assert captured["context_id"].startswith("https://graph.example/scope-context/")


def test_next_interaction_rejects_stale_active_agent_run(monkeypatch):
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    # Attribution is stubbed out the same way the agent node is: these tests are
    # about the AgentRun linkage and the query SEQUENCE, and a live person MERGE
    # would add two unrelated calls to every count assertion below.
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")
    monkeypatch.setattr(agent_runs, "active_run_id", lambda: "agent-run/AR-stale")
    monkeypatch.setattr(graph, "_active_agent_run", lambda *a, **k: "agent-run/AR-stale")
    responses = [[{"id": "session/s-1"}], []]
    monkeypatch.setattr(graph, "_query", lambda *a, **k: responses.pop(0))
    monkeypatch.setattr(graph, "_query_read", lambda *a, **k: responses.pop(0))
    monkeypatch.setattr(graph, "_query_write", lambda *a, **k: responses.pop(0))

    with pytest.raises(graph.GraphError, match="active AgentRun"):
        graph._next_interaction("test")


def test_deferred_interaction_batch_rejects_unconfirmed_creation(monkeypatch):
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    # Attribution is stubbed out the same way the agent node is: these tests are
    # about the AgentRun linkage and the query SEQUENCE, and a live person MERGE
    # would add two unrelated calls to every count assertion below.
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")
    monkeypatch.setattr(agent_runs, "active_run_id", lambda: "agent-run/AR-stale")
    monkeypatch.setattr(graph, "_active_agent_run", lambda *a, **k: "agent-run/AR-stale")
    monkeypatch.setattr(graph, "_query", lambda *a, **k: [])
    monkeypatch.setattr(graph, "_query_read", lambda *a, **k: [])
    monkeypatch.setattr(graph, "_query_write", lambda *a, **k: [])

    batch = graph.CypherBatch()
    graph._create_interaction_deferred(batch, "test", seq=1)

    with pytest.raises(graph.GraphError, match="expected graph nodes"):
        batch.execute()


def test_episode_graph_link_verifies_active_agent_run(monkeypatch):
    import neptune_memory.server as server

    monkeypatch.setenv("NEPTUNE_MEMORY_EPISODE_STORAGE", "graph")
    monkeypatch.setenv("NEPTUNE_GRAPH_ID", "test-graph")
    import neptune_memory.graph as graph
    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.setattr(server, "_active_agent_run", lambda: "agent-run/AR-1")
    monkeypatch.setattr(server, "_episode_id", lambda: "episode/E-1")
    monkeypatch.setattr(server, "_get_session_id", lambda: "session/s-1")
    monkeypatch.setattr(server, "_redact_secrets", lambda text: (text, []))
    monkeypatch.setattr(server, "_tier_to_s3", lambda text, *a: (text, None))
    monkeypatch.setattr(server, "_generate_abstract", lambda text: "summary")
    stored = []
    monkeypatch.setattr(
        server,
        "_store_jsonld",
        lambda doc, **kwargs: stored.append(doc) or {"id": "episode/E-1"},
    )

    # Mainline links the session with its own edge write after the Episode.
    edges = []
    monkeypatch.setattr(server, "_store_edge",
                        lambda src, pred, dst, **kw: edges.append((src, pred, dst)))

    result = json.loads(server.EpisodeCreate("human", "agent"))

    assert result["agent_run_id"] == "agent-run/AR-1"
    assert stored[0]["dcterms:isPartOf"] == "agent-run/AR-1"
    assert ("episode/E-1", server.DCTERMS_IS_PART_OF, "session/s-1") in edges


def test_clear_pane_scope_also_clears_model(tmp_path, monkeypatch):
    import neptune_memory.attribution as telemetry

    scope_file = tmp_path / "scope"
    model_file = tmp_path / "model"
    for path in (scope_file, model_file):
        path.write_text("value")
    monkeypatch.setattr(telemetry, "_pane_scope_file", lambda: str(scope_file))
    monkeypatch.setattr(telemetry, "_pane_model_file", lambda: str(model_file))

    agent_file = tmp_path / "agent"
    agent_file.write_text('{"iri": "https://graph.example/actor/AG-1", "name": "a"}')
    monkeypatch.setattr(telemetry, "_pane_agent_file", lambda: str(agent_file))

    assert telemetry.clear_pane_scope() is True
    assert not scope_file.exists()
    assert not model_file.exists()
    # The agent is WHO works, independent of the scope: only AgentRelease
    # (clear_pane_agent) removes it.
    assert agent_file.exists()
    assert telemetry.clear_pane_agent() is True
    assert not agent_file.exists()


def test_stop_hook_source_captures_agent_run_for_local_and_graph_episodes():
    source = (Path(__file__).parents[1] / "hooks" / "stop").read_text()

    assert 'if agent_run_id: local_doc["memory:agent_run_id"] = agent_run_id' in source
    assert "memberships = [value for value in (scope_id, agent_run_id) if value]" in source
    assert "session_id=sid, agent_run_id=agent_run_id or \"\"" in source


def _lazy_run_env(monkeypatch, graph, agent_runs, telemetry, *, scope_label):
    """Shared setup for the lazy run-creation path with no active run."""
    for var in ("NEPTUNE_MEMORY_PERSONA", "NEPTUNE_MEMORY_AGENT_NAME",
                "NEPTUNE_MEMORY_AGENT_IRI", "NEPTUNE_MEMORY_HARNESS",
                "NEPTUNE_MEMORY_HARNESS_VERSION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "_pane_agent_file", lambda: None)
    monkeypatch.setattr(telemetry, "current_scope", lambda: "scope/S-1")
    monkeypatch.setattr(telemetry, "current_model", lambda: "m1")
    monkeypatch.setattr(graph, "_resolve_id", lambda v: f"https://graph.example/{v}")
    monkeypatch.setattr(graph, "_get_session_id", lambda: "https://graph.example/session/s1")
    monkeypatch.setattr(graph, "_iri", lambda kind, local: f"https://graph.example/{kind}/{local}")
    monkeypatch.setattr(graph, "_query", lambda *a, **k: [{"name": scope_label}])
    monkeypatch.setattr(graph, "_query_read", lambda *a, **k: [{"name": scope_label}])
    monkeypatch.setattr(graph, "_query_write", lambda *a, **k: [{"name": scope_label}])
    monkeypatch.setattr(agent_runs, "effective_context_fingerprint", lambda *a, **k: "ctx")
    monkeypatch.setattr(agent_runs, "active_run_dimensions", lambda **k: {})
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    calls = []
    monkeypatch.setattr(agent_runs, "start_agent_run",
                        lambda **kw: calls.append(kw) or {"id": kw["run_id"]})
    return calls


def test_first_agent_run_uses_supported_clauses_without_predecessor(run_dir):
    from neptune_memory.agent_runs import start_agent_run

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        if "RETURN open.id AS id" in cypher:
            return []
        return [{"id": "https://graph.example/agent-run/AR-first", "previous_id": None}]

    result = start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        query=query,
        run_id="https://graph.example/agent-run/AR-first",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        surface_key=b"test-key",
    )

    assert result["previous_id"] is None
    mutation = calls[1][0]
    assert "FOREACH" not in mutation
    # No predecessor edge is CREATED. wasInformedBy still appears in the filter
    # that excludes child runs from lazy closure, so assert on the CREATE only.
    assert "CREATE (run)-[:`http://www.w3.org/ns/prov#wasInformedBy`]" \
        not in mutation
    assert "SET old." not in mutation, "nothing to replace, nothing closed"


def test_active_pointer_does_not_follow_symlink(run_dir):
    from neptune_memory.agent_runs import _active_file, active_run_id, set_active_run_id

    target = run_dir.parent / "target"
    target.write_text("do-not-overwrite")
    path = _active_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)

    assert active_run_id() is None
    set_active_run_id("https://graph.example/agent-run/AR-safe")

    assert target.read_text() == "do-not-overwrite"
    assert active_run_id() == "https://graph.example/agent-run/AR-safe"


def test_closed_world_migration_validator_accepts_agent_run_vocabulary():
    import runpy
    from neptune_memory.vocab import (
        MEMORY_CONTEXT_FINGERPRINT,
        MEMORY_HARNESS_VERSION,
        MEMORY_MODEL_VERSION,
        MEMORY_PERSONA,
        MEMORY_SCOPE_CONTEXT_SNAPSHOT,
        MEMORY_AGENT_RUN,
        MEMORY_SURFACE_FINGERPRINT,
        PROV_ACTIVITY,
        PROV_PERSON,
        PROV_SOFTWARE_AGENT,
        PROV_USED,
        PROV_WAS_ASSOCIATED_WITH,
        PROV_WAS_INFORMED_BY,
    )

    module = runpy.run_path(
        str(Path(__file__).parents[1] / "bin" / "migrations" / "001_v1_to_v2_validate.py")
    )
    assert {
        MEMORY_AGENT_RUN, MEMORY_PERSONA, MEMORY_HARNESS_VERSION,
        MEMORY_MODEL_VERSION, MEMORY_SCOPE_CONTEXT_SNAPSHOT,
        PROV_ACTIVITY,
        # The widened wasAssociatedWith range: bound agent and person.
        PROV_SOFTWARE_AGENT, PROV_PERSON,
    } <= module["KNOWN_LABELS"]
    assert {PROV_USED, PROV_WAS_ASSOCIATED_WITH, PROV_WAS_INFORMED_BY} <= module["KNOWN_EDGES"]
    assert {
        MEMORY_SURFACE_FINGERPRINT,
        MEMORY_CONTEXT_FINGERPRINT,
    } <= module["KNOWN_PROPERTIES"]


def _capture_start(run_dir, **kwargs):
    """Run start_agent_run on the first-run branch, returning (mutation, params)."""
    from neptune_memory.agent_runs import start_agent_run

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        if "RETURN open.id AS id" in cypher:
            return []
        return [{"id": "https://graph.example/agent-run/AR-a", "previous_id": None}]

    start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        query=query,
        run_id="https://graph.example/agent-run/AR-a",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        surface_key=b"test-key",
        **kwargs,
    )
    return calls[-1]


def test_start_agent_run_accepts_deprecated_persona_alias(run_dir):
    _, params = _capture_start(run_dir, persona="legacy-caller")
    assert params["agent"] == "legacy-caller"
    _, params = _capture_start(run_dir, agent="new", persona="old")
    assert params["agent"] == "new"


def test_name_only_agent_merges_a_persona_node(run_dir):
    from neptune_memory.vocab import MEMORY_PERSONA, PROV_SOFTWARE_AGENT

    mutation, params = _capture_start(run_dir, agent="doc-writer")
    assert f"MERGE (persona:`{MEMORY_PERSONA}`" in mutation
    assert PROV_SOFTWARE_AGENT not in mutation
    assert params["agent"] == "doc-writer"
    assert "agent_iri" not in params


def test_bound_agent_is_matched_not_merged(run_dir):
    """A bound agent points the run at the real prov:SoftwareAgent node."""
    from neptune_memory.vocab import MEMORY_PERSONA, PROV_SOFTWARE_AGENT

    iri = "https://graph.example/actor/AG-1"
    mutation, params = _capture_start(run_dir, agent="doc-writer", agent_iri=iri)
    assert params["agent_iri"] == iri
    assert f"MATCH (persona:`{PROV_SOFTWARE_AGENT}` {{id: $agent_iri}})" in mutation
    assert f"MERGE (persona:`{MEMORY_PERSONA}`" not in mutation
    assert "wasAssociatedWith`]->(persona)" in mutation


def test_bound_agent_is_matched_before_a_predecessor_is_closed(run_dir):
    """A missing agent must abort BEFORE the predecessor's endedAtTime is SET."""
    from neptune_memory.agent_runs import start_agent_run

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append(cypher)
        if "RETURN open.id AS id" in cypher:
            return [_same_pane_row("https://graph.example/agent-run/AR-old")]
        return [{"id": "https://graph.example/agent-run/AR-a",
                 "previous_id": "https://graph.example/agent-run/AR-old"}]

    start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        agent_iri="https://graph.example/actor/AG-1",
        person_id="https://graph.example/actor/P-1",
        query=query,
        run_id="https://graph.example/agent-run/AR-a",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        surface_key=b"test-key",
    )
    mutation = calls[-1]
    set_at = mutation.index("SET old.")
    assert mutation.index("{id: $agent_iri}") < set_at
    assert mutation.index("{id: $person}") < set_at
    assert "WITH DISTINCT scope, session, persona, person " in mutation


def test_child_run_carries_bound_agent_and_person(run_dir):
    _, params = _capture_start(run_dir, agent_iri="https://graph.example/actor/AG-1",
                               person_id="https://graph.example/actor/P-1",
                               parent_run_id="https://graph.example/agent-run/AR-p")
    from neptune_memory.agent_runs import start_agent_run  # noqa: F401
    assert params["parent_run"] == "https://graph.example/agent-run/AR-p"
    assert params["agent_iri"] == "https://graph.example/actor/AG-1"
    assert params["person"] == "https://graph.example/actor/P-1"


def test_run_is_associated_with_the_person_when_one_is_supplied(run_dir):
    from neptune_memory.vocab import PROV_PERSON, PROV_WAS_ASSOCIATED_WITH

    person = "https://graph.example/actor/P-1"
    mutation, params = _capture_start(run_dir, agent="doc-writer", person_id=person)
    assert params["person"] == person
    assert f"MATCH (person:`{PROV_PERSON}` {{id: $person}})" in mutation
    assert f"CREATE (run)-[:`{PROV_WAS_ASSOCIATED_WITH}`]->(person)" in mutation

    mutation, params = _capture_start(run_dir, agent="doc-writer", person_id=None)
    assert "person" not in params
    assert "(person)" not in mutation
    assert PROV_PERSON not in mutation


def test_association_ids_must_be_absolute_iris(run_dir):
    with pytest.raises(ValueError, match="absolute IRIs"):
        _capture_start(run_dir, agent_iri="actor/AG-1")
    with pytest.raises(ValueError, match="absolute IRIs"):
        _capture_start(run_dir, person_id="actor/P-1")


def test_active_run_dimensions_reads_persona_from_both_node_shapes(run_dir):
    """Reconciliation compares this readout: missing either shape churns runs.

    A run bound to a prov:SoftwareAgent and a legacy run on a memory:Persona
    must both report their persona, and the prov:Person leg never may.
    """
    from neptune_memory.agent_runs import active_run_dimensions, set_active_run_id
    from neptune_memory.vocab import MEMORY_PERSONA, PROV_PERSON, PROV_SOFTWARE_AGENT

    set_active_run_id("https://graph.example/agent-run/AR-1")
    nodes = {
        "bound": ({PROV_SOFTWARE_AGENT}, "doc-writer", "https://graph.example/actor/AG-1"),
        "named": ({MEMORY_PERSONA}, "doc-writer", "https://graph.example/persona/x"),
    }
    person = ({PROV_PERSON}, "alice", "https://graph.example/actor/P-1")
    for shape, agent_node in nodes.items():
        seen = {}

        def query(cypher, params=None, **_kw):
            seen["cypher"] = cypher
            # Evaluate the persona predicate against the run's two associated
            # nodes, the way the graph would.
            allowed = {MEMORY_PERSONA, PROV_SOFTWARE_AGENT} \
                if (f"persona:`{MEMORY_PERSONA}`" in cypher
                    and f"persona:`{PROV_SOFTWARE_AGENT}`" in cypher) else set()
            match = [n for n in (agent_node, person) if n[0] & allowed]
            name, nid = (match[0][1], match[0][2]) if match else (None, None)
            return [{"id": params["run"], "persona": name, "persona_id": nid}]

        dims = active_run_dimensions(query=query)
        assert dims["persona"] == "doc-writer", shape
        assert dims["persona_id"] == agent_node[2], shape
        assert "persona.id AS persona_id" in seen["cypher"]


def _bound_reconcile_env(monkeypatch, *, current):
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs
    import neptune_memory.attribution as telemetry

    for var in ("NEPTUNE_MEMORY_PERSONA", "NEPTUNE_MEMORY_AGENT_NAME",
                "NEPTUNE_MEMORY_HARNESS", "NEPTUNE_MEMORY_HARNESS_VERSION"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(telemetry, "_pane_agent_file", lambda: None)
    # Launcher-pinned IRI with NO display name: the case a name compare churns.
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_IRI", "https://graph.example/actor/AG-1")
    monkeypatch.setattr(telemetry, "current_scope", lambda: "scope/S-1")
    monkeypatch.setattr(telemetry, "current_model", lambda: "m1")
    monkeypatch.setattr(telemetry, "current_harness", lambda: "kiro-cli")
    monkeypatch.setattr(telemetry, "current_harness_version", lambda: "1.0")
    monkeypatch.setattr(graph, "_resolve_id",
                        lambda v: v if v.startswith("https://") else f"https://graph.example/{v}")
    monkeypatch.setattr(graph, "_get_session_id", lambda: "https://graph.example/session/s-1")
    monkeypatch.setattr(graph, "_iri", lambda kind, local: f"https://graph.example/{kind}/{local}")
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: "https://graph.example/actor/P-1")
    monkeypatch.setattr(agent_runs, "effective_context_fingerprint", lambda *a, **k: "ctx-a")
    graph.invalidate_context_fingerprint_cache()
    base = {"id": "https://graph.example/agent-run/AR-old",
            "scope": "https://graph.example/scope/S-1",
            "session": "https://graph.example/session/s-1",
            "harness": "kiro-cli", "harness_version": "1.0", "model": "m1",
            "context": "ctx-a"}
    monkeypatch.setattr(agent_runs, "active_run_dimensions",
                        lambda **k: {**base, **current})
    calls = []
    monkeypatch.setattr(agent_runs, "start_agent_run",
                        lambda **kw: calls.append(kw) or {"id": kw["run_id"]})
    return graph, calls


def _start(query, **kw):
    from neptune_memory.agent_runs import start_agent_run
    return start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-1",
        query=query, run_id="https://graph.example/agent-run/AR-new",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-12-05T17:00:00+00:00", surface_key=b"test-key", **kw)


def _closing(rows):
    """A fake graph returning `rows` as the open candidates; records closures."""
    seen = {"close_ids": None}

    def query(cypher, params=None, **_kw):
        if "RETURN open.id AS id" in cypher:
            return rows
        if "SET old." in cypher:
            seen["close_ids"] = params["close_ids"]
            return [{"id": params["run"], "previous_id": params["previous"]}]
        return [{"id": params["run"], "previous_id": None}]
    return query, seen


def test_another_active_pane_keeps_its_run(run_dir):
    """Two panes on one scope: assuming in one never closes the other's live run."""
    from neptune_memory.agent_runs import surface_fingerprint
    query, seen = _closing([{"id": "https://graph.example/agent-run/AR-other",
                             "surface": surface_fingerprint("other-pane", key=b"test-key"),
                             "last_at": "2026-12-05T16:30:00.000Z",
                             "started": "2026-12-05T09:00:00.000Z", "same_session": False}])
    result = _start(query)
    assert seen["close_ids"] is None
    assert result["previous_id"] is None


def test_this_panes_previous_run_is_replaced(run_dir):
    query, seen = _closing([_same_pane_row("https://graph.example/agent-run/AR-mine",
                                           last_at="2026-12-05T16:59:00.000Z")])
    result = _start(query)
    assert seen["close_ids"] == ["https://graph.example/agent-run/AR-mine"]
    assert result["previous_id"] == "https://graph.example/agent-run/AR-mine"


def test_a_stale_run_of_another_pane_is_closed_and_this_panes_is_the_predecessor(run_dir):
    from neptune_memory.agent_runs import surface_fingerprint
    stale = {"id": "https://graph.example/agent-run/AR-stale",
             "surface": surface_fingerprint("gone-pane", key=b"test-key"),
             "last_at": "2026-12-04T01:00:00.000Z", "started": "2026-12-04T00:00:00.000Z",
             "same_session": False}
    mine = _same_pane_row("https://graph.example/agent-run/AR-mine",
                          last_at="2026-12-05T16:00:00.000Z")
    query, seen = _closing([stale, mine])
    result = _start(query)
    assert set(seen["close_ids"]) == {stale["id"], mine["id"]}
    assert result["previous_id"] == mine["id"]


def test_the_stale_window_is_configurable(run_dir, monkeypatch):
    from neptune_memory.agent_runs import surface_fingerprint
    monkeypatch.setenv("NEPTUNE_MEMORY_RUN_STALE_HOURS", "1")
    query, seen = _closing([{"id": "https://graph.example/agent-run/AR-idle",
                             "surface": surface_fingerprint("idle-pane", key=b"test-key"),
                             "last_at": "2026-12-05T15:00:00.000Z",
                             "started": "2026-12-05T09:00:00.000Z", "same_session": False}])
    _start(query)
    assert seen["close_ids"] == ["https://graph.example/agent-run/AR-idle"]


def test_a_plain_terminal_replaces_its_own_session_run(tmp_path, monkeypatch):
    """No surface at all: the same session's surface-less run is this terminal's."""
    for var in ("NEPTUNE_MEMORY_SURFACE_ID", "CMUX_SURFACE_ID", "TMUX_PANE", "WEZTERM_PANE",
                "ZELLIJ_PANE_ID", "KITTY_WINDOW_ID", "ITERM_SESSION_ID", "WT_SESSION",
                "TERM_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_RUN_DIR", str(tmp_path / "runs"))
    monkeypatch.setattr("neptune_memory.session_identity.pinned_session_id",
                        lambda *a, **k: "session/s-1")
    query, seen = _closing([
        {"id": "https://graph.example/agent-run/AR-term", "surface": "(unknown)",
         "last_at": "2026-12-05T16:59:00.000Z", "started": "2026-12-05T16:00:00.000Z",
         "same_session": True},
        {"id": "https://graph.example/agent-run/AR-elsewhere", "surface": "(unknown)",
         "last_at": "2026-12-05T16:59:00.000Z", "started": "2026-12-05T16:00:00.000Z",
         "same_session": False}])
    _start(query)
    assert seen["close_ids"] == ["https://graph.example/agent-run/AR-term"]


def test_a_run_closed_meanwhile_falls_back_to_a_plain_create(run_dir):
    calls = []

    def query(cypher, params=None, **_kw):
        calls.append(cypher)
        if "RETURN open.id AS id" in cypher:
            return [_same_pane_row("https://graph.example/agent-run/AR-mine")]
        if "SET old." in cypher:
            return []                     # someone else closed it first
        return [{"id": params["run"], "previous_id": None}]
    result = _start(query)
    assert result["id"] == "https://graph.example/agent-run/AR-new"
    assert len(calls) == 3


def test_two_panes_in_one_folder_session_keep_separate_pointers(tmp_path, monkeypatch):
    """A session belongs to a folder, so panes started there share it; each
    pane still has its own active-run pointer."""
    from neptune_memory import agent_runs
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_RUN_DIR", str(tmp_path / "runs"))
    monkeypatch.setattr("neptune_memory.session_identity.pinned_session_id",
                        lambda *a, **k: "session/s-folder")
    monkeypatch.setenv("CMUX_SURFACE_ID", "pane-one")
    agent_runs.set_active_run_id("https://graph.example/agent-run/AR-one")
    monkeypatch.setenv("CMUX_SURFACE_ID", "pane-two")
    assert agent_runs.active_run_id() is None
    agent_runs.set_active_run_id("https://graph.example/agent-run/AR-two")
    monkeypatch.setenv("CMUX_SURFACE_ID", "pane-one")
    assert agent_runs.active_run_id() == "https://graph.example/agent-run/AR-one"


def test_agent_assume_says_how_to_get_a_session_when_there_is_none(run_dir, monkeypatch):
    """A run is part of a Session: with none, AgentAssume names the fix instead
    of failing inside start_agent_run."""
    import pytest
    import neptune_memory.server as server
    monkeypatch.setattr(server, "_get_session_id", lambda: None)
    with pytest.raises(server.GraphError, match="session-id"):
        server._assume_pane({"id": "https://graph.example/actor/AG-1", "name": "a",
                             "minted": False},
                            {"id": "https://graph.example/scope/S-1", "name": "S",
                             "note": None}, "")
