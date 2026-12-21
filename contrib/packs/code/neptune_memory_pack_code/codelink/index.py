"""Build the per-node hash index for one codebase from its graphify output."""
import base64
import collections
import hashlib
import json
import os
import re

from . import extent

SCHEMA = 2
OUT_DIR = "graphify-out"
INDEX_NAME = "codelink.json"


_IMPORT = re.compile(r"(@\w+\s+)?(import|from|using|#include|require|use)\b")


def _h(text):
    """SHA-256 of the text as a multibase (base64url, no padding) multihash: the form sec:digestMultibase takes."""
    digest = hashlib.sha256(text.encode("utf-8", "replace")).digest()
    return "u" + base64.urlsafe_b64encode(b"\x12\x20" + digest).decode("ascii").rstrip("=")


def _norm(lines):
    return "\n".join(" ".join(x.split()) for x in lines if x.strip())


def _name(label):
    """The identifier a graphify label declares: '.day()' -> 'day', 'Fmt' -> 'Fmt'."""
    m = re.search(r"[^\W\d]\w*", label.strip(".()"), re.UNICODE)
    return m.group(0) if m else ""


def load_graph(repo):
    path = os.path.join(repo, OUT_DIR, "graph.json")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"no graphify graph at {path}: run `graphify update {repo}` first")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def file_hashes(repo):
    """graphify's own per-file content hashes, so unchanged files are never opened."""
    path = os.path.join(repo, OUT_DIR, "manifest.json")
    try:
        with open(path, encoding="utf-8") as f:
            return {k: v.get("ast_hash", "") for k, v in json.load(f).items() if isinstance(v, dict)}
    except (OSError, ValueError):
        return {}


def build_hash(graph, files):
    """One value for the whole build: the commit plus every file hash, so uncommitted edits count."""
    body = (graph.get("built_at_commit") or "") + "".join(f"{k}={v};" for k, v in sorted(files.items()))
    return _h(body)


def _code_nodes(graph):
    by_file = collections.defaultdict(list)
    for n in graph["nodes"]:
        loc = str(n.get("source_location") or "")
        if n.get("file_type") == "code" and loc[:1] == "L" and loc[1:].isdigit() and n.get("source_file"):
            by_file[n["source_file"]].append((int(loc[1:]), n["id"], n.get("label") or ""))
    return by_file


def index_file(repo, rel, items, file_hash):
    """Hash every node of one file. Returns {id: record}."""
    try:
        with open(os.path.join(repo, rel), "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    lines = raw.decode("utf-8", "replace").splitlines()
    parser = extent.parser_for(os.path.splitext(rel)[1].lower())
    exact = extent.row_extents(parser, raw) if parser else {}
    starts = sorted({i[0] for i in items})
    out = {}
    for line, nid, label in sorted(items):
        if line < 1 or line > max(len(lines), 1):
            continue
        whole_file = label == os.path.basename(rel)
        if whole_file:
            end, kind = len(lines), "file"
        elif line in exact:
            end, kind = exact[line], "exact"
        else:
            end, kind = next((s for s in starts if s > line), len(lines) + 1) - 1, "approx"
        text = _norm(lines[line - 1:end])
        name = _name(label)
        if kind != "file" and _IMPORT.match(text):
            continue                      # an imported module is not code of this file; graphify shares one node for it
        # mask only the declared name (its first occurrence), so a rename is followed but callers named alike are not
        shape = re.sub(rf"\b{re.escape(name)}\b", "\x00", text, count=1) if name and kind != "file" else text
        out[nid] = dict(file=rel, line=line, end_line=end, label=label, extent=kind,
                        code=file_hash or _h(text) if kind == "file" else _h(text), shape=_h(shape))
    return out


def build(repo, key, previous=None):
    """Index a codebase. With a previous index, nodes of files whose hash is unchanged are carried over."""
    graph = load_graph(repo)
    files = file_hashes(repo)
    by_file = _code_nodes(graph)
    prev_nodes, prev_files = (previous or {}).get("nodes", {}), (previous or {}).get("files", {})
    prev_by_file = collections.defaultdict(dict)
    for nid, rec in prev_nodes.items():
        prev_by_file[rec["file"]][nid] = rec
    nodes, reused = {}, 0
    for rel, items in by_file.items():
        at = {i[1]: i[0] for i in items}
        prev = prev_by_file.get(rel, {})
        # same content hash: the nodes indexed last time are still right (imports were left out then, too)
        same = bool(prev) and files.get(rel) and files.get(rel) == prev_files.get(rel)
        if same and all(at.get(i) == r["line"] for i, r in prev.items()):
            nodes.update(prev_by_file[rel])
            reused += 1
        else:
            nodes.update(index_file(repo, rel, items, files.get(rel, "")))
    return dict(schema=SCHEMA, key=key, commit=graph.get("built_at_commit") or "",
                graphify=(graph.get("graph") or {}).get("graphify_version", ""),
                build=build_hash(graph, {f: files.get(f, "") for f in by_file}),
                files={f: files.get(f, "") for f in by_file}, nodes=nodes,
                stats=dict(files=len(by_file), files_reused=reused, nodes=len(nodes)))


def index_path(repo):
    return os.path.join(repo, OUT_DIR, INDEX_NAME)


def load(repo):
    try:
        with open(index_path(repo), encoding="utf-8") as f:
            data = json.load(f)
        return data if data.get("schema") == SCHEMA else None
    except (OSError, ValueError):
        return None


def save(repo, index):
    tmp = index_path(repo) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(index, f, sort_keys=True)
    os.replace(tmp, index_path(repo))
