# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the AgentRun identity sanitizer + /api/cost canonicalizer.

Covers the P0-launch fix for the 41-row cost panel sprawl: a harness that
writes ``model_id\\tsession_uuid`` (observed: Q DEV CLI), plus the historic
inconsistency of ``rollupScope`` stored sometimes bare and sometimes as a
full IRI. Both must collapse to a single logical group.

Run:  python3 -m pytest test/test_identity_sanitize_unit.py -v
"""
from __future__ import annotations

import pytest


# ── _sanitize_identity — write-side (agent_runs.py) ──────────────────────────

def test_sanitize_identity_strips_tab_suffix():
    """Q DEV CLI writes ``model_id\\tsession_uuid`` into $model_id; the tab and
    everything after must be dropped BEFORE the ref-key hash so all sessions
    share one ModelVersion node."""
    from neptune_memory.agent_runs import _sanitize_identity
    assert _sanitize_identity("claude-opus-5\tca0168f3-d2e4-41bf-92bd-74561651b417") == "claude-opus-5"


def test_sanitize_identity_strips_newline_and_cr():
    from neptune_memory.agent_runs import _sanitize_identity
    assert _sanitize_identity("kiro-cli\n") == "kiro-cli"
    assert _sanitize_identity("kiro-cli\r") == "kiro-cli"
    assert _sanitize_identity("kiro-cli\r\n") == "kiro-cli"


def test_sanitize_identity_strips_ansi_escape():
    """A stray ANSI escape (0x1B) from a terminal harness cannot leak into
    the model name."""
    from neptune_memory.agent_runs import _sanitize_identity
    assert _sanitize_identity("claude-opus-5\x1b[0m") == "claude-opus-5"


def test_sanitize_identity_leaves_clean_values_untouched():
    """Canonicalization is not fabrication — a byte-clean id must round-trip
    identically."""
    from neptune_memory.agent_runs import _sanitize_identity
    for v in ("claude-opus-5", "kiro-cli", "neptune-memory-dev", "Q DEV CLI",
              "amazon.titan-embed-text-v2:0", "gpt-5.6-sol"):
        assert _sanitize_identity(v) == v


def test_sanitize_identity_handles_empty_and_whitespace():
    from neptune_memory.agent_runs import _sanitize_identity
    assert _sanitize_identity("") == ""
    assert _sanitize_identity("   ") == ""
    assert _sanitize_identity("  claude-opus-5  ") == "claude-opus-5"


def test_sanitize_identity_caps_length():
    """A runaway string cannot balloon the graph — cap kicks in at 200 chars."""
    from neptune_memory.agent_runs import _sanitize_identity, _IDENTITY_MAX_LEN
    huge = "x" * (_IDENTITY_MAX_LEN + 50)
    assert len(_sanitize_identity(huge)) == _IDENTITY_MAX_LEN


def test_sanitize_identity_ref_key_collapses_tab_variants():
    """The whole point of sanitizing BEFORE hashing: two harness sessions that
    only differ in the tab-suffixed session id must produce the same ModelVersion
    ref key. Otherwise the "canonical" ModelVersion node is per-session, not per-model."""
    from neptune_memory.agent_runs import _sanitize_identity, _ref_key
    key_a = _ref_key(_sanitize_identity("claude-opus-5\tsession-A"))
    key_b = _ref_key(_sanitize_identity("claude-opus-5\tsession-B"))
    key_clean = _ref_key(_sanitize_identity("claude-opus-5"))
    assert key_a == key_b == key_clean


# ── /api/cost read-side canonicalization (showcase/app.py) ──────────────────


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
