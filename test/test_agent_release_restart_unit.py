# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""AgentRelease closes the pane's run even after a harness restart.

The active-run pointer is keyed on the session; a restarted harness has a new
session, so the pointer no longer names the run it left open. Release must still
close that run (found by the pane's fingerprint) and must never close another
pane's run or a subagent's.
"""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("NEPTUNE_GRAPH_ID", "local")

from neptune_memory import agent_runs  # noqa: E402


class FakeGraph:
    def __init__(self, runs):
        self.runs = runs            # id -> {"fp", "ended", "child"}
        self.queries = []

    def __call__(self, q, params=None):
        p = params or {}
        self.queries.append(q)
        if "RETURN run.id AS id" in q and "$fp" in q:
            return [{"id": i} for i, r in self.runs.items()
                    if r["fp"] == p["fp"] and not r["ended"] and not r["child"]]
        if "SET run." in q:
            r = self.runs.get(p["id"])
            if r is None or r["ended"]:
                return []
            r["ended"] = True
            return [{"id": p["id"]}]
        raise AssertionError(q)


@pytest.fixture
def pane(monkeypatch, tmp_path):
    monkeypatch.setenv("NEPTUNE_MEMORY_SURFACE_ID", "pane-A")
    monkeypatch.setattr(agent_runs, "surface_fingerprint", lambda s=None, **k: f"fp-{s or 'x'}")
    return "fp-pane-A"


def test_closes_this_panes_open_run_without_a_pointer(pane):
    g = FakeGraph({"run/AR-1": {"fp": pane, "ended": False, "child": False}})
    assert agent_runs.close_surface_runs(query=g) == 1
    assert g.runs["run/AR-1"]["ended"]


def test_leaves_other_panes_and_subagent_runs_alone(pane):
    g = FakeGraph({
        "run/AR-1": {"fp": pane, "ended": False, "child": False},
        "run/AR-2": {"fp": "fp-pane-B", "ended": False, "child": False},
        "run/AR-3": {"fp": pane, "ended": False, "child": True},
    })
    assert agent_runs.close_surface_runs(query=g) == 1
    assert g.runs["run/AR-2"]["ended"] is False and g.runs["run/AR-3"]["ended"] is False


def test_no_surface_closes_nothing(monkeypatch):
    for v in agent_runs._SURFACE_ENV_VARS:
        monkeypatch.delenv(v, raising=False)
    g = FakeGraph({"run/AR-1": {"fp": "x", "ended": False, "child": False}})
    assert agent_runs.close_surface_runs(query=g) == 0 and g.queries == []


def test_unconfirmed_closure_raises_so_bindings_are_kept(pane):
    class Lossy(FakeGraph):
        def __call__(self, q, params=None):
            return [] if "SET run." in q else super().__call__(q, params)
    g = Lossy({"run/AR-1": {"fp": pane, "ended": False, "child": False}})
    with pytest.raises(RuntimeError):
        agent_runs.close_surface_runs(query=g)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
