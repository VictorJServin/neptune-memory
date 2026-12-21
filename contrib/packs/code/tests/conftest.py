import copy
import re

import pytest

from neptune_memory import graph, packs
import neptune_memory.ia_schema as schema
from neptune_memory_pack_code import CodePack, vocab as V


class FakeAPI:
    """A stand-in for the server: a dict of nodes and a list of edges. It understands the pack's queries only."""

    def __init__(self):
        self.nodes, self.edges, self.n = {}, [], 0
        self.add("https://g/scope/S-1", "scope")
        for rid in ("decision/D-1", "constraint/CN-1"):
            self.add("https://g/" + rid, "record")

    def add(self, node_id, label, **props):
        self.nodes[node_id] = dict(props, id=node_id, _labels={label})

    def resolve(self, ref):
        if ref.startswith("http"):
            return ref
        local = ref.rsplit("/", 1)[-1]
        for prefix, path in graph._LOCAL_PREFIX_MAP.items():
            if local.startswith(prefix):
                return f"https://g/{path}/{local}"
        raise AssertionError(ref)

    def new_iri(self, path, prefix):
        self.n += 1
        return f"https://g/{path}/{prefix}{self.n:08x}"

    def now(self):
        self.n += 1
        return f"2026-12-21T00:00:{self.n % 60:02d}.000Z"

    def error(self, message):
        return graph.GraphError(message)

    def store(self, doc, *, validate=True, embed=False):
        assert embed is False, "anchors and codebases must not be embedded"
        ctx = graph._JSONLD_CONTEXT
        node = {"id": doc["@id"], "_labels": {graph._expand_term(doc["@type"], ctx)}}
        for key, value in doc.items():
            if key.startswith("@"):
                continue
            iri = graph._expand_term(key, ctx)
            if graph._is_ref_prop(key, ctx) or graph._is_ref_prop(iri, ctx):
                for target in value if isinstance(value, list) else [value]:
                    assert target in self.nodes, target
                    self.edges.append((doc["@id"], iri, target))
            else:
                node[iri] = value
        self.nodes[doc["@id"]] = node
        return {"id": doc["@id"]}

    def link(self, source, edge_iri, target):
        source, target = self.resolve(source), self.resolve(target)
        if source not in self.nodes:
            raise graph.GraphError(f"Source node not found: {source}")
        assert edge_iri in schema.KNOWN_EDGES
        if (source, edge_iri, target) not in self.edges:
            self.edges.append((source, edge_iri, target))

    def _labelled(self, label):
        return [n for n in self.nodes.values() if label in n["_labels"]]

    def read(self, cypher, params=None):
        p = params or {}
        if "RETURN s.id" in cypher:
            return [{"id": t} for s, e, t in self.edges if s == p["c"] and e == V.IS_PART_OF]
        if "OPTIONAL MATCH" in cypher:
            rows = []
            for a in self._labelled(V.ANCHOR):
                cb = next(t for s, e, t in self.edges if s == a["id"] and e == V.HAS_SOURCE)
                if ("c" in p and cb != p["c"]) or ("s" in p and a[V.SYMBOL] != p["s"]) or ("st" in p and a[V.ANCHOR_STATE] != p["st"]):
                    continue
                links = [{"record": s, "relation": e} for s, e, t in self.edges if t == a["id"] and e in p["rels"]]
                rows.append(dict(id=a["id"], codebase=self.nodes[cb][V.NAME], symbol=a[V.SYMBOL], swhid=a[V.IDENTIFIER],
                                 digest=a[V.DIGEST], shape_digest=a[V.SHAPE_DIGEST], state=a[V.ANCHOR_STATE],
                                 checked=a[V.SOURCE_DATE], links=links or [{"record": None, "relation": None}]))
            return rows
        if "RETURN a.id" in cypher:
            return [{"id": a["id"]} for a in self._labelled(V.ANCHOR)
                    if a[V.SYMBOL] == p["s"] and (a["id"], V.HAS_SOURCE, p["c"]) in self.edges]
        cbs = self._labelled(V.CODEBASE)
        hits = [c for c in cbs if c[V.NAME] == p["n"]] if "n" in p else [c for c in cbs if c["id"] == p["id"]]
        return [{"id": c["id"], "name": c[V.NAME]} for c in hits]

    def write(self, cypher, params=None):
        node = self.nodes.get(params["id"])
        if not node or V.ANCHOR not in node["_labels"]:
            return []
        for iri, name in re.findall(r"a\.`([^`]+)` = \$(p\d+)", cypher):
            node[iri] = params[name]
        return [{"id": node["id"]}]


@pytest.fixture
def api(monkeypatch):
    """The pack applied to private copies of the core tables, with a stand-in graph."""
    monkeypatch.setattr(graph, "_JSONLD_CONTEXT", copy.deepcopy(graph._JSONLD_CONTEXT))
    monkeypatch.setattr(graph, "_LOCAL_PREFIX_MAP", dict(graph._LOCAL_PREFIX_MAP))
    monkeypatch.setattr(graph, "_COMPACT_PROPS", {})
    monkeypatch.setattr(graph, "_COMPACT_NS", [])
    monkeypatch.setattr(schema, "EDGE_SCHEMA", dict(schema.EDGE_SCHEMA))
    monkeypatch.setattr(schema, "KNOWN_EDGES", schema.KNOWN_EDGES)
    fake = FakeAPI()
    tools = []
    packs.apply([CodePack()], register_tool=tools.append, tool_names=set(), api=fake)
    fake.tools = {t.__name__: t for t in tools}
    return fake
