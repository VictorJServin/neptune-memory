# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Immutable, time-bounded AgentRun lifecycle.

See docs/design/agent-identity-and-agent-runs.md.

The graph boundary is injected so lifecycle semantics can be tested without a
Neptune runtime. Runtime callers pass ``graph._query``. Local state contains
only the active run IRI for the current pane; the graph remains authoritative.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from typing import Callable, Iterable, Optional

from .vocab import (
    DCTERMS_CREATED,
    DCTERMS_IS_PART_OF,
    DCTERMS_SUBJECT,
    IANA_LATEST_VER,
    MEMORY_CONSTRAINT,
    MEMORY_WORKSPACE,
    MEMORY_PROJECT,
    MEMORY_FEATURE,
    MEMORY_COMPONENT,
    MEMORY_FOCUS,
    MEMORY_INITIATIVE,
    MEMORY_INTERACTION,
    MEMORY_EPIC,
    MEMORY_SPRINT,
    MEMORY_MILESTONE,
    MEMORY_CONTEXT_FINGERPRINT,
    MEMORY_HARNESS_VERSION,
    MEMORY_MODEL_VERSION,
    MEMORY_PERSONA,
    MEMORY_PARENT_RUN,
    MEMORY_PROCEDURE,
    MEMORY_RESOURCE,
    MEMORY_SCOPE_CONTEXT_SNAPSHOT,
    run_create_labels,
    run_label_predicate,
    MEMORY_SURFACE_FINGERPRINT,
    MEMORY_VERSION,
    PROV_ACTIVITY,
    PROV_AGENT,
    PROV_ENTITY,
    PROV_ENDED_AT_TIME,
    PROV_STARTED_AT_TIME,
    PROV_PERSON,
    PROV_SOFTWARE_AGENT,
    PROV_USED,
    PROV_WAS_ASSOCIATED_WITH,
    PROV_WAS_INFORMED_BY,
    SCHEMA_NAME,
    SKOS_CONCEPT,
    SKOS_NARROWER,
    SKOS_PREF_LABEL,
)

_SCOPE_LABELS = (
    MEMORY_WORKSPACE, MEMORY_PROJECT, MEMORY_FEATURE, MEMORY_COMPONENT,
    MEMORY_FOCUS, MEMORY_INITIATIVE, MEMORY_EPIC, MEMORY_SPRINT,
    MEMORY_MILESTONE,
)


def _typed_scope_predicate(variable: str) -> str:
    return " OR ".join(f"{variable}:`{label}`" for label in _SCOPE_LABELS)


# The run's persona is the SOFTWARE agent it was associated with, in either node
# shape: a bound prov:SoftwareAgent, or the name-keyed memory:Persona minted when
# only a name was known. The prov:Person leg of wasAssociatedWith (who the agent
# worked for) is excluded by construction, so it can never read as the persona.
# Readers of a run's persona (active_run_dimensions, used by SetModel to carry
# the agent to the successor) accept both shapes.
_PERSONA_NODE_PREDICATE = (f"(persona:`{MEMORY_PERSONA}` "
                           f"OR persona:`{PROV_SOFTWARE_AGENT}`)")

Query = Callable[[str, Optional[dict]], list[dict]]
_UNKNOWN = "(unknown)"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_dir() -> Path:
    """Where active-run pointers are written: ~/.neptune-memory/pane-agent-run,
    or NEPTUNE_MEMORY_AGENT_RUN_DIR when set."""
    explicit = os.environ.get("NEPTUNE_MEMORY_AGENT_RUN_DIR")
    return Path(explicit or str(Path.home() / ".neptune-memory" / "pane-agent-run"))


# A "surface" is one concurrent workspace — a terminal pane, a tab, a window —
# used to keep a scope binding sticky when several agents run side by side.
#
# This used to read ONE variable, CMUX_SURFACE_ID, set by an in-repo experiment
# (experiments/cmux-orchestrator). That made a contributor's private tooling a
# documented requirement for everyone else: an external user following the Codex
# setup was told to allowlist a variable they would never have set, and got no
# pane stickiness because of it. The concept is generic; only the detector was
# specific.
#
# Ordered most-explicit-first. Every entry after the override is a variable the
# terminal or multiplexer already sets, so the common cases — plain tmux, iTerm2,
# WezTerm, Windows Terminal, Zellij — work with zero configuration.
_SURFACE_ENV_VARS = (
    "NEPTUNE_MEMORY_SURFACE_ID",  # explicit: any harness, wrapper or orchestrator
    "CMUX_SURFACE_ID",            # cmux orchestrator (kept for back-compat)
    "TMUX_PANE",                  # tmux, unique per pane
    "WEZTERM_PANE",
    "ZELLIJ_PANE_ID",
    "KITTY_WINDOW_ID",
    "ITERM_SESSION_ID",           # iTerm2
    "WT_SESSION",                 # Windows Terminal
    "TERM_SESSION_ID",            # macOS Terminal
    "VSCODE_SESSION_ID",
)


def _surface_id() -> Optional[str]:
    """The current surface identifier, or None when this host exposes none.

    None is a legitimate answer, not an error: now the active-run
    pointer keys on the SESSION, so attribution works without a surface. A
    surface, where one exists, is a grouping label that additionally lets a
    binding stick to one pane while its neighbours keep their own.
    """
    for var in _SURFACE_ENV_VARS:
        value = (os.environ.get(var) or "").strip()
        # Reject path separators and NULs: the value becomes part of a filename
        # for the sticky-binding file, so a crafted value must not escape the
        # directory.
        if value and not any(p in value for p in ("/", "\\", "..", "\x00")):
            return value
    return None


def _active_file() -> Optional[Path]:
    """Where this execution's active-run pointer lives.

    Keyed on the SESSION, not on the cmux surface. The old surface key made
    attribution impossible outside cmux: surface_fingerprint() raises without
    CMUX_SURFACE_ID, so active_run_id() returned None and every plain terminal
    lost its run. Sessions exist in every harness, so ten separate
    terminals now keep ten separate pointers. A surface, when one exists, is
    still recorded ON the run as a grouping label — just not used as the key.
    """
    key = _active_pointer_key()
    return _run_dir() / key if key else None


def _active_pointer_key() -> Optional[str]:
    """Filesystem-safe per-session key for the active-run pointer.

    Returns None when no key can be derived. Local-only paths (a local Episode
    write with no graph configured) must degrade to "no active run" rather than
    raising — losing the durable local record because telemetry could not name a
    run would be the wrong trade.
    """
    # Unified Session Identity: the session a host caller pinned (the hooks
    # and capture pin the run directory's state file), else the graph's own
    # resolution. Never a private env or disk resolver.
    try:
        from .session_identity import pinned_session_id
        session = pinned_session_id() or ""
    except Exception:
        session = ""
    if not session:
        try:
            from .graph import _get_session_id
            session = _get_session_id() or ""
        except Exception:
            session = ""
    session = session.rsplit("/", 1)[-1].strip()
    if session:
        # A session belongs to a folder (Unified Session Identity), so several
        # panes started in one folder share it. Key the pointer on the pane
        # too when there is one, or every pane in that folder overwrites the
        # others' active run.
        surface = _surface_id()
        if surface:
            return hashlib.sha256(f"{session}\0{surface}".encode("utf-8")).hexdigest()
        return hashlib.sha256(session.encode("utf-8")).hexdigest()
    # No session anywhere: fall back to the surface so cmux panes still work,
    # rather than collapsing every terminal into one shared pointer.
    surface = _surface_id()
    if not surface:
        return None
    try:
        return surface_fingerprint(surface)
    except RuntimeError:
        return None


def _read_secret_file(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError(f"unsafe secret file: {path}")
        if info.st_mode & 0o077:
            raise RuntimeError(f"secret file permissions must be 0600: {path}")
        value = os.read(fd, 4096)
    finally:
        os.close(fd)
    if len(value) < 32:
        raise RuntimeError(f"secret file must contain at least 32 bytes: {path}")
    return value


def _surface_key() -> bytes:
    """Return a host-local secret used to pseudonymize surface identifiers."""
    override = os.environ.get("NEPTUNE_MEMORY_SURFACE_KEY")
    if override:
        value = override.encode("utf-8")
        if len(value) < 32:
            raise RuntimeError("NEPTUNE_MEMORY_SURFACE_KEY must contain at least 32 bytes")
        return value
    root = Path.home() / ".neptune-memory"
    path = root / "surface-key"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    try:
        return _read_secret_file(path)
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            return _read_secret_file(path)
        with os.fdopen(fd, "wb") as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        return key


def surface_fingerprint(surface_id: Optional[str] = None, *, key: bytes | None = None) -> str:
    """Stable HMAC-SHA256 pseudonym; raw host/surface values never reach graph."""
    surface = surface_id or _surface_id()
    if not surface:
        # Name every accepted variable, not one product's. A message citing a
        # single private tool sent users to configure something irrelevant.
        raise RuntimeError(
            "no surface identifier found — set NEPTUNE_MEMORY_SURFACE_ID, or run "
            "inside a terminal that exports one of: "
            + ", ".join(_SURFACE_ENV_VARS[1:]))
    return hmac.new(key or _surface_key(), surface.encode("utf-8"), hashlib.sha256).hexdigest()


def context_fingerprint(*, procedure_versions: Iterable[str] = (),
                        manifest_versions: Iterable[str] = (),
                        constraint_ids: Iterable[str] = (),
                        evaluation_taxonomy: str = "") -> str:
    """Canonical fingerprint of effective instructions/configuration."""
    doc = {
        "procedure_versions": sorted(set(procedure_versions)),
        "manifest_versions": sorted(set(manifest_versions)),
        "constraint_ids": sorted(set(constraint_ids)),
        "evaluation_taxonomy": evaluation_taxonomy or _UNKNOWN,
    }
    payload = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def resolve_context_fingerprint(scope_id: str, *, query: Query,
                                evaluation_taxonomy: str = "quality-cost-speed/v1") -> str:
    """Fingerprint the effective role/configuration attached to a scope.

    Ancestor scopes are included because their constraints and role material are
    inherited. Missing versions remain absent; no timestamp/name heuristics are
    used to fabricate provenance.
    """
    rows = query(
        f"MATCH (scope {{id: $scope}}) "
        f"OPTIONAL MATCH (scope)<-[:`{SKOS_NARROWER}`*0..10]-(ancestor) "
        "WITH collect(DISTINCT scope.id) + collect(DISTINCT ancestor.id) AS scope_ids "
        f"OPTIONAL MATCH (p:`{MEMORY_PROCEDURE}`)-[:`{DCTERMS_IS_PART_OF}`]->(ps) "
        f"WHERE ps.id IN scope_ids OPTIONAL MATCH (p)-[:`{IANA_LATEST_VER}`]->(pv) "
        "WITH scope_ids, collect(DISTINCT coalesce(pv.id, p.id)) AS procedure_versions "
        f"OPTIONAL MATCH (r:`{MEMORY_RESOURCE}`)-[:`{DCTERMS_IS_PART_OF}`]->(rs) "
        f"WHERE rs.id IN scope_ids OPTIONAL MATCH (r)-[:`{DCTERMS_SUBJECT}`]->"
        f"(tag:`{SKOS_CONCEPT}` {{`{SKOS_PREF_LABEL}`: 'capability-manifest'}}) "
        f"OPTIONAL MATCH (r)-[:`{IANA_LATEST_VER}`]->(rv) "
        "WITH scope_ids, procedure_versions, "
        "collect(DISTINCT CASE WHEN tag IS NULL THEN NULL ELSE coalesce(rv.id, r.id) END) "
        "AS manifest_versions "
        f"OPTIONAL MATCH (c:`{MEMORY_CONSTRAINT}`)-[:`{DCTERMS_IS_PART_OF}`]->(cs) "
        "WHERE cs.id IN scope_ids "
        "RETURN procedure_versions, manifest_versions, "
        "collect(DISTINCT c.id) AS constraint_ids",
        {"scope": scope_id},
    )
    row = rows[0] if rows else {}
    return context_fingerprint(
        procedure_versions=[v for v in (row.get("procedure_versions") or []) if v],
        manifest_versions=[v for v in (row.get("manifest_versions") or []) if v],
        constraint_ids=[v for v in (row.get("constraint_ids") or []) if v],
        evaluation_taxonomy=evaluation_taxonomy,
    )


def active_run_id() -> Optional[str]:
    path = _active_file()
    if not path:
        return None
    return _read_pointer(path)


def _read_pointer(path: Path) -> Optional[str]:
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return None
            value = os.read(fd, 8192).decode("utf-8").strip()
        finally:
            os.close(fd)
        return value or None
    except OSError:
        return None


def set_active_run_id(run_id: str) -> str:
    path = _active_file()
    if not path:
        raise RuntimeError("a session or surface id is required for AgentRun attribution")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(run_id)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return str(path)


def _clear_active_run_id() -> None:
    path = _active_file()
    if not path:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _ref_key(*parts: str) -> str:
    canonical = "\x1f".join(parts).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


_IDENTITY_MAX_LEN = 200


# Alias map for pane-declared model names to the Bedrock invocation id that
# usage telemetry records, so a ModelVersion names the model the same way.
_MODEL_ALIASES = {
    "gpt-5.6-sol":   "openai.gpt-5.6-sol",
    "gpt-5.6-terra": "openai.gpt-5.6-terra",
    "gpt-5.6-luna":  "openai.gpt-5.6-luna",
    "gpt-5.5":       "openai.gpt-5.5",
    "gpt-5.4":       "openai.gpt-5.4",
    "gpt-oss-120b":  "openai.gpt-oss-120b",
    "gpt-oss-20b":   "openai.gpt-oss-20b",
}

_PROVIDER_PREFIXES = ("global.anthropic.", "anthropic.", "global." + "us.")  # Bedrock inference-profile prefix

import re as _re
_CONTEXT_BRACKET_RE = _re.compile(r'\[[^\]]*\]$')


def canonicalize_model(name: str) -> str:
    """Normalize a model identifier to one canonical string, at write time.

    Panes and tailers use different conventions for the same underlying
    model:
      * a pane might declare ``"gpt-5.6-sol"`` via AgentAssume;
      * its tailer records ``"openai.gpt-5.6-sol"`` from the actual
        Bedrock invocation;
      * a Claude Code hook reports ``"claude-opus-4-7[1m]"`` with the
        context-window suffix, or ``"global.anthropic.claude-opus-4-7[1m]"``
        with the full Bedrock id.

    Same physical model, four names, unjoinable at read time. This
    function funnels every model string through one canonical form so the
    run's ModelVersion and usage telemetry name the model identically.

    Canonicalization is deterministic and NOT fabrication:
    a value that already round-trips returns byte-for-byte identical.
    Steps, in order:
      1. Strip control chars (tab/CR/LF/NUL) via _sanitize_identity.
      2. Strip a trailing ``[context-window]`` bracket if present.
      3. Strip known provider prefixes (``global.anthropic.``, etc.) so
         Claude models canonicalize to their bare Bedrock names.
      4. Alias-map pane-declared OpenAI names to their ``openai.*``
         Bedrock form (that's how the pricing table keys them).

    Empty in → empty out; the caller decides whether to substitute
    ``_UNKNOWN``.
    """
    if not name:
        return ""
    s = _sanitize_identity(name)
    if not s:
        return ""
    s = _CONTEXT_BRACKET_RE.sub("", s).strip()
    for prefix in _PROVIDER_PREFIXES:
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    return _MODEL_ALIASES.get(s, s)


def _sanitize_identity(value: str) -> str:
    """Canonicalize a harness / model / persona identifier before it enters the graph.

    Some harnesses (observed: Q DEV CLI) emit ``model_id`` as ``name\\tsession_uuid``
    — the tab-suffixed shape hashes to a distinct ``ModelVersion`` node and creates
    a per-session sprawl of one-off rows the effectiveness panel then cannot
    collapse. Split at the first control character (tab / CR / LF / vertical
    tab / form feed / NUL / ANSI ESC) and keep only the token before it. Also
    trim outer whitespace and cap length so a runaway string cannot balloon
    the graph. Empty in → empty out; the caller substitutes ``_UNKNOWN``.

    This is CANONICALIZATION, not fabrication: a value that
    already round-trips cleanly is returned byte-for-byte identical.
    """
    if not value:
        return ""
    s = value.strip()
    # Cut at the first ASCII control char (0x00–0x1F or 0x7F). ANSI escape,
    # embedded tabs and any accidental newlines all disappear at the same
    # boundary.
    for i, ch in enumerate(s):
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            s = s[:i]
            break
    s = s.strip()
    if len(s) > _IDENTITY_MAX_LEN:
        s = s[:_IDENTITY_MAX_LEN]
    return s


def start_agent_run(*, scope_id: str, session_id: str,
                    agent: str = "", agent_iri: str = "",
                    person_id: str | None = None,
                    harness: str = "", harness_version: str = "",
                    model: str = "", context_snapshot: str = "",
                    query: Query, run_id: str,
                    entity_id_factory: Callable[[str, str], str],
                    now: str | None = None,
                    surface_key: bytes | None = None,
                    parent_run_id: str = "",
                    persona: str | None = None) -> dict:
    """Atomically close every open run for this surface and create its successor.

    The local active pointer is written only after the graph query returns the
    newly created run. Missing dimensions are recorded as explicit unknowns.

    The run is prov:wasAssociatedWith the AGENT doing the work, never the scope
    it works on. When `agent_iri` names a bound prov:SoftwareAgent
    the run points at that node; otherwise a memory:Persona node named `agent`
    is MERGEd as before. `person_id`, when given, adds a second
    wasAssociatedWith edge to the prov:Person the agent works for, which is the
    PROV-conformant per-run agent/person pair. `persona=` is a deprecated alias
    for `agent`, kept while callers migrate.
    """
    if not scope_id or not session_id or not run_id:
        raise ValueError("scope_id, session_id, and run_id are required")
    if persona is not None and not agent:
        agent = persona
    agent_iri = (agent_iri or "").strip()
    person_id = (person_id or "").strip() or None
    ts = now or _now()
    # Canonicalize identity strings BEFORE hashing — a tab-suffixed model id
    # ("claude-opus-5\tSESSION_UUID") must not mint a distinct ModelVersion
    # node per session. See _sanitize_identity docstring for the contract.
    # For the model in particular, ALSO apply the pane-name to Bedrock-id
    # canonicalization so one physical model is one ModelVersion.
    harness = _sanitize_identity(harness) or _UNKNOWN
    harness_version = _sanitize_identity(harness_version) or _UNKNOWN
    model = canonicalize_model(model) or _UNKNOWN
    agent = _sanitize_identity(agent) or _UNKNOWN
    context_snapshot = context_snapshot.strip() or _UNKNOWN
    # Optional grouping label. Outside cmux there is no surface, and that must
    # NOT block attribution — the session is the identity now.
    try:
        surface = surface_fingerprint(key=surface_key)
    except RuntimeError:
        surface = _UNKNOWN
    # The persona IRI kind stays "persona": it is the id of the name-keyed
    # memory:Persona node, and renaming it would mint a twin for every agent.
    agent_key = _ref_key(agent)
    harness_key = _ref_key(harness, harness_version)
    model_key = _ref_key(model)
    reference_ids = {
        "persona_id": entity_id_factory("persona", agent_key),
        "harness_id": entity_id_factory("harness-version", harness_key),
        "model_id": entity_id_factory("model-version", model_key),
        "context_id": entity_id_factory("scope-context", context_snapshot),
    }
    association_ids = {}
    if agent_iri:
        association_ids["agent_iri"] = agent_iri
    if person_id:
        association_ids["person"] = person_id
    all_ids = {"scope_id": scope_id, "session_id": session_id,
               "run_id": run_id, **reference_ids, **association_ids}
    if any(not value.startswith(("https://", "http://", "urn:"))
           for value in all_ids.values()):
        raise ValueError("AgentRun graph identifiers must be absolute IRIs")
    params = {
        "scope": scope_id,
        "session": session_id,
        "run": run_id,
        "ts": ts,
        "surface": surface,
        "agent": agent,
        "agent_key": agent_key,
        "harness": harness,
        "harness_version": harness_version,
        "harness_key": harness_key,
        "model": model,
        "model_key": model_key,
        "context": context_snapshot,
        **reference_ids,
        **association_ids,
    }
    # The bound agent and the person are MATCHed in the ANCHOR, before any
    # predecessor is closed: a MATCH that finds nothing after the SET would
    # commit the closure with no successor. A missing node yields no rows, so
    # nothing is written and creation is reported unconfirmed below.
    anchor_cypher = "MATCH (scope {id: $scope}) "
    if agent_iri:
        anchor_cypher += (f"MATCH (persona:`{PROV_SOFTWARE_AGENT}` "
                          "{id: $agent_iri}) ")
    if person_id:
        anchor_cypher += f"MATCH (person:`{PROV_PERSON}` {{id: $person}}) "
    anchor_cypher += f"MERGE (session:`{MEMORY_SESSION_LABEL}` {{id: $session}}) "
    # Bound variables every WITH must carry from the anchor to the CREATE.
    carry = ("scope, session" + (", persona" if agent_iri else "")
             + (", person" if person_id else ""))
    # Only a name is known: MERGE the name-keyed Persona node, as before. A
    # bound agent is already in scope from the anchor MATCH.
    persona_cypher = "" if agent_iri else (
        f"MERGE (persona:`{MEMORY_PERSONA}`:`{PROV_AGENT}` {{id: $persona_id}}) "
        f"  ON CREATE SET persona.`{MEMORY_CONTEXT_FINGERPRINT}` = $agent_key, "
        f"  persona.`{SCHEMA_NAME}` = $agent "
    )
    reference_cypher = (
        persona_cypher +
        f"MERGE (harness:`{MEMORY_HARNESS_VERSION}`:`{PROV_ENTITY}` {{id: $harness_id}}) "
        f"  ON CREATE SET harness.`{MEMORY_CONTEXT_FINGERPRINT}` = $harness_key, "
        f"  harness.`{SCHEMA_NAME}` = $harness, harness.`{MEMORY_VERSION}` = $harness_version "
        f"MERGE (model:`{MEMORY_MODEL_VERSION}`:`{PROV_ENTITY}` {{id: $model_id}}) "
        f"  ON CREATE SET model.`{MEMORY_CONTEXT_FINGERPRINT}` = $model_key, "
        f"  model.`{SCHEMA_NAME}` = $model "
        f"MERGE (context:`{MEMORY_SCOPE_CONTEXT_SNAPSHOT}`:`{PROV_ENTITY}` {{id: $context_id}}) "
        f"  ON CREATE SET context.`{MEMORY_CONTEXT_FINGERPRINT}` = $context, "
        f"  context.`{DCTERMS_CREATED}` = datetime($ts) "
    )
    create_cypher = (
        f"CREATE (run:{run_create_labels()}:`{PROV_ACTIVITY}` {{id: $run, "
        f"`{MEMORY_SURFACE_FINGERPRINT}`: $surface, "
        f"`{PROV_STARTED_AT_TIME}`: datetime($ts)}}) "
        f"CREATE (run)-[:`{DCTERMS_IS_PART_OF}`]->(scope) "
        f"CREATE (run)-[:`{DCTERMS_IS_PART_OF}`]->(session) "
        f"CREATE (run)-[:`{PROV_WAS_ASSOCIATED_WITH}`]->(persona) "
        f"CREATE (run)-[:`{PROV_USED}`]->(harness) "
        f"CREATE (run)-[:`{PROV_USED}`]->(model) "
        f"CREATE (run)-[:`{PROV_USED}`]->(context) "
        + (f"CREATE (run)-[:`{PROV_WAS_ASSOCIATED_WITH}`]->(person) "
           if person_id else "")
    )
    # A CHILD execution (a dispatched subagent) declares its parent run and must
    # never close it — the parent is still working. Declare-the-parent rather
    # than detect-the-child, because only Claude Code exposes a child marker:
    # Kiro subagents are separate processes with no session env at all, and Codex
    # subagents share the parent's process and environment entirely, so there is
    # nothing to detect. Verified across all three harnesses.
    parent_run = (parent_run_id
                  or os.environ.get("NEPTUNE_MEMORY_PARENT_RUN", "")).strip()
    if parent_run:
        rows = query(
            anchor_cypher
            + f"WITH {carry} "
            + "MATCH (parent {id: $parent_run}) "
            # A closed parent is not a parent this run can belong to. Failing
            # closed here matters: falling back to top-level would make the child
            # eligible to lazily close its own parent.
            + f"WHERE {run_label_predicate('parent')} AND parent.`{PROV_ENDED_AT_TIME}` IS NULL "
            + f"WITH {carry}, parent "
            + reference_cypher + create_cypher
            + f"CREATE (run)-[:`{PROV_WAS_INFORMED_BY}`]->(parent) "
            + f"CREATE (run)-[:`{MEMORY_PARENT_RUN}`]->(parent) "
            + "RETURN run.id AS id, parent.id AS parent_id",
            {**params, "parent_run": parent_run},
        )
        if not rows or rows[0].get("id") != run_id:
            raise RuntimeError(
                "child AgentRun creation was not confirmed; the declared parent "
                "must exist and still be open")
        set_active_run_id(run_id)
        # previous_id stays None: a child has a PARENT, not a predecessor. They
        # were the same field before, which made the two relations unreadable.
        return {"id": run_id, "previous_id": None,
                "parent_id": rows[0].get("parent_id") or parent_run}

    # Top-level run: close the open runs in THIS SCOPE that this run replaces.
    # No harness emits a session end, so a successor's arrival is the signal
    # that a predecessor is done, but only for the SAME pane. A run from another
    # pane that is still working must stay open: closing it (the rule until
    # 2026-12-05, "every open run of another session") cut the other pane's run
    # short whenever two panes worked one scope. A run is replaced when:
    #   1. it has this run's surface fingerprint (same pane), or
    #   2. neither run has a surface and both are in the same session (a plain
    #      terminal outside a multiplexer), or
    #   3. it is stale: nothing happened in it (latest Interaction, else its
    #      start) for NEPTUNE_MEMORY_RUN_STALE_HOURS (default 12).
    # Children are excluded via memory:parentRun, NOT prov:wasInformedBy:
    # successors carry wasInformedBy too, so using it made every successor
    # immune to closure (five open runs on one scope before it was caught).
    try:
        stale_hours = float(os.environ.get("NEPTUNE_MEMORY_RUN_STALE_HOURS", "") or 12)
    except ValueError:
        stale_hours = 12.0
    from datetime import timedelta as _td
    cutoff = (datetime.fromisoformat(ts.replace("Z", "+00:00"))
              - _td(hours=stale_hours)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    candidates = query(
        f"MATCH (open)-[:`{DCTERMS_IS_PART_OF}`]->(scope {{id: $scope}}) "
        f"WHERE {run_label_predicate('open')} AND open.`{PROV_ENDED_AT_TIME}` IS NULL "
        f"  AND NOT (open)-[:`{MEMORY_PARENT_RUN}`]->() "
        f"OPTIONAL MATCH (i:`{MEMORY_INTERACTION}`)-[:`{DCTERMS_IS_PART_OF}`]->(open) "
        f"OPTIONAL MATCH (open)-[:`{DCTERMS_IS_PART_OF}`]->(same:`{MEMORY_SESSION_LABEL}` {{id: $session}}) "
        f"WITH open, max(i.`{DCTERMS_CREATED}`) AS last_at, count(same) > 0 AS same_session "
        f"RETURN open.id AS id, open.`{MEMORY_SURFACE_FINGERPRINT}` AS surface, "
        f"  toString(coalesce(last_at, open.`{PROV_STARTED_AT_TIME}`)) AS last_at, "
        f"  toString(open.`{PROV_STARTED_AT_TIME}`) AS started, same_session",
        {"scope": scope_id, "session": session_id},
    ) or []

    def _replaced(row) -> tuple:
        if surface != _UNKNOWN and row.get("surface") == surface:
            return (True, 2)                      # same pane: preferred predecessor
        if (surface == _UNKNOWN and row.get("surface") in (None, "", _UNKNOWN)
                and row.get("same_session")):
            return (True, 1)
        last = str(row.get("last_at") or "")
        if last and last.replace("+00:00", "Z") < cutoff:
            return (True, 0)                      # stale, from any pane
        return (False, 0)

    replaced = sorted(((r, _replaced(r)[1]) for r in candidates if _replaced(r)[0]),
                      key=lambda x: (x[1], str(x[0].get("started") or "")), reverse=True)
    close_ids = [r["id"] for r, _ in replaced]
    rows = None
    if close_ids:
        params = dict(params, close_ids=close_ids, previous=close_ids[0])
        rows = query(
            anchor_cypher
            + f"WITH {carry} "
            f"MATCH (old) WHERE old.id IN $close_ids AND {run_label_predicate('old')} "
            f"  AND old.`{PROV_ENDED_AT_TIME}` IS NULL "
            f"WITH {carry}, collect(old) AS open_runs "
            "UNWIND open_runs AS old "
            f"SET old.`{PROV_ENDED_AT_TIME}` = datetime($ts) "
            f"WITH DISTINCT {carry} "
            f"MATCH (previous {{id: $previous}}) "
            f"WITH {carry}, previous "
            + reference_cypher + create_cypher
            + f"CREATE (run)-[:`{PROV_WAS_INFORMED_BY}`]->(previous) "
            + "RETURN run.id AS id, previous.id AS previous_id",
            params,
        )
    if not close_ids or not rows:
        # No run to replace, or every one was closed by someone else between
        # the read and this write (the MATCH found nothing open): create the
        # run on its own rather than fail the assume.
        rows = query(
            anchor_cypher
            + f"WITH {carry} "
            + reference_cypher + create_cypher
            + "RETURN run.id AS id, NULL AS previous_id",
            params,
        )
    if not rows or rows[0].get("id") != run_id:
        raise RuntimeError("AgentRun creation was not confirmed; active pointer unchanged")
    set_active_run_id(run_id)
    return {"id": run_id, "previous_id": rows[0].get("previous_id")}


def close_agent_run(*, query: Query, now: str | None = None) -> bool:
    """Close the active run, retaining the pointer if graph closure is unconfirmed."""
    run_id = active_run_id()
    if not run_id:
        return False
    rows = query(
        f"MATCH (run {{id: $id}}) "
        f"WHERE {run_label_predicate('run')} AND run.`{PROV_ENDED_AT_TIME}` IS NULL "
        f"SET run.`{PROV_ENDED_AT_TIME}` = datetime($ts) RETURN run.id AS id",
        {"id": run_id, "ts": now or _now()},
    )
    if not rows or rows[0].get("id") != run_id:
        raise RuntimeError("AgentRun closure was not confirmed; active pointer retained")
    _clear_active_run_id()
    return True


def close_surface_runs(*, query: Query, now: str | None = None) -> int:
    """Close the open top-level runs of THIS pane found by its surface fingerprint.

    The active-run pointer is keyed on the session, and a restarted harness has a
    new session, so its pointer no longer names the run it left open. The pane's
    fingerprint, recorded on every run, still does. Subagent runs and other panes'
    runs are never touched. Raises when a closure is not confirmed. Returns how many
    runs were closed.
    """
    surface = _surface_id()
    if not surface:
        return 0
    rows = query(
        f"MATCH (run) WHERE {run_label_predicate('run')} "
        f"AND run.`{MEMORY_SURFACE_FINGERPRINT}` = $fp "
        f"AND run.`{PROV_ENDED_AT_TIME}` IS NULL "
        f"AND NOT (run)-[:`{MEMORY_PARENT_RUN}`]->() RETURN run.id AS id",
        {"fp": surface_fingerprint(surface)},
    ) or []
    closed = 0
    for row in rows:
        run_id = row.get("id")
        if not run_id:
            continue
        done = query(
            f"MATCH (run {{id: $id}}) "
            f"WHERE {run_label_predicate('run')} AND run.`{PROV_ENDED_AT_TIME}` IS NULL "
            f"SET run.`{PROV_ENDED_AT_TIME}` = datetime($ts) RETURN run.id AS id",
            {"id": run_id, "ts": now or _now()},
        )
        if not done or done[0].get("id") != run_id:
            raise RuntimeError("AgentRun closure was not confirmed; bindings kept")
        closed += 1
    return closed


class ParentRunUnavailable(RuntimeError):
    """No confirmed open parent AgentRun could be discovered for a dispatch."""

def discover_parent_run(*, query: Query, expected_scope: Optional[str] = None,
                        expected_session: Optional[str] = None) -> str:
    """Return the current execution's open run, for declaring to a child.

    Runs in the PARENT before dispatch, where the parent context is actually
    known, and returns an id the dispatcher passes to the child as
    NEPTUNE_MEMORY_PARENT_RUN (or parent_run_id). The child then re-validates it.

    Never guesses: no newest-run-by-timestamp, no process ancestry, no surface
    matching. If the pointer is absent, or the run is closed, or it does not
    belong to the expected scope/session, this raises and the dispatcher decides
    whether to dispatch without child attribution or to block.
    """
    candidate = active_run_id()
    if not candidate:
        raise ParentRunUnavailable("no active parent AgentRun for this session")
    rows = query(
        f"MATCH (run {{id: $run}}) "
        f"WHERE {run_label_predicate('run')} AND run.`{PROV_ENDED_AT_TIME}` IS NULL "
        f"MATCH (run)-[:`{DCTERMS_IS_PART_OF}`]->(scope) "
        f"WHERE ({_typed_scope_predicate('scope')}) "
        f"MATCH (run)-[:`{DCTERMS_IS_PART_OF}`]->"
        f"(session:`{MEMORY_SESSION_LABEL}`) "
        "RETURN run.id AS id, scope.id AS scope, session.id AS session",
        {"run": candidate},
    )
    if not rows:
        raise ParentRunUnavailable(
            f"parent AgentRun {candidate} is missing or already closed")
    row = rows[0]
    if expected_scope and row.get("scope") != expected_scope:
        raise ParentRunUnavailable(
            f"parent AgentRun {candidate} does not belong to {expected_scope}")
    if expected_session and row.get("session") != expected_session:
        raise ParentRunUnavailable(
            f"parent AgentRun {candidate} does not belong to {expected_session}")
    return row["id"]


# Avoid importing graph.py here. This label alias keeps the injected-query
# module acyclic while still using the canonical vocabulary value.
from .vocab import MEMORY_SESSION as MEMORY_SESSION_LABEL


def active_run_dimensions(*, query: Query) -> dict:
    """Return the active open run and its immutable attribution tuple."""
    run_id = active_run_id()
    if not run_id:
        return {}
    rows = query(
        f"MATCH (run {{id: $run}}) "
        f"WHERE {run_label_predicate('run')} AND run.`{PROV_ENDED_AT_TIME}` IS NULL "
        f"MATCH (run)-[:`{DCTERMS_IS_PART_OF}`]->(scope) "
        f"WHERE ({_typed_scope_predicate('scope')}) "
        f"MATCH (run)-[:`{DCTERMS_IS_PART_OF}`]->"
        f"(session:`{MEMORY_SESSION_LABEL}`) "
        f"OPTIONAL MATCH (run)-[:`{PROV_WAS_ASSOCIATED_WITH}`]->(persona) "
        f"WHERE {_PERSONA_NODE_PREDICATE} "
        f"OPTIONAL MATCH (run)-[:`{PROV_USED}`]->"
        f"(harness:`{MEMORY_HARNESS_VERSION}`) "
        f"OPTIONAL MATCH (run)-[:`{PROV_USED}`]->"
        f"(model:`{MEMORY_MODEL_VERSION}`) "
        f"OPTIONAL MATCH (run)-[:`{PROV_USED}`]->"
        f"(context:`{MEMORY_SCOPE_CONTEXT_SNAPSHOT}`) "
        f"RETURN run.id AS id, scope.id AS scope, session.id AS session, "
        f"persona.`{SCHEMA_NAME}` AS persona, persona.id AS persona_id, "
        f"harness.`{SCHEMA_NAME}` AS harness, "
        f"harness.`{MEMORY_VERSION}` AS harness_version, "
        f"model.`{SCHEMA_NAME}` AS model, "
        f"context.`{MEMORY_CONTEXT_FINGERPRINT}` AS context",
        {"run": run_id},
    )
    return rows[0] if rows else {}


def effective_context_fingerprint(scope_id: str, *, query: Query) -> str:
    """Return a validated explicit digest or derive one from graph evidence."""
    override = os.environ.get("NEPTUNE_MEMORY_CONTEXT_FINGERPRINT", "").strip()
    if override:
        if len(override) != 64 or any(ch not in "0123456789abcdef" for ch in override):
            raise ValueError(
                "NEPTUNE_MEMORY_CONTEXT_FINGERPRINT must be a 64-character "
                "lowercase SHA-256 digest"
            )
        return override
    return resolve_context_fingerprint(scope_id, query=query)
