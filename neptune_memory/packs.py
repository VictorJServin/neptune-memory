# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Packs: optional, use-specific additions to the memory server.

A pack is a separately installed Python distribution that registers one class
in the ``neptune_memory.packs`` entry-point group. It may add vocabulary
(prefixes, edge types, identifier prefixes), MCP tools, agent instructions,
install steps and a health check. Examples: a development pack that links
memory records to source code, or a call-centre pack with call-centre tools.

Packs are off by default. Only the names listed in ``NEPTUNE_MEMORY_PACKS``
(comma separated) are loaded; with the variable unset the entry-point group is
not even scanned and the server behaves exactly as without this module.
Several packs can be enabled together. This is separate from the edition seam
(``neptune_memory.plugins``), which allows exactly one companion.

A pack only adds. It cannot redefine a core prefix, change the domain or range
of a core edge, replace a core tool or reuse another pack's names: each of
those refuses the start with a clear error. Installing a pack trusts its
Python code.
"""
from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from importlib import metadata
import os
import re
from typing import Any, Callable, Optional

ENTRY_POINT_GROUP = "neptune_memory.packs"
ENABLE_ENV = "NEPTUNE_MEMORY_PACKS"
CONTRACT_VERSION = 1
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_TERM_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_ID_PREFIX_RE = re.compile(r"^[A-Z]{2,4}-$")
_PATH_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
MAX_INSTRUCTION_BYTES = 8192


class PackError(RuntimeError):
    """A pack cannot be loaded or applied. Raised before the server serves tools."""


@dataclass(frozen=True)
class Vocabulary:
    """What a pack adds to the server's vocabulary.

    prefixes: JSON-LD prefix -> namespace IRI (ending in ``#`` or ``/``).
    edges: context term -> (edge IRI, domain, range). Domain and range are
        sets of type IRIs, or None for "any node".
    id_prefixes: local-name prefix -> IRI path segment, e.g. ``{"CA-": "code-anchor"}``.
    """
    prefixes: dict = field(default_factory=dict)
    edges: dict = field(default_factory=dict)
    id_prefixes: dict = field(default_factory=dict)


class Pack(ABC):
    """Base class of a pack. Override what the pack needs; every method has a default."""

    name: str = ""
    summary: str = ""
    contract_version: int = 0

    def vocabulary(self) -> Vocabulary:
        return Vocabulary()

    def tools(self, api: "PackAPI") -> list[Callable]:
        """Functions to expose as MCP tools. Each returns a JSON string."""
        return []

    def instructions(self) -> str:
        """Text appended to the server's agent instructions when the pack is enabled."""
        return ""

    def install_steps(self) -> list[dict]:
        """Steps a person runs outside the server: ``{"title", "command", "why"}``."""
        return []

    def doctor(self) -> list[str]:
        """Problems with the pack's environment (empty when healthy)."""
        return []


class PackAPI:
    """The supported surface of the server for packs.

    Packs call these instead of importing private functions, so a change inside
    the server does not break them. Graph functions are resolved at call time.
    """

    def store(self, doc: dict, *, validate: bool = True, embed: bool = False) -> dict:
        from neptune_memory import graph
        return graph._store_jsonld(doc, validate=validate, embed=embed)

    def link(self, source: str, edge_iri: str, target: str) -> None:
        from neptune_memory import graph
        graph._store_edge(self.resolve(source), edge_iri, self.resolve(target))

    def read(self, cypher: str, params: Optional[dict] = None) -> list[dict]:
        from neptune_memory import graph
        return graph._query_read(cypher, params or {})

    def write(self, cypher: str, params: Optional[dict] = None) -> list[dict]:
        from neptune_memory import graph
        return graph._query_write(cypher, params or {})

    def resolve(self, ref: str) -> str:
        from neptune_memory import graph
        return graph._resolve_id(ref)

    def new_iri(self, path: str, id_prefix: str) -> str:
        from neptune_memory import graph
        return graph._iri(path, graph._id(id_prefix))

    def now(self) -> str:
        from neptune_memory import graph
        return graph._now()

    def error(self, message: str) -> Exception:
        from neptune_memory import graph
        return graph.GraphError(message)


def enabled_names(environ: Any = None) -> list[str]:
    raw = (os.environ if environ is None else environ).get(ENABLE_ENV, "")
    names = [n.strip() for n in raw.split(",") if n.strip()]
    for n in names:
        if not _NAME_RE.fullmatch(n):
            raise PackError(f"{ENABLE_ENV} has an invalid pack name: {n!r}")
    if len(set(names)) != len(names):
        raise PackError(f"{ENABLE_ENV} names a pack twice")
    return names


def installed() -> dict:
    """Entry points by pack name. Nothing is imported."""
    found: dict = {}
    for entry in metadata.entry_points(group=ENTRY_POINT_GROUP):
        if not _NAME_RE.fullmatch(entry.name):
            raise PackError("A pack has an invalid entry-point name")
        if entry.name in found:
            raise PackError(f"Duplicate pack: {entry.name}")
        found[entry.name] = entry
    return found


def load(names: Optional[list[str]] = None) -> list[Pack]:
    """Load the enabled packs. Only the named packs are imported."""
    names = enabled_names() if names is None else names
    if not names:
        return []
    found = installed()
    packs = []
    for name in names:
        entry = found.get(name)
        if entry is None:
            raise PackError(f"Pack {name!r} is enabled but not installed "
                            f"(installed: {', '.join(sorted(found)) or 'none'})")
        cls = entry.load()
        if not isinstance(cls, type) or not issubclass(cls, Pack):
            raise PackError(f"Pack {name!r} does not subclass neptune_memory.packs.Pack")
        if cls.__dict__.get("contract_version") != CONTRACT_VERSION:
            raise PackError(f"Pack {name!r} does not implement pack contract v{CONTRACT_VERSION}")
        pack = cls()
        if pack.name != name:
            raise PackError(f"Pack {name!r} declares the name {pack.name!r}")
        packs.append(pack)
    return packs


def version_of(name: str) -> Optional[str]:
    """Version of the distribution that provides the pack, or None when unknown."""
    try:
        dist = getattr(installed().get(name), "dist", None)
        return str(dist.version) if dist is not None else None
    except Exception:  # noqa: BLE001 - a version is information, never a reason to fail
        return None


def _check_type_set(where: str, value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, (set, frozenset)) or not value or not all(
            isinstance(t, str) and t.startswith("http") for t in value):
        raise PackError(f"{where} must be None or a set of type IRIs")
    return frozenset(value)


def vocabulary_plan(packs: list[Pack], context: dict, edge_schema: dict, id_prefixes: dict) -> dict:
    """Check every pack's vocabulary against the core and each other.

    Returns ``{"context": {...}, "edges": {...}, "id_prefixes": {...}}``: the
    additions only. Raises PackError on any clash, before anything is changed.
    """
    add_ctx: dict = {}
    add_edges: dict = {}
    add_ids: dict = {}
    for pack in packs:
        vocab = pack.vocabulary()
        if not isinstance(vocab, Vocabulary):
            raise PackError(f"Pack {pack.name!r}: vocabulary() must return a Vocabulary")
        for prefix, iri in vocab.prefixes.items():
            if not _TERM_RE.fullmatch(str(prefix)) or not isinstance(iri, str) \
                    or not iri.startswith("http") or iri[-1] not in "#/":
                raise PackError(f"Pack {pack.name!r}: invalid prefix {prefix!r}")
            known = context.get(prefix, add_ctx.get(prefix))
            if known is not None and known != iri:
                raise PackError(f"Pack {pack.name!r}: prefix {prefix!r} is already defined differently")
            if known is None:
                add_ctx[prefix] = iri
        for term, spec in vocab.edges.items():
            if not _TERM_RE.fullmatch(str(term)) or not isinstance(spec, tuple) or len(spec) != 3:
                raise PackError(f"Pack {pack.name!r}: invalid edge {term!r}")
            iri, domain, range_ = spec
            if not isinstance(iri, str) or not iri.startswith("http"):
                raise PackError(f"Pack {pack.name!r}: edge {term!r} needs a full IRI")
            if term in context or term in add_ctx:
                raise PackError(f"Pack {pack.name!r}: term {term!r} is already defined")
            if iri in edge_schema or iri in add_edges:
                raise PackError(f"Pack {pack.name!r}: edge {iri} is already defined; a pack cannot change it")
            add_ctx[term] = {"@id": iri, "@type": "@id"}
            add_edges[iri] = (_check_type_set(f"Pack {pack.name!r}: domain of {term}", domain),
                              _check_type_set(f"Pack {pack.name!r}: range of {term}", range_))
        for id_prefix, path in vocab.id_prefixes.items():
            if not _ID_PREFIX_RE.fullmatch(str(id_prefix)) or not _PATH_RE.fullmatch(str(path)):
                raise PackError(f"Pack {pack.name!r}: invalid identifier prefix {id_prefix!r}")
            taken = set(id_prefixes) | set(add_ids)
            if any(p.startswith(id_prefix) or id_prefix.startswith(p) for p in taken):
                raise PackError(f"Pack {pack.name!r}: identifier prefix {id_prefix!r} is already in use")
            if path in set(id_prefixes.values()) | set(add_ids.values()):
                raise PackError(f"Pack {pack.name!r}: identifier path {path!r} is already in use")
            add_ids[id_prefix] = path
    return {"context": add_ctx, "edges": add_edges, "id_prefixes": add_ids}


def instructions_text(packs: list[Pack]) -> str:
    parts = []
    for pack in packs:
        text = pack.instructions()
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_INSTRUCTION_BYTES:
            raise PackError(f"Pack {pack.name!r}: instructions must be text of at most {MAX_INSTRUCTION_BYTES} bytes")
        if text.strip():
            parts.append(f"## Pack: {pack.name}\n\n{text.strip()}")
    return "\n\n".join(parts)


def apply(packs: list[Pack], *, register_tool: Callable[[Callable], None], tool_names: set,
          api: Optional[PackAPI] = None) -> dict:
    """Add the packs' vocabulary and tools to this process.

    register_tool: called once per pack tool (the server wraps and registers it).
    tool_names: names of the tools that exist already.
    Returns ``{"packs": [...], "tools": [...], "instructions": str, "loaded": [...]}``;
    ``loaded`` has one ``{"name", "version", "tools"}`` row per pack.
    Everything is checked first; nothing is changed if any pack is refused.
    """
    if not packs:
        return {"packs": [], "tools": [], "instructions": "", "loaded": []}
    from neptune_memory import graph
    import neptune_memory.ia_schema as schema
    plan = vocabulary_plan(packs, graph._JSONLD_CONTEXT, schema.EDGE_SCHEMA, graph._LOCAL_PREFIX_MAP)
    api = api or PackAPI()
    functions = []
    by_pack: dict = {}
    seen = set(tool_names)
    for pack in packs:
        by_pack[pack.name] = []
        for fn in pack.tools(api):
            name = getattr(fn, "__name__", "")
            if not callable(fn) or not re.fullmatch(r"[A-Z][A-Za-z0-9]{2,48}", name):
                raise PackError(f"Pack {pack.name!r}: a tool needs a CamelCase function name")
            if name in seen:
                raise PackError(f"Pack {pack.name!r}: tool {name} already exists")
            if not (fn.__doc__ or "").strip():
                raise PackError(f"Pack {pack.name!r}: tool {name} needs a docstring")
            seen.add(name)
            functions.append(fn)
            by_pack[pack.name].append(name)
    text = instructions_text(packs)
    # All checks passed: change the process.
    graph._JSONLD_CONTEXT.update(plan["context"])
    graph._COMPACT_PROPS.clear()
    graph._COMPACT_NS.clear()
    schema.EDGE_SCHEMA.update(plan["edges"])
    schema.KNOWN_EDGES = frozenset(schema.EDGE_SCHEMA)
    graph._LOCAL_PREFIX_MAP.update(plan["id_prefixes"])
    for fn in functions:
        register_tool(fn)
    return {"packs": [p.name for p in packs], "tools": [f.__name__ for f in functions], "instructions": text,
            "loaded": [{"name": p.name, "version": version_of(p.name), "tools": by_pack[p.name]} for p in packs]}


def report() -> list[dict]:
    """What is installed and enabled, with each enabled pack's steps and problems."""
    names = enabled_names()
    rows = []
    found = installed()
    loaded = {p.name: p for p in load(names)}
    for name in sorted(set(found) | set(names)):
        pack = loaded.get(name)
        rows.append({"name": name, "installed": name in found, "enabled": name in names,
                     "summary": pack.summary if pack else "",
                     "install_steps": pack.install_steps() if pack else [],
                     "problems": pack.doctor() if pack else []})
    return rows


def main(argv=None) -> int:
    import json
    import sys
    try:
        print(json.dumps(report(), indent=1))
    except PackError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Run the importable module, not this __main__ copy: packs subclass neptune_memory.packs.Pack.
    from neptune_memory.packs import main as _main
    raise SystemExit(_main())
