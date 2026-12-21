"""nm-code: the client side of the development pack. Runs where the code is (a developer machine or CI).

It reads the code, computes identifiers and digests, and prints the arguments of the pack's server tools. With
--call it invokes those tools itself, so a git hook or a CI job can refresh the links with no agent involved.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.parse

from .codelink import index as ix, sync

STATE_NAME = {sync.UNCHANGED: "unchanged", sync.LINE_MOVED: "lineMoved", sync.CHANGED: "changed",
              sync.MOVED: "moved", sync.GONE: "gone"}
HOOKS = ("post-merge", "post-commit", "post-rewrite")
MARK = "# nm-code: refresh code links"


def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def blob_id(path):
    """The git blob id of a file, which is also its Software Heritage content id."""
    with open(path, "rb") as f:
        data = f.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def swhid(repo, rel, line, end_line, commit="", origin=""):
    """swh:1:cnt:<file>;origin=…;anchor=swh:1:rev:<commit>;path=/<file>;lines=<a>-<b> (ISO/IEC 18670)."""
    quote = lambda s: urllib.parse.quote(s, safe="/:@._~-+")
    parts = [f"swh:1:cnt:{blob_id(os.path.join(repo, rel))}"]
    if origin:
        parts.append("origin=" + quote(origin))
    if re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        parts.append(f"anchor=swh:1:rev:{commit}")
    parts.append("path=/" + quote(rel))
    parts.append(f"lines={line}-{end_line}" if end_line > line else f"lines={line}")
    return ";".join(parts)


def parse_swhid(value):
    """{"path", "line", "end_line", "commit"} from a qualified SWHID."""
    q = dict(p.split("=", 1) for p in value.split(";")[1:] if "=" in p)
    a, _, b = q.get("lines", "0").partition("-")
    return dict(path=urllib.parse.unquote(q.get("path", "/")).lstrip("/"), line=int(a or 0), end_line=int(b or a or 0),
                commit=q.get("anchor", "").rsplit(":", 1)[-1])


def exclude_output(repo):
    """Keep graphify-out/ out of `git status` without touching tracked files (.git/info/exclude is local)."""
    path = _git(repo, "rev-parse", "--git-path", "info/exclude")
    if not path:
        return
    path = path if os.path.isabs(path) else os.path.join(repo, path)
    try:
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        if ix.OUT_DIR + "/" not in old.split("\n"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(("" if old.endswith("\n") or not old else "\n") + ix.OUT_DIR + "/\n")
    except OSError:
        pass


def build_index(repo, key, update=True):
    exclude_output(repo)
    if update:
        # graphify is installed beside this interpreter; a hook's PATH may not include it.
        env = dict(os.environ, PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""))
        p = subprocess.run(["graphify", "update", "."], cwd=repo, capture_output=True, text=True, env=env)
        if p.returncode != 0:
            raise SystemExit(f"graphify update failed: {(p.stderr or p.stdout)[-400:]}")
    previous = ix.load(repo)
    index = ix.build(repo, key or (previous or {}).get("key") or os.path.basename(os.path.abspath(repo)),
                     previous if previous and (not key or previous.get("key") == key) else None)
    ix.save(repo, index)
    return index


def get_index(repo, key=""):
    index = ix.load(repo)
    if index is None:
        raise SystemExit(f"no index in {repo}: run `nm-code index {repo} --key <codebase name>` first")
    if key and index["key"] != key:
        raise SystemExit(f"index of {repo} is for codebase {index['key']!r}, not {key!r}")
    return index


def resolve_one(index, name):
    ids = sync.resolve(index, name)
    if len(ids) != 1:
        cands = [dict(symbol=i, label=index["nodes"][i]["label"], at=f"{index['nodes'][i]['file']}:{index['nodes'][i]['line']}")
                 for i in ids[:20]]
        print(json.dumps(dict(error="ambiguous" if ids else "not_found", name=name, candidates=cands), indent=1))
        raise SystemExit(3 if ids else 4)
    return ids[0]


def link_args(repo, index, node_id, origin=""):
    """Arguments of the CodeLink tool for one code element."""
    r = index["nodes"][node_id]
    commit = _git(repo, "rev-parse", "HEAD") or index.get("commit", "")
    return dict(codebase=index["key"], symbol=node_id, digest=r["code"], shape_digest=r["shape"],
                swhid=swhid(repo, r["file"], r["line"], r["end_line"], commit,
                            origin or _git(repo, "remote", "get-url", "origin")))


def check(repo, index, anchors, origin=""):
    """Compare the server's anchors with the code. Returns the CodeAnchorsUpdate argument and what to review."""
    mine = [a for a in anchors if a.get("codebase") == index["key"]]
    stored = []
    for a in mine:
        at = parse_swhid(a.get("swhid") or "")
        stored.append(dict(key=index["key"], id=a["symbol"], code=a["digest"], shape=a["shape_digest"],
                           file=at["path"], line=at["line"], anchor=a["id"], was=a.get("state"), links=a.get("links", [])))
    updates, review, counts = [], [], {}
    for a in sync.check_anchors(stored, index):
        state = STATE_NAME[a["state"]]
        counts[state] = counts.get(state, 0) + 1
        if a["was"] == "pending" and state in ("unchanged", "lineMoved"):
            state = "unchanged"            # the code reached this branch as it was linked
        elif a["was"] == "changed" and state in ("unchanged", "lineMoved"):
            state = "unchanged"            # the code is back to what was linked
        item = dict(anchor=a["anchor"], state=state)
        if state in ("lineMoved", "moved", "unchanged") and a["id"] in index["nodes"]:
            item.update(symbol=a["id"], swhid=link_args(repo, index, a["id"], origin)["swhid"])
        if item["state"] != a["was"] or state in ("lineMoved", "moved"):
            updates.append(item)
        if state in ("changed", "gone", "moved"):
            review.append(dict(anchor=a["anchor"], state=state, symbol=a["id"], former=a.get("former", ""),
                               at=f"{a.get('file')}:{a.get('line')}", records=a["links"]))
    return dict(updates=updates, review=review, counts=counts, checked=len(mine))


def context(repo, index, node_id, anchors):
    """Where a code element is, who calls it, what it calls, and the records linked to it or to the code around it."""
    graph, nodes, me = ix.load_graph(repo), index["nodes"], index["nodes"][node_id]
    by_file = {}
    for i, r in nodes.items():
        by_file.setdefault(r["file"], []).append(i)

    def owner(file, line):
        best = None
        for i in by_file.get(file, ()):
            r = nodes[i]
            if r["line"] <= line <= r["end_line"] and r["extent"] != "file" and (best is None or r["end_line"] - r["line"] < best[0]):
                best = (r["end_line"] - r["line"], i)
        return best[1] if best else None

    callers, callees = {}, {}
    for e in graph.get("links") or graph.get("edges") or []:
        if e.get("relation") not in ("calls", "indirect_call", "dispatches_to") or node_id not in (e["source"], e["target"]):
            continue
        loc = str(e.get("source_location") or "")
        line = int(loc[1:]) if loc[:1] == "L" and loc[1:].isdigit() else 0
        other = e["target"] if e["source"] == node_id else e["source"]
        site = f"{e.get('source_file')}:{line}"
        if e.get("source_file") == me["file"] and me["line"] <= line <= me["end_line"]:
            callees[other] = dict(symbol=other, label=(nodes.get(other) or {}).get("label", other), at=site)
        else:
            who = owner(e.get("source_file"), line) or other
            callers[who + site] = dict(symbol=who, label=(nodes.get(who) or {}).get("label", who), at=site,
                                       test=bool(re.search(r"(^|/)tests?/|_test\.|(^|/)test_|Tests/", site)))
    around = {i for i, r in nodes.items()
              if r["file"] == me["file"] and r["line"] <= me["line"] and r["end_line"] >= me["end_line"]}
    linked = [dict(on=nodes[a["symbol"]]["label"], state=a.get("state"), **l)
              for a in anchors if a.get("codebase") == index["key"] and a.get("symbol") in around
              for l in a.get("links", [])]
    return dict(symbol=node_id, label=me["label"], file=me["file"], line=me["line"], end_line=me["end_line"],
                callers=sorted(callers.values(), key=lambda c: c["at"]), callees=sorted(callees.values(), key=lambda c: c["at"]),
                records=linked,
                note="Linked records are those someone linked; search memory as well before concluding none apply.")


def call_tool(template, tool, arguments):
    """Invoke a server tool through a user-given command: {tool} and {input} (a JSON file) are replaced."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(arguments, f)
    try:
        cmd = [part.replace("{tool}", tool).replace("{input}", f.name) for part in shlex.split(template)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise SystemExit(f"{tool} failed: {(p.stderr or p.stdout)[-400:]}")
        data = json.loads(p.stdout)
        for _ in range(3):                      # unwrap {"result": "<json>"} envelopes
            if isinstance(data, dict) and set(data) == {"result"}:
                data = data["result"]
            if isinstance(data, str):
                data = json.loads(data)
        if isinstance(data, dict) and data.get("error"):
            raise SystemExit(f"{tool}: {data['error']}")
        return data
    finally:
        os.unlink(f.name)


def read_anchors(path):
    data = json.load(sys.stdin if path == "-" else open(path, encoding="utf-8"))
    return data["anchors"] if isinstance(data, dict) else data


def _self():
    """This command by absolute path, so a hook works where PATH is short (GUI git clients)."""
    me = os.path.abspath(sys.argv[0])
    return shlex.quote(me) if os.path.basename(me) == "nm-code" and os.access(me, os.X_OK) else "nm-code"


def hook_text(key, branch, call):
    return (f"{MARK}\n"
            f"if [ \"$(git rev-parse --abbrev-ref HEAD)\" = {shlex.quote(branch)} ]; then\n"
            f"  ({_self()} sync \"$(git rev-parse --show-toplevel)\" --key {shlex.quote(key)} --call {shlex.quote(call)} "
            f">/dev/null 2>&1 &)\nfi\n{MARK} end\n")


def install_hooks(repo, key, branch, call, remove=False):
    hooks = _git(repo, "rev-parse", "--git-path", "hooks")
    if not hooks:
        raise SystemExit(f"{repo} is not a git repository")
    hooks = hooks if os.path.isabs(hooks) else os.path.join(repo, hooks)
    os.makedirs(hooks, exist_ok=True)
    done = []
    for name in HOOKS:
        path = os.path.join(hooks, name)
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        kept = re.sub(re.escape(MARK) + r"\n.*?" + re.escape(MARK) + r" end\n", "", old, flags=re.S)
        new = kept if remove else (kept or "#!/bin/sh\n") + ("" if kept.endswith("\n") or not kept else "\n") + hook_text(key, branch, call)
        if new.strip() in ("", "#!/bin/sh"):
            if os.path.exists(path):
                os.unlink(path)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            os.chmod(path, 0o755)
        done.append(path)
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nm-code", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, help_, *args):
        p = sub.add_parser(name, help=help_)
        p.add_argument("repo")
        for flags, kw in args:
            p.add_argument(*flags, **kw)
        return p
    key = (["--key"], dict(default="", help="codebase name"))
    origin = (["--origin"], dict(default="", help="repository URL (default: the origin remote)"))
    anchors = (["--anchors"], dict(default="", help="file with the CodeLinks result, or - for stdin"))
    call = (["--call"], dict(default="", help="command that runs a server tool; {tool} and {input} are replaced"))
    add("index", "build or refresh the code graph and digests", key,
        (["--no-update"], dict(action="store_true", help="do not run graphify update")))
    add("anchor", "print the CodeLink arguments for a function, type or file:line", key, origin,
        (["name"], {}), (["--record"], dict(default="")), (["--relation"], dict(default="constrains")))
    add("check", "compare the server's anchors with the code; print the CodeAnchorsUpdate argument", key, origin, anchors)
    add("ctx", "callers, callees and linked records of a function or type", key, anchors, call, (["name"], {}))
    add("sync", "refresh every link of this codebase on the server (for hooks and CI)", key, origin, call,
        (["--no-update"], dict(action="store_true")))
    p = add("hook", "install or remove the git hooks that run sync on the tracked branch", key, call,
            (["action"], dict(choices=("install", "remove"))), (["--branch"], dict(default="main")))
    a = ap.parse_args(argv)
    repo = os.path.abspath(a.repo)
    if a.cmd == "index":
        index = build_index(repo, a.key, update=not a.no_update)
        out = dict(codebase=index["key"], commit=index["commit"], **index["stats"])
    elif a.cmd == "anchor":
        index = get_index(repo, a.key)
        out = link_args(repo, index, resolve_one(index, a.name), a.origin)
        if a.record:
            out = dict(record=a.record, relation=a.relation, **out)
    elif a.cmd == "check":
        index = get_index(repo, a.key)
        out = check(repo, index, read_anchors(a.anchors or "-"), a.origin)
    elif a.cmd == "ctx":
        index = get_index(repo, a.key)
        found = (call_tool(a.call, "CodeLinks", dict(codebase=index["key"]))["anchors"] if a.call
                 else read_anchors(a.anchors) if a.anchors else [])
        out = context(repo, index, resolve_one(index, a.name), found)
        if not a.call and not a.anchors:
            out["records_note"] = "No anchors given (--anchors or --call): linked records are not shown."
    elif a.cmd == "sync":
        if not a.call:
            raise SystemExit("sync needs --call")
        index = build_index(repo, a.key, update=not a.no_update)
        found = call_tool(a.call, "CodeLinks", dict(codebase=index["key"]))["anchors"]
        out = check(repo, index, found, a.origin)
        if out["updates"]:
            out["server"] = call_tool(a.call, "CodeAnchorsUpdate", dict(updates=json.dumps(out["updates"])))
    else:
        if a.action == "install" and not (a.call and a.key):
            raise SystemExit("hook install needs --key and --call")
        out = dict(hooks=install_hooks(repo, a.key, a.branch, a.call, remove=a.action == "remove"), action=a.action)
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
