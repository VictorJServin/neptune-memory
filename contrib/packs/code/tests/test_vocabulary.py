"""The published vocabulary and shapes: equal to what the code uses, and satisfied by what the tools store."""
import json
import os

import pytest

import neptune_memory_pack_code as pack
from neptune_memory_pack_code import store, vocab as V

rdflib = pytest.importorskip("rdflib")
pyshacl = pytest.importorskip("pyshacl")
from rdflib import Graph, Literal, URIRef  # noqa: E402
from rdflib.namespace import RDF, RDFS, SH, SKOS  # noqa: E402

HERE = os.path.dirname(pack.__file__)
SWHID = "swh:1:cnt:" + "a" * 40 + ";origin=https://example.org/r.git;anchor=swh:1:rev:" + "b" * 40 + ";path=/app/fmt.py;lines=3-9"
D1, D2 = "u" + "A" * 46, "u" + "B" * 46


@pytest.fixture(scope="module")
def vocabulary():
    return Graph().parse(os.path.join(HERE, "code-links.ttl"), format="turtle")


@pytest.fixture(scope="module")
def shapes():
    return Graph().parse(os.path.join(HERE, "code-links.shacl.ttl"), format="turtle")


def as_rdf(api):
    """The stand-in graph as RDF: labels are types, IRI-named properties are literals, edges are links."""
    g = Graph()
    for node in api.nodes.values():
        for label in node["_labels"]:
            if label.startswith("http"):
                g.add((URIRef(node["id"]), RDF.type, URIRef(label)))
        for key, value in node.items():
            if key.startswith("http"):
                obj = URIRef(value) if key == V.ANCHOR_STATE else Literal(value)
                g.add((URIRef(node["id"]), URIRef(key), obj))
    for s, p, o in api.edges:
        g.add((URIRef(s), URIRef(p), URIRef(o)))
    return g


def check(api, shapes):
    ok, _, text = pyshacl.validate(as_rdf(api), shacl_graph=shapes, advanced=False)
    return ok, text


def linked(api):
    api.tools["CodebaseRegister"](name="demo", repository="https://example.org/r.git", scope_id="S-1")
    out = api.tools["CodeLink"](record="D-1", relation="constrains", codebase="demo", symbol="app_fmt_day",
                                swhid=SWHID, digest=D1, shape_digest=D2)
    return json.loads(out)["anchor"]


def test_local_terms_and_states_are_defined_in_the_vocabulary(vocabulary):
    for term in (V.SYMBOL, V.SHAPE_DIGEST, V.BRANCH, V.ANCHOR_STATE):
        assert (URIRef(term), RDFS.comment, None) in vocabulary, term
    scheme = URIRef(V.MEMORY + "AnchorState")
    states = {str(s) for s in vocabulary.subjects(SKOS.inScheme, scheme)}
    assert states == set(V.STATES.values())


def test_shapes_use_the_same_terms_as_the_code(shapes):
    paths = {str(o) for o in shapes.objects(None, SH.path) if isinstance(o, URIRef)}
    inverse = {str(o) for o in shapes.objects(None, SH.inversePath)}
    assert paths == {V.NAME, V.CODE_REPOSITORY, V.BRANCH, V.IS_PART_OF, V.HAS_SOURCE, V.IDENTIFIER, V.SYMBOL,
                     V.DIGEST, V.SHAPE_DIGEST, V.ANCHOR_STATE, V.SOURCE_DATE}
    assert inverse == set(V.RELATIONS.values())
    allowed = {str(m) for lst in shapes.objects(None, SH["in"]) for m in rdflib.collection.Collection(shapes, lst)}
    assert allowed == set(V.STATES.values())
    assert {str(c) for c in shapes.objects(None, SH["class"])} == {V.CODEBASE, V.ANCHOR}


def test_shapes_and_tools_apply_the_same_patterns(shapes):
    def pattern(path):
        (node,) = [s for s in shapes.subjects(SH.path, URIRef(path)) if (s, SH.pattern, None) in shapes]
        return str(shapes.value(node, SH.pattern))
    assert pattern(V.NAME) == store._NAME.pattern
    assert pattern(V.CODE_REPOSITORY) == store._REPOSITORY.pattern
    assert pattern(V.BRANCH) == store._BRANCH.pattern
    assert pattern(V.IDENTIFIER) == store._SWHID.pattern
    assert pattern(V.SYMBOL) == store._SYMBOL.pattern
    assert pattern(V.DIGEST) == store._DIGEST.pattern == pattern(V.SHAPE_DIGEST)


def test_what_the_tools_store_fits_the_shapes(api, shapes):
    anchor = linked(api)
    api.tools["CodeLink"](record="CN-1", relation="validatedBy", codebase="demo", symbol="app_fmt_day",
                          swhid=SWHID, digest=D1, shape_digest=D2)
    api.tools["CodeAnchorsUpdate"](updates=json.dumps([{"anchor": anchor, "state": "changed"}]))
    ok, text = check(api, shapes)
    assert ok, text


@pytest.mark.parametrize("break_it, message", [
    (lambda api, a: api.nodes[a].__setitem__("https://schema.org/text", "def day(): ..."), "Closed"),
    (lambda api, a: api.nodes[a].__setitem__(V.IDENTIFIER, "app/fmt.py:3"), "SWHID"),
    (lambda api, a: api.nodes[a].__setitem__(V.ANCHOR_STATE, V.MEMORY + "anchorMaybe"), "exactly one state"),
    (lambda api, a: api.nodes[a].pop(V.DIGEST), "digest of the code"),
    (lambda api, a: api.edges.__delitem__(next(i for i, e in enumerate(api.edges) if e[1] == V.CONSTRAINS)),
     "linked from at least one record"),
    (lambda api, a: api.edges.__delitem__(next(i for i, e in enumerate(api.edges) if e[1] == V.HAS_SOURCE)),
     "one codebase"),
])
def test_an_invalid_link_is_refused_by_the_shapes(api, shapes, break_it, message):
    anchor = linked(api)
    break_it(api, anchor)
    ok, text = check(api, shapes)
    assert not ok and message in text, text


def test_a_link_made_by_another_tool_can_be_valid(shapes):
    """Nothing in the shapes depends on Graphify or on this pack's indexer."""
    data = Graph().parse(format="turtle", data=f"""
        @prefix memory: <{V.MEMORY}> . @prefix oa: <{V.OA}> . @prefix schema: <{V.SCHEMA}> .
        @prefix dcterms: <{V.DCTERMS}> . @prefix sec: <{V.SEC}> . @prefix oslc_rm: <{V.OSLC_RM}> .
        <urn:cb> a schema:SoftwareSourceCode ; schema:name "other" ; schema:codeRepository "https://example.org/o.git" ;
            memory:branch "main" ; dcterms:isPartOf <urn:scope> .
        <urn:a> a oa:SpecificResource ; oa:hasSource <urn:cb> ; dcterms:identifier "{SWHID}" ;
            memory:symbol "lsif:pkg/mod#Thing.method" ; sec:digestMultibase "{D1}" ; memory:shapeDigest "{D2}" ;
            memory:anchorState memory:anchorUnchanged ; oa:sourceDate "2026-12-23T00:00:00Z" .
        <urn:decision> oslc_rm:constrains <urn:a> .""")
    ok, _, text = pyshacl.validate(data, shacl_graph=shapes, advanced=False)
    assert ok, text
