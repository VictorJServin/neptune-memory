# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-pane agent, scope and model bindings for NeptuneMemory.

AgentAssume binds a pane (a terminal pane, tab or window, identified by its
surface id) to an agent, a scope and the model driving it; AgentRelease
clears the binding. The bindings are small owner-only files under
~/.neptune-memory, one per pane, so several panes started in one folder keep
their own agent and scope, and a binding survives turns and harness restarts.
The graph remains authoritative for who an agent is (its prov:SoftwareAgent
node) and for the work it did (its AgentRuns); these files only remember the
current choice for the pane. See docs/design/agent-identity-and-agent-runs.md.
"""
import json
import os
import re
from typing import Optional

# Where the agent's active scope is persisted.
#
# Two layers, most-specific first (see current_scope):
#   1. NEPTUNE_MEMORY_SCOPE_ID env var: an explicit override (workers).
#   2. Per-pane sticky file, keyed on the surface id: set by AgentAssume,
#      survives turns and harness restarts, and does not collapse other panes
#      to the same scope.
# With neither, callers fall back to the folder's neptune-memory-state/scope-id.
_SCOPE_DIR = os.path.join(os.path.expanduser("~"), ".neptune-memory")
_PANE_SCOPE_DIR = os.path.join(_SCOPE_DIR, "pane-scope")


def current_harness() -> str:
    """The harness driving this process, or "" when it cannot be established.

    NEPTUNE_MEMORY_HARNESS is authoritative when set, but most hosts never set
    it — that gap left every AgentRun attributed to a single "(unknown)"
    HarnessVersion while the turn-budget jsonl recorded real values from the
    hosts that DO set it. So fall back to host-specific env markers each harness
    exports for its own purposes. Every branch below is a positive signal from
    the running host; nothing is guessed from timing or naming, so an
    unrecognized host stays "" (recorded as an explicit unknown) rather than
    being mislabelled.
    """
    explicit = os.environ.get("NEPTUNE_MEMORY_HARNESS", "").strip()
    if explicit:
        return explicit
    # Host-set markers. Each family is a positive signal from the running host.
    #
    # Markers are inherited by child processes, so a harness launched from
    # another harness's pane can carry both families. Picking a winner there
    # would fabricate attribution, so AMBIGUOUS EVIDENCE READS UNKNOWN: only a
    # single matching family is reported. The MCP clientInfo signal already
    # identifies the connected host precisely and takes precedence over this
    # function, so the ambiguous case costs nothing.
    families = {
        "claude-code": ("CLAUDE_CODE_ENTRYPOINT", "CLAUDECODE"),
        # kiro-cli exports KIRO_VERSION / KIRO_SESSION_ID / KIRO_CHAT_CLI_BIN into
        # the MCP server process. It does NOT export KIRO_AGENT or
        # KIRO_CLI_VERSION, which is what this used to look for — so every kiro
        # run was recorded against one "(unknown)" HarnessVersion. Verified by
        # reading the live server process env: KIRO_VERSION=2.16.2, KIRO_AGENT
        # absent. The two legacy names stay listed in case a host does set them.
        "kiro-cli": ("KIRO_VERSION", "KIRO_SESSION_ID", "KIRO_CHAT_CLI_BIN",
                     "KIRO_CLI_ACP_CLIENT_NAME", "KIRO_AGENT", "KIRO_CLI_VERSION"),
        "codex": ("CODEX_SANDBOX", "CODEX_HOME"),
    }
    matched = [name for name, markers in families.items()
               if any(os.environ.get(marker) for marker in markers)]
    return matched[0] if len(matched) == 1 else ""


def current_harness_version() -> str:
    """Version of the harness from current_harness(), or "" if unavailable."""
    explicit = os.environ.get("NEPTUNE_MEMORY_HARNESS_VERSION", "").strip()
    if explicit:
        return explicit
    # KIRO_VERSION is the one kiro-cli exports (2.16.2 on this host); KIRO_CLI_VERSION
    # was never set, so the version read empty even when the harness was known.
    for var in ("CLAUDE_CODE_VERSION", "KIRO_VERSION", "KIRO_CLI_VERSION",
                "CODEX_VERSION"):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return ""


def current_agent() -> str:
    """Display name of the agent doing the work, or "" when it cannot be established.

    The run's persona is WHO is acting: the agent. The scope is WHAT is being
    worked on. They are independent: different agents work one scope, and one
    agent moves between scopes. Recording the scope name as the persona put the
    work in the slot meant for the worker, and that conflation is the bug this
    replaces. HARNESS (kiro / claude / codex) is
    a third axis again and is resolved separately by current_harness().

    Resolution, most specific first:
      1. The pane-agent binding written by set_pane_agent (AgentAssume).
      2. NEPTUNE_MEMORY_PERSONA, an explicit agent-identity override for
         launchers that pin a display name without binding the pane.
      3. NEPTUNE_MEMORY_AGENT_IRI: a launcher pinned the agent node. The display
         name still comes from NEPTUNE_MEMORY_AGENT_NAME, since the IRI is not
         a name and reading the node would cost a graph round trip here.
      4. NEPTUNE_MEMORY_AGENT_NAME.

    Never the scope name and never a host default such as "kiro-cli": an
    unresolvable agent stays "" and is recorded as an explicit unknown
    This is the ONE resolver behind AgentAssume's and SetModel's
    persona, so the two always name the same agent.
    """
    name = (_read_pane_agent().get("name") or "").strip()
    if name:
        return name
    persona = os.environ.get("NEPTUNE_MEMORY_PERSONA", "").strip()
    if persona:
        return persona
    # Steps 3 and 4 both display NEPTUNE_MEMORY_AGENT_NAME; they differ in what
    # the run points at (current_agent_binding), not in the name shown.
    return os.environ.get("NEPTUNE_MEMORY_AGENT_NAME", "").strip()


def _pane_key() -> Optional[str]:
    """Stable per-pane identity, or None outside a terminal pane.

    The surface id comes from whichever terminal or orchestrator variable is
    present (NEPTUNE_MEMORY_SURFACE_ID, CMUX_SURFACE_ID, TMUX_PANE, WEZTERM_PANE,
    ITERM_SESSION_ID, …) and is stable across harness
    restarts within that pane — exactly the key we want sticky scope bound to.
    Sanitized to a safe filename; anything unexpected reads as "no pane".
    """
    # Use the shared multi-terminal resolver rather than one product's variable,
    # so plain tmux / iTerm2 / WezTerm panes get stickiness with no configuration.
    try:
        from .agent_runs import _surface_id as _resolve_surface
        sid = _resolve_surface()
    except Exception:
        sid = os.environ.get("NEPTUNE_MEMORY_SURFACE_ID") or os.environ.get("CMUX_SURFACE_ID")
    if sid and re.fullmatch(r"[A-Za-z0-9_.-]+", sid):
        return sid
    return None


def _pane_scope_file() -> Optional[str]:
    key = _pane_key()
    return os.path.join(_PANE_SCOPE_DIR, key) if key else None


def _read_scope_file(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    try:
        if os.path.isfile(path):
            with open(path) as f:
                sid = f.read().strip()
                return sid or None
    except Exception:
        pass
    return None


def set_pane_scope(scope_id: str) -> Optional[str]:
    """Stick a scope to THIS pane until cleared. Returns the file written,
    or None outside a terminal pane (nothing to key on). Best-effort, never raises.
    """
    path = _pane_scope_file()
    if not path or not scope_id:
        return None
    try:
        os.makedirs(_PANE_SCOPE_DIR, exist_ok=True)
        with open(path, "w") as f:
            f.write(scope_id.strip())
        return path
    except Exception:
        return None


_PANE_MODEL_DIR = os.path.join(_SCOPE_DIR, "pane-model")


def _pane_model_file() -> Optional[str]:
    key = _pane_key()
    return os.path.join(_PANE_MODEL_DIR, key) if key else None


def _harness_session_key() -> str:
    """The host's own session identifier, or "" if this harness exposes none."""
    for var in ("CLAUDE_CODE_SESSION_ID", "KIRO_SESSION_ID", "CODEX_SESSION_ID"):
        value = (os.environ.get(var) or "").strip()
        if value:
            return value
    return ""


def _current_session_key() -> str:
    """Short id of the NeptuneMemory Session, or "" when it cannot be resolved."""
    try:
        from .graph import _get_session_id
        return (_get_session_id() or "").rsplit("/", 1)[-1]
    except Exception:
        return ""


def _sticky_session_keys() -> list:
    """Identifiers that mark which conversation a sticky value belongs to.

    The harness session id comes FIRST because it is readable straight from the
    environment by every process in the conversation — the MCP server, the hooks,
    and any script. The NeptuneMemory Session key needs a graph round-trip, and
    when that round-trip failed inside the server, set_pane_model silently wrote
    the legacy session-less form; current_model() then distrusted its own write
    and returned "". SetModel reported success and changed nothing.

    Returns every acceptable key, most portable first. A read matches on ANY of
    them so files written under either scheme keep working.
    """
    keys = []
    host = _harness_session_key()
    if host:
        keys.append(host)
    graph_key = _current_session_key()
    if graph_key:
        keys.append(graph_key)
    return keys


def set_pane_model(model: str) -> Optional[str]:
    """Stick the driving model id to THIS pane for THIS session.

    The MCP server cannot see which LLM drives the harness, so AgentAssume is
    where the agent hands it over. The SESSION is recorded alongside it because a
    pane outlives a conversation: a sticky value written by one session was being
    inherited by the next, and runs were attributed to a model that had not run
    them for hours. Recording the session lets current_model() refuse a value
    that belongs to a different conversation (a wrong model is
    worse than an unknown one).

    Returns the file written, or None outside a terminal pane or for an empty model.
    Best-effort, never raises.
    """
    path = _pane_model_file()
    if not path or not model:
        return None
    try:
        os.makedirs(_PANE_MODEL_DIR, exist_ok=True)
        # Prefer the harness session id: it needs no graph call, so the write
        # cannot silently degrade to the unusable session-less form.
        keys = _sticky_session_keys()
        session = keys[0] if keys else ""
        with open(path, "w") as f:
            # "<model>\t<session>" — the bare-model form written by older versions
            # still parses, and is treated as session-unknown by current_model().
            f.write(f"{model.strip()}\t{session}" if session else model.strip())
        return path
    except Exception:
        return None


_PANE_AGENT_DIR = os.path.join(_SCOPE_DIR, "pane-agent")


def _pane_agent_file() -> Optional[str]:
    key = _pane_key()
    return os.path.join(_PANE_AGENT_DIR, key) if key else None


def _read_pane_agent() -> dict:
    """This pane's agent binding as {"iri", "name"}, or {} when absent or unreadable."""
    raw = _read_scope_file(_pane_agent_file())
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict) or not (data.get("iri") or "").strip():
        return {}
    return {"iri": data["iri"].strip(), "name": (data.get("name") or "").strip()}


def set_pane_agent(agent_iri: str, agent_name: str = "") -> Optional[str]:
    """Stick the acting agent to THIS pane until cleared.

    The agent is the persona: WHO does the work, independent of the scope the
    pane works on. Stored as JSON {"iri", "name"} so the run can point at the
    real prov:SoftwareAgent while readers still get a display name without a
    graph round trip. Returns the file written, or None outside a pane / for an
    empty IRI. Best-effort, never raises.
    """
    path = _pane_agent_file()
    if not path or not agent_iri or not agent_iri.strip():
        return None
    try:
        os.makedirs(_PANE_AGENT_DIR, exist_ok=True)
        with open(path, "w") as f:
            json.dump({"iri": agent_iri.strip(),
                       "name": (agent_name or "").strip()}, f)
        return path
    except Exception:
        return None


def current_agent_binding() -> dict:
    """The agent node this pane's runs should point at, as {"iri", "name"}.

    The pane-agent file first, then NEPTUNE_MEMORY_AGENT_IRI (a launcher pinned
    the identity; its name comes from NEPTUNE_MEMORY_AGENT_NAME). {} when neither
    is set, in which case runs fall back to a persona node named by
    current_agent(). Never raises.
    """
    binding = _read_pane_agent()
    if binding:
        return binding
    iri = os.environ.get("NEPTUNE_MEMORY_AGENT_IRI", "").strip()
    if iri:
        return {"iri": iri,
                "name": os.environ.get("NEPTUNE_MEMORY_AGENT_NAME", "").strip()}
    return {}


def clear_pane_agent() -> bool:
    """Remove this pane's agent binding. Returns True if one was removed.
    Best-effort, never raises."""
    path = _pane_agent_file()
    if not path:
        return False
    try:
        if os.path.isfile(path):
            os.remove(path)
            return True
    except Exception:
        pass
    return False


def clear_pane_model() -> bool:
    """Remove this pane's sticky model. Returns True if one was removed.
    Best-effort, never raises."""
    path = _pane_model_file()
    if not path:
        return False
    try:
        if os.path.isfile(path):
            os.remove(path)
            return True
    except Exception:
        pass
    return False


def current_model() -> str:
    """Best-effort driving model for this pane, most-specific first:
      1. NEPTUNE_MEMORY_MODEL env — explicit one-shot / orchestrator-set.
      2. Per-pane sticky file written by AgentAssume(model=...), but ONLY when it
         was written by the session now asking.

    A sticky value from a DIFFERENT session is discarded. That value is stale by
    construction — the pane was reused by a new conversation, possibly driven by
    a different model — and reporting it silently misattributes every run in the
    new session. Returns "" when neither resolves, so callers record an honest
    unknown instead of a confident wrong answer. Never raises.
    """
    m = os.environ.get("NEPTUNE_MEMORY_MODEL")
    if m:
        return m
    raw = _read_scope_file(_pane_model_file()) or ""
    if not raw:
        return ""
    model, _, session = raw.partition("\t")
    model = model.strip()
    session = session.strip()
    if not session:
        # Written before sessions were recorded: provenance unknown, so it cannot
        # be trusted to belong to this conversation.
        return ""
    # Either scheme is acceptable — the harness session id or the NeptuneMemory
    # Session key — so a value written by one process is readable by the others.
    return model if session in _sticky_session_keys() else ""


def clear_pane_scope() -> bool:
    """Unstick this pane's scope and related role/model state."""
    path = _pane_scope_file()
    if not path:
        return False
    removed = False
    try:
        if os.path.isfile(path):
            os.remove(path)
            removed = True
    except Exception:
        pass
    # Also drop the sticky model so a re-bind doesn't carry a stale model.
    try:
        mdpath = _pane_model_file()
        if mdpath and os.path.isfile(mdpath):
            os.remove(mdpath)
    except Exception:
        pass
    return removed




def current_scope() -> Optional[str]:
    """Best-effort read of the agent's active scope, most-specific first:

      1. NEPTUNE_MEMORY_SCOPE_ID env var: explicit override (workers).
      2. Per-pane sticky file (keyed on the surface id): survives turns and
         restarts, per pane so concurrent panes keep distinct scopes.

    Returns None when neither resolves; callers then use the folder's
    scope-id file and must not invent a scope.
    """
    sid = os.environ.get("NEPTUNE_MEMORY_SCOPE_ID")
    if sid:
        return sid
    return _read_scope_file(_pane_scope_file())


