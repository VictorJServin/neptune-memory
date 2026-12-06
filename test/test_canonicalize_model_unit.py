# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Regression: `neptune_memory.agent_runs.canonicalize_model` must map
every pane-declared or tailer-emitted model string to exactly one
canonical form per physical model.

The bug this test locks in: before the canonicalize function landed,
PerfRollup and ModelUsageObservation stored the same physical model
under different names (`gpt-5.6-sol` vs `openai.gpt-5.6-sol`,
`claude-opus-4-7[1m]` vs `claude-opus-4-7`), and /api/cost's per-model
split-row join failed silently. If a future refactor drops the
canonicalization boundary, the split-row cost cells will silently go
back to "—" for the affected models.

Uncommitted per the repo's testing convention; still enforced locally.
"""
from __future__ import annotations

import pytest


def test_openai_pane_names_get_prefixed():
    """OpenAI models declared bare by the pane get their `openai.` prefix.
    The pricing table keys on that prefixed form."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("gpt-5.6-sol")   == "openai.gpt-5.6-sol"
    assert canonicalize_model("gpt-5.6-terra") == "openai.gpt-5.6-terra"
    assert canonicalize_model("gpt-5.6-luna")  == "openai.gpt-5.6-luna"
    assert canonicalize_model("gpt-5.5")       == "openai.gpt-5.5"
    assert canonicalize_model("gpt-5.4")       == "openai.gpt-5.4"
    assert canonicalize_model("gpt-oss-120b")  == "openai.gpt-oss-120b"
    assert canonicalize_model("gpt-oss-20b")   == "openai.gpt-oss-20b"


def test_already_canonical_openai_names_pass_through():
    """A value already in canonical form is returned byte-identical."""
    from neptune_memory.agent_runs import canonicalize_model
    for m in ("openai.gpt-5.6-sol", "openai.gpt-5.4",
              "amazon.titan-embed-text-v2:0", "amazon.nova-micro-v1:0",
              "claude-opus-4-7", "claude-opus-5"):
        assert canonicalize_model(m) == m


def test_claude_bracket_suffix_stripped():
    """Claude Code hook occasionally emits `[1m]` context-window suffix;
    that's part of the invocation shape, not the model identity."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("claude-opus-4-7[1m]") == "claude-opus-4-7"
    assert canonicalize_model("claude-opus-5[1m]")   == "claude-opus-5"


def test_provider_prefix_stripped():
    """Full Bedrock ids strip the provider prefix; the pricing table
    keys claude models on the BARE name, so this is what makes the
    Claude Code tailer's writes join with the pane's declaration."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("global.anthropic.claude-opus-4-7") == "claude-opus-4-7"
    assert canonicalize_model("global.anthropic.claude-opus-4-7[1m]") == "claude-opus-4-7"
    assert canonicalize_model("anthropic.claude-opus-5") == "claude-opus-5"


def test_control_chars_stripped():
    """Dirty tab-suffixed model ids (the historical Q DEV CLI bug) get
    the tab removed BEFORE the alias / prefix rules run, so the alias
    map still applies to the clean tail."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("claude-opus-5\tca0168f3") == "claude-opus-5"
    assert canonicalize_model("gpt-5.6-sol\rextra") == "openai.gpt-5.6-sol"
    assert canonicalize_model("gpt-5.4\nnoise") == "openai.gpt-5.4"


def test_empty_returns_empty():
    """Empty in → empty out. The caller decides whether to substitute
    the _UNKNOWN sentinel."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("")   == ""
    assert canonicalize_model(None) == ""


def test_amazon_names_unchanged():
    """Amazon models are already keyed with the amazon. prefix in the
    pricing table; no alias needed. Test locks in that we don't
    accidentally alter them."""
    from neptune_memory.agent_runs import canonicalize_model
    assert canonicalize_model("amazon.titan-embed-text-v2:0") == "amazon.titan-embed-text-v2:0"
    assert canonicalize_model("amazon.nova-micro-v1:0") == "amazon.nova-micro-v1:0"


def test_idempotent():
    """canonicalize(canonicalize(x)) == canonicalize(x) for every input.
    This is what makes the migration script safe to re-run."""
    from neptune_memory.agent_runs import canonicalize_model
    for raw in ("gpt-5.6-sol", "openai.gpt-5.6-sol",
                "claude-opus-4-7[1m]", "global.anthropic.claude-opus-4-7",
                "claude-opus-5\tsession-uuid", "amazon.nova-micro-v1:0"):
        once = canonicalize_model(raw)
        twice = canonicalize_model(once)
        assert once == twice, f"not idempotent for {raw!r}: once={once!r} twice={twice!r}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
