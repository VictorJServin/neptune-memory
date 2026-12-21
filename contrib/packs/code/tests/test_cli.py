"""The client end to end: a real git repository, a real graphify build, the pack's tools on a stand-in graph."""
import json
import os
import subprocess
import sys

import pytest

from neptune_memory_pack_code import cli, store, vocab as V

FMT = '''def day(n):
    names = ["Mon", "Tue", "Wed"]
    return names[n % 3]


def week(n):
    return "W" + str(n)
'''
USE = '''from app.fmt import day


def header(n):
    return "Today is " + day(n)
'''


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
                   check=True, capture_output=True)


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run(*argv, capsys):
    capsys.readouterr()
    cli.main(list(argv))
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])
    r = tmp_path / "demo"
    write(r, "app/__init__.py", "")
    write(r, "app/fmt.py", FMT)
    write(r, "app/use.py", USE)
    git(r, "init", "-q", "-b", "main")
    git(r, "remote", "add", "origin", "https://example.org/demo.git")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "first")
    return r


def tool(api, tool_name, /, **kw):
    return json.loads(api.tools[tool_name](**kw))


def refresh(api, repo, capsys):
    """What a hook does: rebuild, ask the server for its anchors, check, send the updates back."""
    run("index", str(repo), "--key", "demo", capsys=capsys)
    found = tool(api, "CodeLinks", codebase="demo")["anchors"]
    out = cli.check(str(repo), cli.get_index(str(repo)), found)
    if out["updates"]:
        tool(api, "CodeAnchorsUpdate", updates=json.dumps(out["updates"]))
    return out


def test_link_then_follow_the_code_through_edits(api, repo, capsys):
    assert run("index", str(repo), "--key", "demo", capsys=capsys)["codebase"] == "demo"
    args = run("anchor", str(repo), "day", capsys=capsys)
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "app/fmt.py"], capture_output=True, text=True).stdout.strip()
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert args["swhid"] == f"swh:1:cnt:{blob};origin=https://example.org/demo.git;anchor=swh:1:rev:{head};path=/app/fmt.py;lines=1-3"
    assert store._SWHID.fullmatch(args["swhid"]) and store._DIGEST.fullmatch(args["digest"])
    tool(api, "CodebaseRegister", name="demo", repository="https://example.org/demo.git", scope_id="S-1")
    anchor = tool(api, "CodeLink", record="D-1", relation="constrains", **args)["anchor"]
    tool(api, "CodeLink", record="CN-1", relation="mentions", **run("anchor", str(repo), "week", capsys=capsys))

    assert refresh(api, repo, capsys)["updates"] == []                       # nothing changed
    status = subprocess.run(["git", "-C", str(repo), "status", "--short"], capture_output=True, text=True).stdout
    assert status == "", status                                              # the index stays out of git status

    write(repo, "app/fmt.py", '"""Formatting."""\n\n\n' + FMT)                  # same code, other lines
    out = refresh(api, repo, capsys)
    assert {u["state"] for u in out["updates"]} == {"lineMoved"} and out["review"] == []
    assert cli.parse_swhid(api.nodes[anchor][V.IDENTIFIER])["line"] == 4

    write(repo, "app/fmt.py", '"""Formatting."""\n\n\n' + FMT.split("\n\n\n")[1])  # day() renamed and moved
    write(repo, "app/names.py", FMT.split("\n\n\n")[0].replace("def day(", "def day_name(") + "\n")
    write(repo, "app/use.py", USE.replace("app.fmt import day", "app.names import day_name").replace("day(n)", "day_name(n)"))
    out = refresh(api, repo, capsys)
    moved = [r for r in out["review"] if r["anchor"] == anchor]
    assert moved and moved[0]["state"] == "moved" and "names" in api.nodes[anchor][V.SYMBOL]
    assert cli.parse_swhid(api.nodes[anchor][V.IDENTIFIER])["path"] == "app/names.py"

    linked = api.nodes[anchor][V.DIGEST]
    write(repo, "app/names.py", (repo / "app/names.py").read_text().replace('"Wed"]', '"Wed", "Thu"]'))
    out = refresh(api, repo, capsys)                                           # the governed code changed
    assert [r["state"] for r in out["review"] if r["anchor"] == anchor] == ["changed"]
    assert [r["records"][0]["relation"] for r in out["review"] if r["anchor"] == anchor] == ["constrains"]
    assert api.nodes[anchor][V.ANCHOR_STATE] == V.STATES["changed"] and api.nodes[anchor][V.DIGEST] == linked
    assert refresh(api, repo, capsys)["updates"] == []                         # stays changed, no churn

    ctx = cli.context(str(repo), cli.get_index(str(repo)), api.nodes[anchor][V.SYMBOL],
                      tool(api, "CodeLinks", codebase="demo")["anchors"])
    assert [c["label"] for c in ctx["callers"]] == ["header()"] and ctx["records"][0]["state"] == "changed"
    assert ctx["records"][0]["record"].endswith("D-1")

    os.unlink(repo / "app/names.py")
    write(repo, "app/use.py", "def header(n):\n    return 'Today'\n")
    out = refresh(api, repo, capsys)
    assert [r["state"] for r in out["review"] if r["anchor"] == anchor] == ["gone"]
    assert api.nodes[anchor][V.ANCHOR_STATE] == V.STATES["gone"]


def test_pending_link_is_confirmed_when_the_code_is_there(api, repo, capsys):
    run("index", str(repo), "--key", "demo", capsys=capsys)
    tool(api, "CodebaseRegister", name="demo", repository="https://example.org/demo.git", scope_id="S-1")
    args = run("anchor", str(repo), "app/fmt.py:2", capsys=capsys)
    anchor = tool(api, "CodeLink", record="D-1", relation="implementedBy", state="pending", **args)["anchor"]
    assert refresh(api, repo, capsys)["updates"][0]["state"] == "unchanged"
    assert api.nodes[anchor][V.ANCHOR_STATE] == V.STATES["unchanged"]


def test_ambiguous_and_unknown_names_do_not_guess(repo, capsys):
    write(repo, "app/other.py", "def day(n):\n    return n\n")
    run("index", str(repo), "--key", "demo", capsys=capsys)
    for name, code in (("day", 3), ("nothing_here", 4)):
        with pytest.raises(SystemExit) as e:
            cli.main(["anchor", str(repo), name])
        assert e.value.code == code


def test_sync_through_a_tool_command(repo, tmp_path, capsys):
    run("index", str(repo), "--key", "demo", capsys=capsys)
    args = run("anchor", str(repo), "week", capsys=capsys)
    anchors = tmp_path / "anchors.json"
    anchors.write_text(json.dumps([dict(id="CA-1", state="unchanged", links=[{"record": "D-1", "relation": "constrains"}], **args)]))
    call = f"{sys.executable} {os.path.join(os.path.dirname(__file__), 'fake_tool.py')} {anchors} {{tool}} {{input}}"
    assert run("sync", str(repo), "--key", "demo", "--call", call, capsys=capsys)["updates"] == []
    write(repo, "app/fmt.py", FMT.replace('"W" + str(n)', '"Week " + str(n)'))
    out = run("sync", str(repo), "--key", "demo", "--call", call, capsys=capsys)
    assert out["server"] == {"updated": 1, "not_found": 0} and out["review"][0]["state"] == "changed"
    assert json.loads(anchors.read_text())[0]["state"] == "changed"


def test_hooks_install_only_their_own_block_and_remove_it(repo, capsys):
    hook = repo / ".git/hooks/post-merge"
    hook.write_text("#!/bin/sh\necho mine\n")
    for _ in range(2):                                                         # installing twice adds one block
        run("hook", str(repo), "install", "--key", "demo", "--branch", "main", "--call", "tool {tool} {input}", capsys=capsys)
    text = hook.read_text()
    assert text.count(cli.MARK + "\n") == 1 and "echo mine" in text and "= main ]" in text
    assert os.access(repo / ".git/hooks/post-commit", os.X_OK)
    run("hook", str(repo), "remove", capsys=capsys)
    assert hook.read_text() == "#!/bin/sh\necho mine\n" and not (repo / ".git/hooks/post-commit").exists()
