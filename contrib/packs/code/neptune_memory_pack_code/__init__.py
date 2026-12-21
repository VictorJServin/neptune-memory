"""NeptuneMemory development pack: links from memory records to source code.

The graph holds no code. It holds, per link, an oa:SpecificResource with a
Software Heritage identifier (file, lines, commit), two digests and a state.
The digests are computed on the developer's machine or in CI by ``nm-code``;
the server only stores and returns them.
"""
from neptune_memory import packs

from . import vocab as V

INSTRUCTIONS = """\
This server has the development pack: memory records can be linked to source code.
- Before changing a function or type, run `nm-code ctx <repo> <name>` (or call CodeLinks with the symbol) to see
  the decisions, constraints and procedures linked to it. The links are not a complete list: also search memory.
- After recording a decision, constraint or procedure about specific code, link it: `nm-code anchor <repo> <name>`
  prints the arguments for CodeLink. Relations: constrains, implementedBy, validatedBy, mentions.
- A link in state changed or gone means the code differs from what the record was written about. Review the
  record before relying on it; do not treat it as still holding.
"""


class CodePack(packs.Pack):
    name = "code"
    summary = "Links from memory records to source code, kept current by hashes (development environments)"
    contract_version = 1

    def vocabulary(self):
        anchor, codebase = frozenset({V.ANCHOR}), frozenset({V.CODEBASE})
        return packs.Vocabulary(
            prefixes={"oslc_rm": V.OSLC_RM, "sec": V.SEC},
            edges={"constrains": (V.CONSTRAINS, None, anchor),
                   "implementedBy": (V.IMPLEMENTED_BY, None, anchor),
                   "validatedBy": (V.VALIDATED_BY, None, anchor),
                   "mentions": (V.MENTIONS, None, anchor),
                   "hasSource": (V.HAS_SOURCE, anchor, codebase)},
            id_prefixes={"CB-": "codebase", "CA-": "code-anchor"})

    def tools(self, api):
        from .store import make_tools
        return make_tools(api)

    def instructions(self):
        return INSTRUCTIONS

    def install_steps(self):
        return [
            {"title": "Build the code graph", "command": "nm-code index <repo> --key <codebase name>",
             "why": "Computes the per-function digests the links are checked against. No model is used."},
            {"title": "Register the codebase", "command": "CodebaseRegister(name, repository, scope_id, branch)",
             "why": "One node per codebase; links belong to it and to its scope."},
            {"title": "Refresh on merge (tracked branches only)", "command": "nm-code hook install <repo> --call '<tool command>'",
             "why": "A git hook, or the same command in CI, re-checks every link when the tracked branch moves."},
        ]

    def doctor(self):
        import shutil
        problems = []
        if not shutil.which("graphify"):
            problems.append("graphify is not on PATH (pip install graphifyy)")
        if not shutil.which("git"):
            problems.append("git is not on PATH")
        return problems
