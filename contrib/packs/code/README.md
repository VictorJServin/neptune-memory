# NeptuneMemory development pack: code links

Links memory records (decisions, constraints, procedures, resources) to the source code they are about, and
keeps the links current as the code changes. It is an optional pack: nothing here is loaded unless the pack is
installed and named in `NEPTUNE_MEMORY_PACKS`.

The graph holds no code. Per link it holds an identifier of the file, lines and commit, two digests and a
state. The digests are computed where the code is, by `nm-code`; the server only stores and returns them.

## Install

    pip install ./contrib/packs/code          # into the server's environment and wherever the code is
    export NEPTUNE_MEMORY_PACKS=code           # in the server's environment
    python -m neptune_memory.packs             # what is installed, enabled, and any problems

## Use

    nm-code index <repo> --key <name>          # build the code graph (graphify) and the digests
    CodebaseRegister(name, repository, scope_id, branch)
    nm-code anchor <repo> <function | file:line>   # prints the arguments for CodeLink
    CodeLink(record, relation, ...)            # relation: constrains | implementedBy | validatedBy | mentions
    nm-code ctx <repo> <name> --call '<cmd>'   # callers, callees and linked records
    nm-code sync <repo> --call '<cmd>'         # re-check every link and report it to the server
    nm-code hook install <repo> --key <name> --branch main --call '<cmd>'

`--call` is the command that runs one server tool with a JSON argument file; `{tool}` and `{input}` are
replaced. In CI, run `nm-code sync` on pushes to the tracked branch. Only the tracked branch is written to the
graph. On any other branch run `nm-code check` to compare locally; a link made there is stored as `pending`
and confirmed when the code reaches the tracked branch.

## States

`unchanged`, `lineMoved` and `moved` (a rename or a move to another file is followed) need no action.
`changed` and `gone` mean the record was written about code that is no longer what it was: review the record.
A changed link keeps the digest it was made with until someone accepts the new code.

## Vocabulary

| Thing | Term | Source |
|---|---|---|
| Pointer to code | `oa:SpecificResource`, `oa:hasSource`, `oa:sourceDate` | W3C Web Annotation |
| Codebase | `schema:SoftwareSourceCode`, `schema:codeRepository`, `schema:name` | schema.org |
| File, lines, commit | `dcterms:identifier` holding a SWHID | ISO/IEC 18670:2025 |
| Digest of the code | `sec:digestMultibase` | W3C Data Integrity |
| Record governs / is implemented by / is verified by code | `oslc_rm:constrains`, `oslc_rm:implementedBy`, `oslc_rm:validatedBy` | OASIS OSLC RM 2.1 |
| Record mentions code | `schema:mentions` | schema.org |
| Local terms | `memory:symbol`, `memory:shapeDigest`, `memory:branch`, `memory:anchorState` (SKOS scheme in `anchor-state.ttl`) | no standard exists |

## Limits

The tools are tested against a stand-in graph and the server's own document validator, not yet against a
live Neptune Analytics graph. Links are whatever people and agents created: they are not a complete list of
the records that apply to a piece of code.

## Third-party software

`nm-code` runs Graphify (the `graphifyy` package on PyPI, Apache-2.0, https://github.com/Graphify-Labs/graphify)
as a separate program to build the code graph. Graphify is installed as a dependency; none of its code is
copied into this pack or into the server image. "Graphify" is a mark of Graphify Labs. This pack is not
affiliated with or endorsed by Graphify Labs.

