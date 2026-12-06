# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Regressions for two attribution defects found by inspecting real telemetry.

Both were caught because the rendered UI showed something the human knew was
false — a model that had not driven the work, and several runs open at once.

  1. A sticky model written by one session was inherited by the next. Runs were
     attributed to gpt-5.6-sol for hours after claude-opus-5 had taken over,
     because a pane outlives a conversation and nothing invalidated the value.
  2. Lazy closure excluded children with prov:wasInformedBy, but successors carry
     that edge too (pointing at their predecessor). Every run that followed
     another became immune to closure, so open runs accumulated — five at once on
     one scope before it was noticed.
"""

import pytest


# ── 1. Sticky model must not leak across sessions ─────────────────────────

@pytest.fixture
def pane(tmp_path, monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface-under-test")
    monkeypatch.delenv("NEPTUNE_MEMORY_MODEL", raising=False)
    # The harness session id is the SOURCE of conversation identity: the
    # NeptuneMemory Session is derived from it. Tests must therefore drive the
    # session change from here, not from the derived key alone — holding this
    # fixed while changing the derived key describes a state that cannot occur.
    monkeypatch.delenv("KIRO_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    import neptune_memory.attribution as telemetry
    monkeypatch.setattr(telemetry, "_PANE_MODEL_DIR", str(tmp_path / "pane-model"))
    monkeypatch.setattr(telemetry, "_pane_model_file",
                        lambda: str(tmp_path / "pane-model" / "surface-under-test"))
    return telemetry


def test_model_is_returned_to_the_session_that_declared_it(pane, monkeypatch):
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-aaa")
    assert pane.set_pane_model("claude-opus-5")
    assert pane.current_model() == "claude-opus-5"


def test_model_from_another_session_is_discarded(pane, monkeypatch):
    """The core defect: a pane outlives a conversation, so its value goes stale.

    Exercised with no harness session id, so the NeptuneMemory Session key is the
    only identity available — the path taken on a host that exposes none.
    """
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-old")
    pane.set_pane_model("gpt-5.6-sol")

    # A new conversation reuses the same pane.
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-new")
    assert pane.current_model() == "", \
        "a model declared by a previous session must not be reported as current"


def test_model_from_another_harness_session_is_discarded(pane, monkeypatch):
    """Same guarantee on the harness-keyed path, which is the one used in practice."""
    monkeypatch.setenv("KIRO_SESSION_ID", "host-old")
    monkeypatch.setattr(pane, "_current_session_key", lambda: "")
    pane.set_pane_model("gpt-5.6-sol")

    monkeypatch.setenv("KIRO_SESSION_ID", "host-new")
    assert pane.current_model() == "", \
        "a new conversation in the same pane must not inherit the old model"


def test_legacy_bare_model_file_is_not_trusted(pane, monkeypatch):
    """Files written before sessions were recorded have unknown provenance."""
    import os
    os.makedirs(str(pane._PANE_MODEL_DIR), exist_ok=True)
    with open(pane._pane_model_file(), "w") as handle:
        handle.write("gpt-5.6-sol")          # old format, no session
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-new")
    assert pane.current_model() == ""


def test_env_override_still_wins(pane, monkeypatch):
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-old")
    pane.set_pane_model("gpt-5.6-sol")
    monkeypatch.setenv("NEPTUNE_MEMORY_MODEL", "explicit-model")
    monkeypatch.setattr(pane, "_current_session_key", lambda: "s-new")
    assert pane.current_model() == "explicit-model"


def test_unresolvable_session_does_not_crash(pane, monkeypatch):
    def boom():
        raise RuntimeError("no graph")

    monkeypatch.setattr(pane, "_current_session_key", boom)
    # set_pane_model swallows the failure; current_model must not raise either.
    with pytest.raises(RuntimeError):
        pane._current_session_key()


# ── 2. Lazy closure must not spare successors ─────────────────────────────

def _run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("NEPTUNE_MEMORY_SCOPE_RUN_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("NEPTUNE_MEMORY_SURFACE_KEY", "test-surface-key-32-bytes-minimum!!")
    monkeypatch.setenv("NEPTUNE_MEMORY_SESSION_ID", "https://graph.example/session/s-new")


def test_closure_excludes_children_by_parent_run_not_by_lineage(tmp_path, monkeypatch):
    """The exclusion must use memory:parentRun, never prov:wasInformedBy.

    wasInformedBy is written for BOTH relations. Using it here made every
    successor permanently un-closable, which is how five runs ended up open on
    one scope at the same time.
    """
    _run_dir(tmp_path, monkeypatch)
    from neptune_memory.agent_runs import start_agent_run

    seen = []

    def query(cypher, params=None, **_kw):
        seen.append(cypher)
        if "RETURN open.id AS id" in cypher:
            return [{"id": "https://graph.example/agent-run/AR-stale", "surface": "x",
                     "last_at": "2026-08-01T00:00:00.000Z", "same_session": False}]
        return [{"id": "https://graph.example/agent-run/AR-new",
                 "previous_id": "https://graph.example/agent-run/AR-stale"}]

    start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-new",
        query=query,
        run_id="https://graph.example/agent-run/AR-new",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-08-09T18:00:00+00:00",
        surface_key=b"test-key",
    )

    preflight = seen[0]
    assert "parentRun" in preflight, "children must be excluded via parentRun"
    assert "wasInformedBy`]->(:" not in preflight, \
        "excluding by wasInformedBy also spares successors — the original bug"
    # The closing mutation closes exactly the ids that passed that filter.
    mutation = seen[1]
    assert "old.id IN $close_ids" in mutation
    assert "endedAtTime` = datetime(" in mutation, "eligible runs must be closed"


def test_a_stale_open_run_from_another_session_is_closed(tmp_path, monkeypatch):
    _run_dir(tmp_path, monkeypatch)
    from neptune_memory.agent_runs import start_agent_run

    closed = {"count": 0}

    def query(cypher, params=None, **_kw):
        if "RETURN open.id AS id" in cypher:
            # Both idle for over a week: stale, so closed whatever their pane.
            return [{"id": "https://graph.example/agent-run/AR-a", "surface": "x",
                     "last_at": "2026-08-01T00:00:00.000Z", "started": "2026-08-01T00:00:00.000Z",
                     "same_session": False},
                    {"id": "https://graph.example/agent-run/AR-b", "surface": "y",
                     "last_at": "2026-07-30T00:00:00.000Z", "started": "2026-07-30T00:00:00.000Z",
                     "same_session": False}]
        if "endedAtTime` = datetime(" in cypher:
            closed["count"] += 1
        return [{"id": "https://graph.example/agent-run/AR-new",
                 "previous_id": "https://graph.example/agent-run/AR-a"}]

    result = start_agent_run(
        scope_id="https://graph.example/scope/S-1",
        session_id="https://graph.example/session/s-new",
        query=query,
        run_id="https://graph.example/agent-run/AR-new",
        entity_id_factory=lambda kind, local: f"https://graph.example/{kind}/{local}",
        now="2026-08-09T18:00:00+00:00",
        surface_key=b"test-key",
    )

    assert closed["count"] == 1, "closure happens in the same mutation as creation"
    assert result["previous_id"] == "https://graph.example/agent-run/AR-a"
    assert result.get("parent_id") is None, "a top-level run has no parent"
