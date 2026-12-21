"""The pack's server tools, against a stand-in graph."""
import json

import pytest

from neptune_memory import graph, packs
import neptune_memory.ia_schema as schema
from neptune_memory_pack_code import CodePack, vocab as V

SWHID = "swh:1:cnt:" + "a" * 40 + ";origin=https://example.org/r.git;anchor=swh:1:rev:" + "b" * 40 + ";path=/app/fmt.py;lines=3-9"
D1, D2 = "u" + "A" * 46, "u" + "B" * 46


def call(api, tool, **kw):
    return json.loads(api.tools[tool](**kw))


def link(api, **kw):
    args = dict(record="D-1", relation="constrains", codebase="demo", symbol="app_fmt_day", swhid=SWHID,
                digest=D1, shape_digest=D2)
    return call(api, "CodeLink", **{**args, **kw})


@pytest.fixture
def codebase(api):
    return call(api, "CodebaseRegister", name="demo", repository="https://example.org/r.git", scope_id="S-1")


def test_pack_applies_to_the_real_core_tables(api):
    assert graph._JSONLD_CONTEXT["oslc_rm"] == V.OSLC_RM and graph._JSONLD_CONTEXT["sec"] == V.SEC
    assert {V.CONSTRAINS, V.IMPLEMENTED_BY, V.VALIDATED_BY, V.MENTIONS, V.HAS_SOURCE} <= schema.KNOWN_EDGES
    assert graph._LOCAL_PREFIX_MAP["CA-"] == "code-anchor"
    assert sorted(api.tools) == ["CodeAnchorsUpdate", "CodeLink", "CodeLinks", "CodebaseRegister"]
    assert not CodePack().doctor() or all(isinstance(p, str) for p in CodePack().doctor())


def test_documents_pass_the_core_validator(api, codebase, monkeypatch):
    """What the tools store is valid for the server's own closed-world check."""
    link(api)
    monkeypatch.setattr(graph, "_query_read", lambda q, p=None: [{"labels": list(api.nodes[p["id"]]["_labels"])}]
                        if p["id"] in api.nodes else [])
    anchor = next(n for n in api.nodes.values() if V.ANCHOR in n["_labels"])
    doc = {"@id": anchor["id"], "@type": "oa:SpecificResource", "hasSource": codebase["id"],
           "dcterms:identifier": SWHID, "memory:symbol": "x", "sec:digestMultibase": D1, "memory:shapeDigest": D2,
           "memory:anchorState": V.STATES["unchanged"], "oa:sourceDate": "2026-12-21T00:00:00.000Z",
           "scope": ["https://g/scope/S-1"]}
    assert graph._validate_jsonld_doc(doc, graph._JSONLD_CONTEXT) == []
    cb = {"@id": codebase["id"], "@type": "schema:SoftwareSourceCode", "schema:name": "demo",
          "schema:codeRepository": "https://example.org/r.git", "memory:branch": "main", "scope": "https://g/scope/S-1"}
    assert graph._validate_jsonld_doc(cb, graph._JSONLD_CONTEXT) == []


def test_register_is_idempotent_and_scoped(api, codebase):
    again = call(api, "CodebaseRegister", name="demo", repository="https://example.org/other.git", scope_id="S-1")
    assert codebase["created"] and not again["created"] and again["id"] == codebase["id"]
    assert (codebase["id"], V.IS_PART_OF, "https://g/scope/S-1") in api.edges
    assert api.nodes[codebase["id"]][V.BRANCH] == "main"


def test_link_creates_one_anchor_per_symbol_and_holds_no_code(api, codebase):
    first = link(api)
    second = link(api, record="CN-1", relation="validatedBy")
    assert first["anchor_created"] and not second["anchor_created"] and first["anchor"] == second["anchor"]
    anchor = api.nodes[first["anchor"]]
    assert anchor[V.IDENTIFIER] == SWHID and anchor[V.DIGEST] == D1 and anchor[V.ANCHOR_STATE] == V.STATES["unchanged"]
    assert (first["anchor"], V.IS_PART_OF, "https://g/scope/S-1") in api.edges
    assert not any("def " in str(v) for v in anchor.values())
    got = call(api, "CodeLinks", codebase="demo")["anchors"]
    assert len(got) == 1 and got[0]["state"] == "unchanged"
    assert {(l["record"].rsplit("/", 1)[-1], l["relation"]) for l in got[0]["links"]} == {("D-1", "constrains"), ("CN-1", "validatedBy")}


def test_links_filters(api, codebase):
    link(api)
    link(api, record="CN-1", symbol="app_fmt_week")
    assert len(call(api, "CodeLinks")["anchors"]) == 2
    assert [a["symbol"] for a in call(api, "CodeLinks", record="CN-1")["anchors"]] == ["app_fmt_week"]
    assert [a["symbol"] for a in call(api, "CodeLinks", symbol="app_fmt_day")["anchors"]] == ["app_fmt_day"]
    assert call(api, "CodeLinks", state="changed")["anchors"] == []


@pytest.mark.parametrize("bad", [
    dict(relation="blocks"), dict(swhid="swh:1:cnt:short"), dict(swhid="https://example.org/x"),
    dict(digest="sha1:abc"), dict(shape_digest=""), dict(symbol="has space"), dict(state="changed"),
    dict(codebase="nope"), dict(record="D-404"),
])
def test_link_refuses_bad_input(api, codebase, bad):
    with pytest.raises(graph.GraphError):
        link(api, **bad)


def test_update_records_state_and_keeps_the_linked_digest_when_changed(api, codebase):
    anchor = link(api)["anchor"]
    out = call(api, "CodeAnchorsUpdate", updates=json.dumps([{"anchor": anchor, "state": "changed"},
                                                             {"anchor": "CA-ffffffff", "state": "gone"}]))
    assert out == {"updated": 1, "not_found": 1}
    assert api.nodes[anchor][V.ANCHOR_STATE] == V.STATES["changed"] and api.nodes[anchor][V.DIGEST] == D1
    with pytest.raises(graph.GraphError):   # a changed anchor cannot silently take the new code's digest
        call(api, "CodeAnchorsUpdate", updates=json.dumps([{"anchor": anchor, "state": "changed", "digest": D2}]))
    moved = SWHID.replace("lines=3-9", "lines=10-16")
    call(api, "CodeAnchorsUpdate", updates=json.dumps([{"anchor": anchor, "state": "moved", "symbol": "app_fmt_day2", "swhid": moved}]))
    assert api.nodes[anchor][V.SYMBOL] == "app_fmt_day2" and api.nodes[anchor][V.IDENTIFIER] == moved
    call(api, "CodeAnchorsUpdate", updates=json.dumps([{"anchor": anchor, "state": "unchanged", "digest": D2, "shape_digest": D1}]))
    assert api.nodes[anchor][V.DIGEST] == D2


@pytest.mark.parametrize("updates", ["not json", "{}", json.dumps([{"state": "gone"}]),
                                     json.dumps([{"anchor": "CA-1", "state": "weird"}])])
def test_update_refuses_bad_input_before_writing(api, codebase, updates):
    anchor = link(api)["anchor"]
    with pytest.raises(graph.GraphError):
        call(api, "CodeAnchorsUpdate", updates=updates)
    assert api.nodes[anchor][V.ANCHOR_STATE] == V.STATES["unchanged"]


def test_pack_is_found_by_its_entry_point(monkeypatch):
    monkeypatch.setenv(packs.ENABLE_ENV, "code")
    loaded = packs.load()
    assert [p.name for p in loaded] == ["code"] and len(loaded[0].install_steps()) == 3
