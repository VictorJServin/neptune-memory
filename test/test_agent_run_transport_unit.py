# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Graph-independent regressions for AgentRun transport.

Each test here corresponds to a defect that actually shipped:

  * a stale project-local session-id outranked the live harness session, which
    rotated the AgentRun and closed the valid run;
  * the Episode's generating Interaction re-resolved live state, so one turn's
    provenance split across two runs;
  * the effective-context fingerprint was recomputed on every single write;
  * a declared parent was accepted without checking it was still open;
  * parent and predecessor were both prov:wasInformedBy, so no reader could tell
    a child from a successor.
"""

import pytest


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NEPTUNE_MEMORY_SCOPE_RUN_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NEPTUNE_MEMORY_SURFACE_KEY", "test-surface-key-32-bytes-minimum!!")
    monkeypatch.setenv("NEPTUNE_MEMORY_SESSION_ID", "https://graph.example/session/s-1")
    return tmp_path / "runs"


# ── Context fingerprint caching ───────────────────────────────────────────

def test_context_fingerprint_is_computed_once_per_scope_and_session(monkeypatch):
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs

    graph.invalidate_context_fingerprint_cache()
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")
    calls = []
    monkeypatch.setattr(agent_runs, "effective_context_fingerprint",
                        lambda scope_id, query: calls.append(scope_id) or "ctx-1")

    assert graph._effective_context_fingerprint_cached("scope/S-1") == "ctx-1"
    assert graph._effective_context_fingerprint_cached("scope/S-1") == "ctx-1"
    assert calls == ["scope/S-1"]

    graph.invalidate_context_fingerprint_cache()
    assert graph._effective_context_fingerprint_cached("scope/S-1") == "ctx-1"
    assert calls == ["scope/S-1", "scope/S-1"]


def test_context_cache_is_keyed_by_session(monkeypatch):
    """Two sessions on one scope must not share a fingerprint entry."""
    import neptune_memory.graph as graph
    import neptune_memory.agent_runs as agent_runs

    graph.invalidate_context_fingerprint_cache()
    sessions = iter(["session/s-1", "session/s-2"])
    monkeypatch.setattr(graph, "_get_session_id", lambda: next(sessions))
    calls = []
    monkeypatch.setattr(agent_runs, "effective_context_fingerprint",
                        lambda scope_id, query: calls.append(scope_id) or "ctx-1")

    graph._effective_context_fingerprint_cached("scope/S-1")
    graph._effective_context_fingerprint_cached("scope/S-1")
    assert len(calls) == 2


# ── Episode / Interaction observation context ─────────────────────────────

def test_interaction_for_context_uses_captured_session_and_run(monkeypatch):
    import neptune_memory.graph as graph

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    # Attribution is stubbed out the same way the agent node is: these tests are
    # about the AgentRun linkage and the query SEQUENCE, and a live person MERGE
    # would add two unrelated calls to every count assertion below.
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")

    def _boom(*a, **k):
        raise AssertionError("captured context must not be re-resolved")

    monkeypatch.setattr(graph, "_get_session_id", _boom)
    monkeypatch.setattr(graph, "_active_agent_run", _boom)

    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "interaction/int-1"}]

    monkeypatch.setattr(graph, "_query", query)

    iid = graph._interaction_for_context(
        "store:memory:Episode",
        session_id="session/s-captured", agent_run_id="agent-run/AR-captured")

    assert iid == "interaction/int-1"
    assert calls[1][1]["sid"] == "session/s-captured"
    assert calls[1][1]["run"] == "agent-run/AR-captured"


def test_interaction_for_context_accepts_no_open_run(monkeypatch):
    """A captured run that has since closed is recorded as no run, not a new one."""
    import neptune_memory.graph as graph

    monkeypatch.setattr(graph, "_ensure_agent_node", lambda: "actor/AG-1")
    # Attribution is stubbed out the same way the agent node is: these tests are
    # about the AgentRun linkage and the query SEQUENCE, and a live person MERGE
    # would add two unrelated calls to every count assertion below.
    monkeypatch.setattr(graph, "_ensure_person_node", lambda: None)
    monkeypatch.setattr(graph, "_iri", lambda *a, **k: "interaction/int-1")
    monkeypatch.setattr(graph, "_active_agent_run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("must not start a run")))
    calls = []

    def query(cypher, params=None, **_kw):
        calls.append((cypher, params or {}))
        return [{"id": "interaction/int-1"}]

    monkeypatch.setattr(graph, "_query", query)

    graph._interaction_for_context("store:memory:Episode",
                                   session_id="session/s-1", agent_run_id="")

    assert "run" not in calls[1][1]


def test_store_jsonld_reuses_a_supplied_interaction(monkeypatch):
    import neptune_memory.graph as graph

    monkeypatch.setattr(graph, "_graph_endpoint", lambda: "https://graph.example")
    monkeypatch.setattr(graph, "_next_interaction",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("must not create a second Interaction")))
    monkeypatch.setattr(graph, "_raw_query", lambda *a, **k: [])
    # Mainline's write path checks the graph's schema version first.
    monkeypatch.setattr(graph, "_check_graph_versions", lambda: None)

    class _Batch:
        def __init__(self):
            self.statements = []

        def add(self, cypher, params=None):
            self.statements.append((cypher, params or {}))
            return self

        def embed(self, *a, **k):
            return self

        def execute(self, retry_on_conflict=False, **_kw):
            # Mainline's guarded create reads back a 'won' row naming the node.
            return [{"won": "https://graph.example/episode/E-1"}]

    monkeypatch.setattr(graph, "CypherBatch", _Batch)

    result = graph._store_jsonld(
        {"@type": "memory:Episode", "@id": "episode/E-1", "description": "hello"},
        validate=False, embed=False, interaction_id="interaction/int-captured")

    assert result["interaction"] == "interaction/int-captured"


# ── Parent run validation and lineage separation ──────────────────────────

def test_child_run_requires_an_open_parent_and_records_a_parent_edge(run_dir):
    from neptune_memory.agent_runs import start_agent_run

    seen = {}

    def query(cypher, params=None, **_kw):
        seen["cypher"] = cypher
        return [{"id": "https://graph.example/agent-run/AR-child",
                 "parent_id": "https://graph.example/agent-run/AR-parent"}]

    result = start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-child",
        query=query,
        run_id="https://graph.example/agent-run/AR-child",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-08-09T12:00:00+00:00",
        surface_key=b"test-key",
        parent_run_id="https://graph.example/agent-run/AR-parent",
    )

    assert result["parent_id"] == "https://graph.example/agent-run/AR-parent"
    # A child has a parent, not a predecessor — conflating them is what made the
    # two relations unreadable.
    assert result["previous_id"] is None
    assert "endedAtTime` IS NULL" in seen["cypher"]
    assert "parentRun" in seen["cypher"]
    # A child must never run the lazy-closure preflight.
    assert "RETURN open.id AS id" not in seen["cypher"]


def test_child_run_fails_closed_when_parent_is_closed(run_dir):
    from neptune_memory.agent_runs import active_run_id, start_agent_run

    with pytest.raises(RuntimeError, match="still be open"):
        start_agent_run(
            scope_id="https://graph.example/scope/S-1",
            session_id="https://graph.example/session/s-child",
            query=lambda cypher, params=None: [],
            run_id="https://graph.example/agent-run/AR-child",
            entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
            now="2026-08-09T12:00:00+00:00",
            surface_key=b"test-key",
            parent_run_id="https://graph.example/agent-run/AR-closed",
        )
    # Falling back to top-level would let the child close its own parent.
    assert active_run_id() is None


# ── Dispatcher-side parent discovery ──────────────────────────────────────

def test_discover_parent_run_returns_a_confirmed_open_run(run_dir):
    from neptune_memory.agent_runs import discover_parent_run, set_active_run_id

    set_active_run_id("agent-run/AR-parent")

    def query(cypher, params=None, **_kw):
        assert params == {"run": "agent-run/AR-parent"}
        assert "endedAtTime` IS NULL" in cypher
        return [{"id": "agent-run/AR-parent", "scope": "scope/S-1",
                 "session": "session/s-1"}]

    assert discover_parent_run(query=query, expected_scope="scope/S-1",
                               expected_session="session/s-1") == "agent-run/AR-parent"


def test_discover_parent_run_refuses_without_a_pointer(run_dir):
    from neptune_memory.agent_runs import ParentRunUnavailable, discover_parent_run

    with pytest.raises(ParentRunUnavailable, match="no active parent"):
        discover_parent_run(query=lambda *a, **k: [])


def test_discover_parent_run_refuses_a_closed_run(run_dir):
    from neptune_memory.agent_runs import (
        ParentRunUnavailable, discover_parent_run, set_active_run_id)

    set_active_run_id("agent-run/AR-closed")

    with pytest.raises(ParentRunUnavailable, match="missing or already closed"):
        discover_parent_run(query=lambda *a, **k: [])


def test_discover_parent_run_refuses_a_foreign_scope(run_dir):
    from neptune_memory.agent_runs import (
        ParentRunUnavailable, discover_parent_run, set_active_run_id)

    set_active_run_id("agent-run/AR-parent")

    def query(cypher, params=None, **_kw):
        return [{"id": "agent-run/AR-parent", "scope": "scope/S-other",
                 "session": "session/s-1"}]

    with pytest.raises(ParentRunUnavailable, match="does not belong to"):
        discover_parent_run(query=query, expected_scope="scope/S-1")


# ── Ordinary writes never start, rotate or close a run ────────────────────

def _lookup_env(monkeypatch, *, pointer, rows):
    import neptune_memory.graph as graph
    calls = []
    monkeypatch.setattr(graph, "_local_active_run_id", lambda: pointer)
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")

    def read(cypher, params=None, **_kw):
        calls.append((cypher, params))
        return rows
    monkeypatch.setattr(graph, "_query_read", read)

    def never(*a, **k):
        raise AssertionError("an ordinary write must not start or close a run")
    import neptune_memory.agent_runs as agent_runs
    monkeypatch.setattr(agent_runs, "start_agent_run", never)
    monkeypatch.setattr(agent_runs, "close_agent_run", never)
    return graph, calls


def test_a_write_with_no_active_run_links_to_none(monkeypatch):
    graph, calls = _lookup_env(monkeypatch, pointer=None, rows=[])
    assert graph._active_agent_run() is None
    assert calls == [], "no pointer, no graph read"


def test_a_write_links_to_the_panes_open_run_in_its_session(monkeypatch):
    graph, calls = _lookup_env(monkeypatch, pointer="agent-run/AR-1",
                               rows=[{"id": "agent-run/AR-1"}])
    assert graph._active_agent_run() == "agent-run/AR-1"
    cypher, params = calls[0]
    assert "IS NULL" in cypher and params == {"run": "agent-run/AR-1", "sid": "session/s-1"}
    assert "SET" not in cypher and "CREATE" not in cypher and "MERGE" not in cypher


def test_a_write_with_a_closed_or_foreign_run_links_to_none(monkeypatch):
    graph, _ = _lookup_env(monkeypatch, pointer="agent-run/AR-closed", rows=[])
    assert graph._active_agent_run() is None


def test_a_failed_lookup_writes_without_a_run(monkeypatch):
    import neptune_memory.graph as graph
    monkeypatch.setattr(graph, "_local_active_run_id", lambda: "agent-run/AR-1")
    monkeypatch.setattr(graph, "_get_session_id", lambda: "session/s-1")

    def boom(*a, **k):
        raise RuntimeError("graph unavailable")
    monkeypatch.setattr(graph, "_query_read", boom)
    assert graph._active_agent_run() is None


def test_an_interaction_without_a_run_is_written_as_on_mainline(monkeypatch):
    """No run: the Interaction statement has no run MATCH or edge at all."""
    import neptune_memory.graph as graph
    cypher, params = graph._interaction_create_stmt(
        {"sid": "session/s-1", "aid": "actor/AG-1", "iid": "interaction/i-1",
         "seq": 1, "summary": "x", "ts": "2026-12-05T00:00:00Z", "run": None})
    assert "run" not in params
    assert "AgentRun" not in cypher and "(run" not in cypher
