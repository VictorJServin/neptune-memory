# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""RoomPost and the room feed speak as the agent the pane assumed.

AgentAssume binds a pane to an agent; rooms must use that identity, not only the
launcher's agent-iri file, or an assumed agent would post as someone else.
"""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("NEPTUNE_GRAPH_ID", "local")

from neptune_memory import attribution, rooms  # noqa: E402

BOUND = "actor/AG-aaaaaaaa"
LAUNCHED = "actor/AG-bbbbbbbb"


@pytest.fixture
def pane(tmp_path, monkeypatch):
    for v in ("NEPTUNE_MEMORY_SURFACE_ID", "CMUX_SURFACE_ID", "TMUX_PANE", "WEZTERM_PANE",
              "ZELLIJ_PANE_ID", "KITTY_WINDOW_ID", "ITERM_SESSION_ID", "WT_SESSION", "TERM_SESSION_ID"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("NEPTUNE_MEMORY_SURFACE_ID", "pane-A")
    d = tmp_path / "pane-agent"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(attribution, "_PANE_AGENT_DIR", str(d))
    monkeypatch.setattr(rooms, "_agent_iri_from_file", lambda cwd: LAUNCHED)
    return d


def _bind(d, iri, mode=0o600):
    f = d / "pane-A"
    f.write_text(json.dumps({"iri": iri, "name": "builder"}))
    f.chmod(mode)


def test_bound_pane_wins_over_the_launcher_file(pane):
    _bind(pane, BOUND)
    assert rooms.current_agent_iri("/x") == BOUND


def test_full_url_binding_is_reduced_to_the_short_form(pane):
    _bind(pane, "https://g.example.com/" + BOUND)
    assert rooms.current_agent_iri("/x") == BOUND


def test_no_binding_falls_back_to_the_launcher_file(pane):
    assert rooms.current_agent_iri("/x") == LAUNCHED


def test_malformed_or_foreign_binding_falls_back(pane):
    _bind(pane, "not-an-agent")
    assert rooms.current_agent_iri("/x") == LAUNCHED


def test_group_writable_binding_is_not_trusted(pane):
    _bind(pane, BOUND, mode=0o660)
    assert rooms.current_agent_iri("/x") == LAUNCHED


def test_no_pane_uses_the_launcher_file(pane, monkeypatch):
    monkeypatch.delenv("NEPTUNE_MEMORY_SURFACE_ID")
    assert rooms.current_agent_iri("/x") == LAUNCHED
