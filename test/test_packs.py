# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Packs: optional additions that are off by default and can only add."""
import copy

import pytest

from neptune_memory import graph, packs
import neptune_memory.ia_schema as schema

EX = "https://example.org/cc#"


class CallCentre(packs.Pack):
    name = "callcentre"
    summary = "Call-centre tools"
    contract_version = packs.CONTRACT_VERSION

    def vocabulary(self):
        return packs.Vocabulary(prefixes={"cc": EX},
                                edges={"handledBy": (EX + "handledBy", None, None)},
                                id_prefixes={"CL-": "call"})

    def tools(self, api):
        def CallLog(summary: str) -> str:
            """Record a call."""
            return "{}"
        return [CallLog]

    def instructions(self):
        return "Log every call."


class Entry:
    def __init__(self, name, obj):
        self.name, self._obj = name, obj

    def load(self):
        return self._obj


@pytest.fixture
def core(monkeypatch):
    """Private copies of the core tables, so a test cannot leak into another."""
    monkeypatch.setattr(graph, "_JSONLD_CONTEXT", copy.deepcopy(graph._JSONLD_CONTEXT))
    monkeypatch.setattr(graph, "_LOCAL_PREFIX_MAP", dict(graph._LOCAL_PREFIX_MAP))
    monkeypatch.setattr(graph, "_COMPACT_PROPS", {})
    monkeypatch.setattr(graph, "_COMPACT_NS", [])
    monkeypatch.setattr(schema, "EDGE_SCHEMA", dict(schema.EDGE_SCHEMA))
    monkeypatch.setattr(schema, "KNOWN_EDGES", schema.KNOWN_EDGES)


def entries(monkeypatch, *items):
    monkeypatch.setattr(packs.metadata, "entry_points", lambda group=None, **k: list(items))


def test_off_by_default_scans_nothing(monkeypatch):
    monkeypatch.delenv(packs.ENABLE_ENV, raising=False)
    monkeypatch.setattr(packs.metadata, "entry_points",
                        lambda **k: pytest.fail("entry points must not be scanned"))
    assert packs.load() == []
    assert packs.apply([], register_tool=pytest.fail, tool_names=set())["tools"] == []


def test_only_enabled_packs_are_imported(monkeypatch):
    class Bomb:
        name = "other"

        def load(self):
            raise AssertionError("a pack that is not enabled must not be imported")
    entries(monkeypatch, Entry("callcentre", CallCentre), Bomb())
    monkeypatch.setenv(packs.ENABLE_ENV, "callcentre")
    assert [p.name for p in packs.load()] == ["callcentre"]


def test_apply_adds_vocabulary_tools_and_instructions(core):
    registered = []
    out = packs.apply([CallCentre()], register_tool=registered.append, tool_names={"GraphSearch"})
    assert out["tools"] == ["CallLog"] and [f.__name__ for f in registered] == ["CallLog"]
    assert "Log every call." in out["instructions"]
    assert graph._JSONLD_CONTEXT["cc"] == EX
    assert graph._is_ref_prop("handledBy", graph._JSONLD_CONTEXT)
    assert EX + "handledBy" in schema.KNOWN_EDGES
    assert graph._LOCAL_PREFIX_MAP["CL-"] == "call"


@pytest.mark.parametrize("name", ["missing", "Bad Name"])
def test_enabled_but_missing_or_invalid_refuses(monkeypatch, name):
    entries(monkeypatch)
    monkeypatch.setenv(packs.ENABLE_ENV, name)
    with pytest.raises(packs.PackError):
        packs.load()


def test_wrong_contract_or_class_refuses(monkeypatch):
    class Old(CallCentre):
        contract_version = 0
    monkeypatch.setenv(packs.ENABLE_ENV, "callcentre")
    for obj in (Old, object, lambda: None):
        entries(monkeypatch, Entry("callcentre", obj))
        with pytest.raises(packs.PackError):
            packs.load()


def variant(**changes):
    class V(CallCentre):
        def vocabulary(self):
            base = dict(prefixes={"cc": EX}, edges={"handledBy": (EX + "handledBy", None, None)},
                        id_prefixes={"CL-": "call"})
            base.update(changes)
            return packs.Vocabulary(**base)
    return V()


@pytest.mark.parametrize("changes", [
    dict(prefixes={"prov": "https://example.org/not-prov#"}),          # redefines a core prefix
    dict(edges={"scope": (EX + "x", None, None)}),                     # reuses a core term
    dict(edges={"partOf": (graph.DCTERMS_IS_PART_OF, None, None)}),    # changes a core edge
    dict(edges={"handledBy": (EX + "handledBy", {"not-an-iri"}, None)}),
    dict(id_prefixes={"T-": "call"}),                                  # malformed (one letter)
    dict(id_prefixes={"CN-": "call"}),                                 # core identifier prefix
    dict(id_prefixes={"CL-": "task"}),                                 # core identifier path
])
def test_a_pack_cannot_change_the_core(core, changes):
    before = (copy.deepcopy(graph._JSONLD_CONTEXT), dict(schema.EDGE_SCHEMA), dict(graph._LOCAL_PREFIX_MAP))
    with pytest.raises(packs.PackError):
        packs.apply([variant(**changes)], register_tool=pytest.fail, tool_names=set())
    assert before == (graph._JSONLD_CONTEXT, schema.EDGE_SCHEMA, graph._LOCAL_PREFIX_MAP)


def test_tool_clash_refuses_and_changes_nothing(core):
    before = dict(schema.EDGE_SCHEMA)
    with pytest.raises(packs.PackError):
        packs.apply([CallCentre()], register_tool=pytest.fail, tool_names={"CallLog"})
    with pytest.raises(packs.PackError):
        packs.apply([CallCentre(), CallCentre()], register_tool=pytest.fail, tool_names=set())
    assert before == schema.EDGE_SCHEMA


def test_server_start_registers_pack_tools(core, monkeypatch):
    from neptune_memory import server
    entries(monkeypatch, Entry("callcentre", CallCentre))
    monkeypatch.setenv(packs.ENABLE_ENV, "callcentre")
    before = server.mcp._mcp_server.instructions
    try:
        out = server._startup_packs()
        assert out["tools"] == ["CallLog"]
        import json
        assert json.loads(server.ServerVersion())["packs"] == [
            {"name": "callcentre", "version": None, "tools": ["CallLog"]}]
        assert "CallLog" in {t.name for t in server.mcp._tool_manager.list_tools()}
        assert server.mcp._mcp_server.instructions.endswith("Log every call.")
    finally:
        server.mcp._tool_manager._tools.pop("CallLog", None)
        server._LOADED_PACKS.clear()
        server.mcp._mcp_server.instructions = before


def test_server_start_without_packs_changes_nothing(monkeypatch):
    from neptune_memory import server
    monkeypatch.delenv(packs.ENABLE_ENV, raising=False)
    names = {t.name for t in server.mcp._tool_manager.list_tools()}
    assert server._startup_packs()["packs"] == []
    import json
    assert "packs" not in json.loads(server.ServerVersion())
    assert names == {t.name for t in server.mcp._tool_manager.list_tools()}


def test_report_command_runs_as_a_module(tmp_path):
    """python -m neptune_memory.packs must use the importable module, or every pack fails the subclass check."""
    import json, subprocess, sys
    (tmp_path / "cc_pack.py").write_text(
        "from neptune_memory import packs\n"
        "class P(packs.Pack):\n    name = 'cc'\n    summary = 'demo'\n    contract_version = 1\n", encoding="utf-8")
    dist = tmp_path / "cc_pack-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: cc-pack\nVersion: 1.0\n", encoding="utf-8")
    (dist / "entry_points.txt").write_text("[neptune_memory.packs]\ncc = cc_pack:P\n", encoding="utf-8")
    import os
    env = dict(os.environ, NEPTUNE_MEMORY_PACKS="cc",
               PYTHONPATH=os.pathsep.join([str(tmp_path), os.path.dirname(os.path.dirname(packs.__file__))]))
    p = subprocess.run([sys.executable, "-m", "neptune_memory.packs"], capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    row = [r for r in json.loads(p.stdout) if r["name"] == "cc"][0]
    assert row["installed"] and row["enabled"] and row["summary"] == "demo" and row["problems"] == []
