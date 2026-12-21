"""Compare two indexes, and check anchors against the current one."""
import collections

UNCHANGED, LINE_MOVED, CHANGED, MOVED, GONE = "unchanged", "line_moved", "changed", "moved", "gone"


def _unique_moves(old, new):
    """{old id: new id} for ids that vanished and whose code reappears under exactly one new id.

    Matching is by shape (the code with the declared name masked) so a renamed function is followed.
    Shapes shared by several vanished or several new nodes are ambiguous and never matched.
    """
    lost, born = collections.defaultdict(list), collections.defaultdict(list)
    for i, r in old.items():
        if i not in new:
            lost[r["shape"]].append(i)
    for i, r in new.items():
        if i not in old:
            born[r["shape"]].append(i)
    return {ids[0]: born[s][0] for s, ids in lost.items() if len(ids) == 1 and len(born.get(s, ())) == 1}


def diff(old, new):
    """Outcome of every node of `old` against `new`, plus the ids that are new."""
    if old.get("build") and old.get("build") == new.get("build"):
        return dict(same_build=True, counts={UNCHANGED: len(old["nodes"])}, changed=[], moved={}, gone=[], new=[],
                    files_differ=0)
    o, n = old["nodes"], new["nodes"]
    moves = _unique_moves(o, n)
    counts = collections.Counter()
    changed, gone = [], []
    for i, r in o.items():
        m = n.get(i)
        if m is None:
            if i in moves:
                counts[MOVED] += 1
            else:
                counts[GONE] += 1
                gone.append(i)
        elif m["code"] != r["code"]:
            counts[CHANGED] += 1
            changed.append(i)
        elif m["line"] != r["line"] or m["file"] != r["file"]:
            counts[LINE_MOVED] += 1
        else:
            counts[UNCHANGED] += 1
    targets = set(moves.values())
    files = set(old.get("files", {})) | set(new.get("files", {}))
    return dict(same_build=False, counts=dict(counts), changed=sorted(changed), moved=dict(sorted(moves.items())),
                gone=sorted(gone), new=sorted(i for i in n if i not in o and i not in targets),
                files_differ=sum(1 for f in files if old.get("files", {}).get(f) != new.get("files", {}).get(f)))


def anchor_for(index, node_id):
    """The record an anchor stores for a node: enough to find it again and to tell if it changed."""
    r = index["nodes"][node_id]
    return dict(ref=f"{index['key']}:{node_id}", key=index["key"], id=node_id, label=r["label"], file=r["file"],
                line=r["line"], end_line=r["end_line"], code=r["code"], shape=r["shape"], commit=index["commit"],
                build=index["build"], state="current")


def check_anchors(anchors, index):
    """State of each anchor against the current index. Never drops an anchor.

    Each result is the anchor with `state` set, and for moved or line-moved anchors the new position.
    `changed` keeps the stored code hash, so the anchor stays changed until someone reviews it.
    """
    nodes = index["nodes"]
    by_shape = collections.defaultdict(list)
    for i, r in nodes.items():
        by_shape[r["shape"]].append(i)
    out = []
    for a in anchors:
        a = dict(a)
        if a.get("key") != index["key"]:
            out.append(a)
            continue
        r = nodes.get(a["id"])
        if r is None:
            cands = [i for i in by_shape.get(a.get("shape"), ()) if i != a["id"]]
            if len(cands) == 1:
                r = nodes[cands[0]]
                a.update(state=MOVED, former=a["id"], id=cands[0], ref=f"{index['key']}:{cands[0]}", label=r["label"],
                         file=r["file"], line=r["line"], end_line=r["end_line"], code=r["code"], commit=index["commit"])
            else:
                a["state"] = GONE
        elif r["code"] != a.get("code"):
            a.update(state=CHANGED, file=r["file"], line=r["line"], end_line=r["end_line"], current_code=r["code"])
        elif r["line"] != a.get("line") or r["file"] != a.get("file"):
            a.update(state=LINE_MOVED, file=r["file"], line=r["line"], end_line=r["end_line"], commit=index["commit"])
        else:
            a["state"] = UNCHANGED
        out.append(a)
    return out


def resolve(index, name):
    """Node ids a name may mean: an exact id, `file:line`, a label, or a label without its punctuation."""
    nodes = index["nodes"]
    if name.startswith(index["key"] + ":"):
        name = name[len(index["key"]) + 1:]
    if name in nodes:
        return [name]
    if ":" in name and name.rsplit(":", 1)[1].isdigit():
        f, line = name.rsplit(":", 1)
        hits = [(r["end_line"] - r["line"], i) for i, r in nodes.items()
                if r["file"] == f and r["line"] <= int(line) <= r["end_line"] and r["extent"] != "file"]
        return [min(hits)[1]] if hits else []
    bare = name.strip(".()")
    return sorted(i for i, r in nodes.items() if r["label"] == name or r["label"].strip(".()") == bare)
