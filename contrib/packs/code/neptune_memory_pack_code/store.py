"""The pack's MCP tools: store and return codebases and code anchors. No code is read here."""
import json
import re

from . import vocab as V

_SWHID = re.compile(r"^swh:1:cnt:[0-9a-f]{40}(;[a-z]+=[^;]+)*$")
_DIGEST = re.compile(r"^u[A-Za-z0-9_-]{20,120}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SYMBOL = re.compile(r"^\S{1,300}$")
_BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
_REPOSITORY = re.compile(r"^(https?|ssh|git|file)://\S{1,400}$|^git@\S{1,400}$")
# The same rules are published in code-links.shacl.ttl; tests/test_vocabulary.py keeps the two equal.
_RELATION_OF = {iri: name for name, iri in V.RELATIONS.items()}


def _state(api, state):
    if state not in V.STATES:
        raise api.error(f"Unknown state {state!r}; use one of {', '.join(V.STATES)}")
    return V.STATES[state]


def _check(api, **values):
    for what, (value, pattern) in values.items():
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise api.error(f"Invalid {what}")


def make_tools(api):
    def _codebase(ref):
        """A codebase by id or by name."""
        if _NAME.fullmatch(ref) and not ref.startswith("CB-"):
            rows = api.read(f"MATCH (c:`{V.CODEBASE}`) WHERE c.`{V.NAME}` = $n RETURN c.id AS id, c.`{V.NAME}` AS name",
                            {"n": ref})
        else:
            rows = api.read(f"MATCH (c:`{V.CODEBASE}` {{id: $id}}) RETURN c.id AS id, c.`{V.NAME}` AS name",
                            {"id": api.resolve(ref)})
        if len(rows) != 1:
            raise api.error(f"Codebase not found: {ref}")
        return rows[0]

    def CodebaseRegister(name: str, repository: str, scope_id: str, branch: str = "main") -> str:
        """Register a codebase so memory records can be linked to its code (idempotent by name).

        Args:
            name: Short unique name, used as the codebase key by nm-code (e.g. "hwpo").
            repository: URL of the repository (stored as schema:codeRepository).
            scope_id: Project scope the codebase belongs to.
            branch: The tracked branch. Links are checked against it; other branches are compared locally.
        """
        _check(api, name=(name, _NAME), branch=(branch, _BRANCH),
               repository=(repository, _REPOSITORY))
        rows = api.read(f"MATCH (c:`{V.CODEBASE}`) WHERE c.`{V.NAME}` = $n RETURN c.id AS id", {"n": name})
        if rows:
            return json.dumps({"id": rows[0]["id"], "name": name, "created": False})
        doc = {"@id": api.new_iri("codebase", "CB-"), "@type": "schema:SoftwareSourceCode", "schema:name": name,
               "schema:codeRepository": repository, "memory:branch": branch, "scope": api.resolve(scope_id)}
        api.store(doc, embed=False)
        return json.dumps({"id": doc["@id"], "name": name, "created": True})

    def CodeLink(record: str, relation: str, codebase: str, symbol: str, swhid: str, digest: str,
                 shape_digest: str, state: str = "unchanged") -> str:
        """Link a memory record to a piece of code. `nm-code anchor` prints the arguments.

        One anchor exists per symbol per codebase; several records can link to it.

        Args:
            record: Id of the decision, constraint, procedure, resource or other record.
            relation: constrains (the record governs this code), implementedBy, validatedBy (a test), or mentions.
            codebase: Codebase id or name.
            symbol: Identifier of the code element in the codebase's code graph.
            swhid: Software Heritage identifier of the file, with anchor (commit), path and lines qualifiers.
            digest: Multibase SHA-256 of the code.
            shape_digest: Multibase SHA-256 of the code with its declared name masked.
            state: unchanged, or pending when linked on a branch that is not tracked.
        """
        if relation not in V.RELATIONS:
            raise api.error(f"Unknown relation {relation!r}; use one of {', '.join(V.RELATIONS)}")
        if state not in ("unchanged", "pending"):
            raise api.error("A new link is unchanged or pending")
        _check(api, swhid=(swhid, _SWHID), digest=(digest, _DIGEST), shape_digest=(shape_digest, _DIGEST),
               symbol=(symbol, _SYMBOL))
        cb = _codebase(codebase)
        rows = api.read(f"MATCH (a:`{V.ANCHOR}`)-[:`{V.HAS_SOURCE}`]->(c {{id: $c}}) WHERE a.`{V.SYMBOL}` = $s "
                        "RETURN a.id AS id", {"c": cb["id"], "s": symbol})
        created = not rows
        if rows:
            anchor = rows[0]["id"]
        else:
            scopes = [r["id"] for r in api.read(
                f"MATCH (c {{id: $c}})-[:`{V.IS_PART_OF}`]->(s) RETURN s.id AS id", {"c": cb["id"]})]
            anchor = api.new_iri("code-anchor", "CA-")
            api.store({"@id": anchor, "@type": "oa:SpecificResource", "hasSource": cb["id"],
                       "dcterms:identifier": swhid, "memory:symbol": symbol, "sec:digestMultibase": digest,
                       "memory:shapeDigest": shape_digest, "memory:anchorState": _state(api, state),
                       "oa:sourceDate": api.now(), **({"scope": scopes} if scopes else {})}, embed=False)
        api.link(record, V.RELATIONS[relation], anchor)
        return json.dumps({"anchor": anchor, "record": api.resolve(record), "relation": relation,
                           "anchor_created": created})

    def CodeLinks(codebase: str = "", record: str = "", symbol: str = "", state: str = "") -> str:
        """List code anchors with the records linked to them. Filters combine; all are optional.

        Args:
            codebase: Codebase id or name.
            record: Only anchors linked from this record.
            symbol: Only the anchor of this symbol.
            state: Only anchors in this state (unchanged, lineMoved, moved, changed, gone, pending).
        """
        where, params = [], {"rels": sorted(V.RELATIONS.values())}
        if codebase:
            where.append("c.id = $c")
            params["c"] = _codebase(codebase)["id"]
        if symbol:
            where.append(f"a.`{V.SYMBOL}` = $s")
            params["s"] = symbol
        if state:
            where.append(f"a.`{V.ANCHOR_STATE}` = $st")
            params["st"] = _state(api, state)
        rows = api.read(
            f"MATCH (a:`{V.ANCHOR}`)-[:`{V.HAS_SOURCE}`]->(c:`{V.CODEBASE}`) "
            + (f"WHERE {' AND '.join(where)} " if where else "")
            + "OPTIONAL MATCH (r)-[e]->(a) WHERE type(e) IN $rels "
            f"RETURN a.id AS id, c.`{V.NAME}` AS codebase, a.`{V.SYMBOL}` AS symbol, a.`{V.IDENTIFIER}` AS swhid, "
            f"a.`{V.DIGEST}` AS digest, a.`{V.SHAPE_DIGEST}` AS shape_digest, a.`{V.ANCHOR_STATE}` AS state, "
            f"a.`{V.SOURCE_DATE}` AS checked, collect({{record: r.id, relation: type(e)}}) AS links", params)
        want = api.resolve(record) if record else ""
        out = []
        for row in rows:
            links = [{"record": l["record"], "relation": _RELATION_OF.get(l["relation"], l["relation"])}
                     for l in row.pop("links") or [] if l.get("record")]
            if want and want not in {l["record"] for l in links}:
                continue
            out.append({**row, "state": V.STATE_OF.get(row["state"], row["state"]), "links": links})
        return json.dumps({"anchors": sorted(out, key=lambda a: (a["codebase"] or "", a["symbol"] or ""))})

    def CodeAnchorsUpdate(updates: str) -> str:
        """Record the result of checking anchors against the code. `nm-code check` prints the argument.

        Args:
            updates: JSON list of {"anchor", "state"} with optional "symbol", "swhid", "digest", "shape_digest".
                digest and shape_digest are only accepted with state unchanged: that is how a reviewed
                change is accepted. A changed anchor keeps the digest it was linked with.
        """
        try:
            items = json.loads(updates)
        except ValueError:
            raise api.error("updates must be JSON")
        if not isinstance(items, list) or len(items) > 2000:
            raise api.error("updates must be a list of at most 2000 items")
        plans = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("anchor"), str):
                raise api.error("Each update needs an anchor")
            props = {V.ANCHOR_STATE: _state(api, item.get("state")), V.SOURCE_DATE: api.now()}
            for key, iri, pattern in (("symbol", V.SYMBOL, _SYMBOL), ("swhid", V.IDENTIFIER, _SWHID),
                                      ("digest", V.DIGEST, _DIGEST), ("shape_digest", V.SHAPE_DIGEST, _DIGEST)):
                if key in item:
                    _check(api, **{key: (item[key], pattern)})
                    if key in ("digest", "shape_digest") and item["state"] != "unchanged":
                        raise api.error("A digest can only be replaced when the state is unchanged")
                    props[iri] = item[key]
            plans.append((api.resolve(item["anchor"]), props))
        updated = 0
        for anchor, props in plans:
            sets = ", ".join(f"a.`{iri}` = $p{i}" for i, iri in enumerate(props))
            rows = api.write(f"MATCH (a:`{V.ANCHOR}` {{id: $id}}) SET {sets} RETURN a.id AS id",
                             {"id": anchor, **{f"p{i}": v for i, v in enumerate(props.values())}})
            updated += len(rows)
        return json.dumps({"updated": updated, "not_found": len(plans) - updated})

    return [CodebaseRegister, CodeLink, CodeLinks, CodeAnchorsUpdate]
