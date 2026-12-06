# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Graph-independent tests for harness/persona attribution detection.

Every AgentRun was previously attributed to a single "(unknown)" HarnessVersion
because the only source was NEPTUNE_MEMORY_HARNESS, which most hosts never set.
Detection now falls back to markers the hosts themselves export. An unrecognized
host must still yield "" so the run records an explicit unknown rather than a
fabricated one.
"""

import json

import pytest


@pytest.fixture(autouse=True)
def clean_identity_env(monkeypatch):
    """Start every test from a host with no identity markers at all."""
    for var in ("NEPTUNE_MEMORY_HARNESS", "NEPTUNE_MEMORY_HARNESS_VERSION",
                "NEPTUNE_MEMORY_PERSONA", "NEPTUNE_MEMORY_AGENT_NAME",
                "NEPTUNE_MEMORY_AGENT_IRI",
                "CLAUDE_CODE_ENTRYPOINT", "CLAUDECODE", "CLAUDE_CODE_VERSION",
                # The real kiro-cli markers. Only KIRO_AGENT / KIRO_CLI_VERSION
                # were cleared before, and neither is ever set by kiro — so these
                # tests passed on a kiro host only because detection was looking
                # for the wrong variables. Clearing the real ones keeps the
                # "no markers" premise true wherever the suite runs.
                "KIRO_VERSION", "KIRO_SESSION_ID", "KIRO_CHAT_CLI_BIN",
                "KIRO_CLI_ACP_CLIENT_NAME",
                "KIRO_AGENT", "KIRO_CLI_VERSION", "CODEX_SANDBOX",
                "CODEX_HOME", "CODEX_VERSION"):
        monkeypatch.delenv(var, raising=False)
    # A real pane-agent binding on the host running the suite must not leak in.
    import neptune_memory.attribution as attribution
    monkeypatch.setattr(attribution, "_pane_agent_file", lambda: None)


def test_unknown_host_stays_empty():
    """No marker means no attribution — never a guess."""
    from neptune_memory.attribution import (current_agent, current_agent_binding,
                                            current_harness, current_harness_version)

    assert current_harness() == ""
    assert current_harness_version() == ""
    # No binding and no identity env: an explicit unknown, never "kiro-cli".
    assert current_agent() == ""
    assert current_agent_binding() == {}


def test_explicit_env_is_authoritative(monkeypatch):
    from neptune_memory.attribution import current_harness

    monkeypatch.setenv("NEPTUNE_MEMORY_HARNESS", "my-harness")
    monkeypatch.setenv("CLAUDECODE", "1")  # loses to the explicit value
    assert current_harness() == "my-harness"


@pytest.mark.parametrize("marker,expected", [
    ("CLAUDE_CODE_ENTRYPOINT", "claude-code"),
    ("CLAUDECODE", "claude-code"),
    # The markers kiro-cli really exports into the MCP server process.
    ("KIRO_VERSION", "kiro-cli"),
    ("KIRO_SESSION_ID", "kiro-cli"),
    ("KIRO_CHAT_CLI_BIN", "kiro-cli"),
    ("KIRO_CLI_ACP_CLIENT_NAME", "kiro-cli"),
    ("KIRO_AGENT", "kiro-cli"),
    ("KIRO_CLI_VERSION", "kiro-cli"),
    ("CODEX_SANDBOX", "codex"),
    ("CODEX_HOME", "codex"),
])
def test_host_markers_identify_the_harness(monkeypatch, marker, expected):
    from neptune_memory.attribution import current_harness

    monkeypatch.setenv(marker, "1")
    assert current_harness() == expected


def test_kiro_version_is_read_from_the_variable_kiro_sets(monkeypatch):
    """KIRO_CLI_VERSION does not exist; KIRO_VERSION is what kiro exports."""
    from neptune_memory.attribution import current_harness_version

    monkeypatch.setenv("KIRO_VERSION", "2.16.2")
    assert current_harness_version() == "2.16.2"


def test_two_harness_families_read_unknown(monkeypatch):
    """Markers are inherited by children, so conflicting evidence is unusable.

    A harness launched from another harness's pane can carry both families.
    Choosing between them would fabricate attribution, so the honest answer is
    "" — recorded as an explicit unknown.
    """
    from neptune_memory.attribution import current_harness

    monkeypatch.setenv("KIRO_VERSION", "2.16.2")
    monkeypatch.setenv("CODEX_HOME", "/tmp/codex")
    assert current_harness() == ""


def test_blank_env_does_not_count_as_set(monkeypatch):
    """An exported-but-empty override must not mask real detection."""
    from neptune_memory.attribution import current_harness

    monkeypatch.setenv("NEPTUNE_MEMORY_HARNESS", "   ")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert current_harness() == "claude-code"


def test_harness_version_prefers_explicit_then_host(monkeypatch):
    from neptune_memory.attribution import current_harness_version

    monkeypatch.setenv("CLAUDE_CODE_VERSION", "1.2.3")
    assert current_harness_version() == "1.2.3"
    monkeypatch.setenv("NEPTUNE_MEMORY_HARNESS_VERSION", "9.9.9")
    assert current_harness_version() == "9.9.9"


def test_persona_is_the_agent_never_the_scope(monkeypatch):
    """Persona is WHO acts (the agent); the scope is WHAT is worked on.

    Recording the scope name as the persona put the work in the slot meant for
    the worker. current_agent() takes no scope at
    all, so a scope name has no way in.
    """
    import inspect
    from neptune_memory.attribution import current_agent

    assert list(inspect.signature(current_agent).parameters) == []
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "claude-code")
    assert current_agent() == "claude-code"


def test_persona_env_override_beats_agent_env(monkeypatch):
    """NEPTUNE_MEMORY_PERSONA is an explicit agent-identity override.

    It wins over every environment source of the agent name, including a
    launcher-pinned NEPTUNE_MEMORY_AGENT_IRI.
    """
    from neptune_memory.attribution import current_agent

    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "claude-code")
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_IRI", "https://graph.example/actor/AG-1")
    monkeypatch.setenv("NEPTUNE_MEMORY_PERSONA", "explicit-agent")
    assert current_agent() == "explicit-agent"


def test_pane_agent_binding_round_trips(monkeypatch, tmp_path):
    import neptune_memory.attribution as attribution

    path = tmp_path / "pane-agent" / "surface-1"
    monkeypatch.setattr(attribution, "_PANE_AGENT_DIR", str(path.parent))
    monkeypatch.setattr(attribution, "_pane_agent_file", lambda: str(path))

    assert attribution.current_agent_binding() == {}
    written = attribution.set_pane_agent("https://graph.example/actor/AG-1", "doc-writer")
    assert written == str(path)
    assert json.loads(path.read_text()) == {
        "iri": "https://graph.example/actor/AG-1", "name": "doc-writer"}
    assert attribution.current_agent_binding() == {
        "iri": "https://graph.example/actor/AG-1", "name": "doc-writer"}
    assert attribution.current_agent() == "doc-writer"

    assert attribution.clear_pane_agent() is True
    assert not path.exists()
    assert attribution.current_agent_binding() == {}
    assert attribution.current_agent() == ""
    assert attribution.clear_pane_agent() is False


def test_set_pane_agent_refuses_without_a_pane_or_an_iri(monkeypatch, tmp_path):
    import neptune_memory.attribution as attribution

    assert attribution.set_pane_agent("https://graph.example/actor/AG-1", "x") is None
    monkeypatch.setattr(attribution, "_pane_agent_file",
                        lambda: str(tmp_path / "surface-1"))
    assert attribution.set_pane_agent("  ", "x") is None
    assert not (tmp_path / "surface-1").exists()


def test_corrupt_pane_agent_file_reads_as_unbound(monkeypatch, tmp_path):
    import neptune_memory.attribution as attribution

    path = tmp_path / "surface-1"
    path.write_text("not json")
    monkeypatch.setattr(attribution, "_pane_agent_file", lambda: str(path))
    assert attribution.current_agent_binding() == {}
    path.write_text(json.dumps({"name": "no-iri"}))
    assert attribution.current_agent_binding() == {}


def test_agent_resolution_order(monkeypatch, tmp_path):
    """pane binding > NEPTUNE_MEMORY_PERSONA > AGENT_IRI (+ AGENT_NAME) > AGENT_NAME."""
    import neptune_memory.attribution as attribution

    path = tmp_path / "surface-1"
    monkeypatch.setattr(attribution, "_PANE_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(attribution, "_pane_agent_file", lambda: str(path))

    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "env-name")
    assert attribution.current_agent() == "env-name"
    assert attribution.current_agent_binding() == {}

    # A launcher-pinned IRI points the run at a node; the name stays the env name.
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_IRI", "https://graph.example/actor/AG-env")
    assert attribution.current_agent() == "env-name"
    assert attribution.current_agent_binding() == {
        "iri": "https://graph.example/actor/AG-env", "name": "env-name"}

    monkeypatch.setenv("NEPTUNE_MEMORY_PERSONA", "override")
    assert attribution.current_agent() == "override"

    # The pane binding (AgentAssume) is the most specific source of all.
    attribution.set_pane_agent("https://graph.example/actor/AG-pane", "pane-agent")
    assert attribution.current_agent() == "pane-agent"
    assert attribution.current_agent_binding() == {
        "iri": "https://graph.example/actor/AG-pane", "name": "pane-agent"}


def test_server_identity_helper_never_raises(monkeypatch):
    """A detection failure must degrade to unknown, not break ScopeAssume."""
    from neptune_memory import server
    from neptune_memory import attribution as telemetry

    def boom():
        raise RuntimeError("host probe failed")

    monkeypatch.setattr(telemetry, "current_harness", boom)
    assert server._telemetry_identity("harness") == ""


def test_client_info_is_the_primary_harness_signal(monkeypatch):
    """Initialize clientInfo wins over host env markers.

    clientInfo is harness-agnostic — every MCP host sends it — so the server
    never needs a hardcoded list of which hosts exist.
    """
    from neptune_memory import server

    monkeypatch.setenv("CLAUDECODE", "1")  # would otherwise say claude-code
    monkeypatch.setattr(server, "_mcp_client_info", lambda: ("kiro", "0.9.1"))
    assert server._telemetry_identity("harness") == "kiro"
    assert server._telemetry_identity("harness_version") == "0.9.1"


def test_env_marker_used_when_client_info_absent(monkeypatch):
    from neptune_memory import server

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(server, "_mcp_client_info", lambda: ("", ""))
    assert server._telemetry_identity("harness") == "claude-code"


def test_client_info_outside_a_request_is_empty_not_an_error():
    """No live MCP request in a unit test — must degrade, never raise."""
    from neptune_memory import server

    assert server._mcp_client_info() == ("", "")


def test_persona_dimension_is_the_agent(monkeypatch):
    """The persona dimension takes no scope: it is resolved by current_agent()."""
    import inspect
    from neptune_memory import server
    import neptune_memory.attribution as attribution

    assert list(inspect.signature(server._telemetry_identity).parameters) == ["dimension"]
    assert server._telemetry_identity("persona") == ""
    monkeypatch.setenv("NEPTUNE_MEMORY_AGENT_NAME", "doc-writer")
    assert server._telemetry_identity("persona") == "doc-writer"
    monkeypatch.setattr(attribution, "current_agent", lambda: "patched-agent")
    assert server._telemetry_identity("persona") == "patched-agent"


def test_kiro_client_alias_collapses_to_one_harness(monkeypatch):
    """kiro-cli declares itself "Q DEV CLI 1.0.0" at MCP initialize.

    Left alone, the same harness lands in telemetry under two identities and
    every by-harness aggregate is split between them. The alias is renamed and
    the placeholder client version is replaced by the version the host reports.
    """
    from neptune_memory.server import _normalise_client_identity

    monkeypatch.setenv("KIRO_VERSION", "2.16.2")
    assert _normalise_client_identity("Q DEV CLI", "1.0.0") == ("kiro-cli", "2.16.2")
    assert _normalise_client_identity("kiro-tui", "") == ("kiro-cli", "2.16.2")
    # A real version declared by the client is kept as declared.
    assert _normalise_client_identity("Q DEV CLI", "3.1.4") == ("kiro-cli", "3.1.4")
    # An unknown client is passed through untouched — never renamed to a guess.
    assert _normalise_client_identity("some-host", "9.9") == ("some-host", "9.9")


def test_alias_without_host_version_keeps_the_declared_one(monkeypatch):
    from neptune_memory.server import _normalise_client_identity

    monkeypatch.delenv("KIRO_VERSION", raising=False)
    assert _normalise_client_identity("Q DEV CLI", "1.0.0") == ("kiro-cli", "1.0.0")


def test_sticky_model_is_readable_after_write(monkeypatch, tmp_path):
    """SetModel must not report success while writing an unusable value.

    set_pane_model keyed the sticky file on the NeptuneMemory Session, which
    needs a graph round-trip. When that failed inside the MCP server the write
    degraded to the session-less legacy form, and current_model() — correctly
    distrusting a value of unknown provenance — returned "". The tool answered
    set:true and every run stayed attributed to the stale model. The key is now
    the harness session id, which every process reads straight from the env.
    """
    import neptune_memory.attribution as telemetry

    monkeypatch.setattr(telemetry, "_PANE_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(telemetry, "_pane_model_file", lambda: str(tmp_path / "pane"))
    monkeypatch.delenv("NEPTUNE_MEMORY_MODEL", raising=False)
    # The graph-derived key is unavailable, exactly as it was in the server.
    monkeypatch.setattr(telemetry, "_current_session_key", lambda: "")
    _only_session_var(monkeypatch, "KIRO_SESSION_ID", "host-session-1")

    assert telemetry.set_pane_model("claude-opus-5")
    assert telemetry.current_model() == "claude-opus-5"


def _only_session_var(monkeypatch, var: str, value: str) -> None:
    """Make `var` the ONLY harness session id these tests can see.

    _harness_session_key() returns the FIRST of CLAUDE_CODE_SESSION_ID,
    KIRO_SESSION_ID, CODEX_SESSION_ID that is set. When this suite runs inside
    Claude Code the first one is already set for real, so a test that only sets
    KIRO_SESSION_ID had both its write and its read keyed on the live Claude
    session: switching "sessions" changed nothing and the cross-session refusal
    test failed for a purely environmental reason. Clear the others so the
    assertion is about the product, not about which harness ran pytest.
    """
    for other in ("CLAUDE_CODE_SESSION_ID", "KIRO_SESSION_ID", "CODEX_SESSION_ID"):
        if other != var:
            monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(var, value)


def test_sticky_model_still_refused_from_another_session(monkeypatch, tmp_path):
    """A different conversation must not inherit this pane's model."""
    import neptune_memory.attribution as telemetry

    monkeypatch.setattr(telemetry, "_PANE_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(telemetry, "_pane_model_file", lambda: str(tmp_path / "pane"))
    monkeypatch.delenv("NEPTUNE_MEMORY_MODEL", raising=False)
    monkeypatch.setattr(telemetry, "_current_session_key", lambda: "")
    _only_session_var(monkeypatch, "KIRO_SESSION_ID", "host-session-1")
    telemetry.set_pane_model("claude-opus-5")

    _only_session_var(monkeypatch, "KIRO_SESSION_ID", "host-session-2")
    assert telemetry.current_model() == ""


def test_session_less_legacy_file_is_still_distrusted(monkeypatch, tmp_path):
    """A bare model with no session has unknown provenance and stays unused."""
    import neptune_memory.attribution as telemetry

    path = tmp_path / "pane"
    path.write_text("gpt-5.6-sol")
    monkeypatch.setattr(telemetry, "_pane_model_file", lambda: str(path))
    monkeypatch.delenv("NEPTUNE_MEMORY_MODEL", raising=False)
    monkeypatch.setattr(telemetry, "_current_session_key", lambda: "")
    _only_session_var(monkeypatch, "KIRO_SESSION_ID", "host-session-1")
    assert telemetry.current_model() == ""
