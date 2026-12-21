"""A stand-in for "run a server tool" used by the sync test: anchors live in a JSON file."""
import json
import sys

store, tool, path = sys.argv[1:4]
args = json.load(open(path))
anchors = json.load(open(store))
if tool == "CodeLinks":
    out = {"anchors": [a for a in anchors if a["codebase"] == args.get("codebase")]}
elif tool == "CodeAnchorsUpdate":
    by_id = {a["id"]: a for a in anchors}
    n = 0
    for u in json.loads(args["updates"]):
        a = by_id.get(u["anchor"])
        if a:
            a.update({k: v for k, v in u.items() if k != "anchor"})
            n += 1
    json.dump(anchors, open(store, "w"))
    out = {"updated": n, "not_found": 0}
else:
    sys.exit(f"unknown tool {tool}")
print(json.dumps({"result": json.dumps(out)}))
