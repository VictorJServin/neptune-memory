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

## Check that the pack is loaded

An agent calls `ServerVersion`. When a pack is loaded the reply has a `packs`
list, one row per pack with its name, version and tools:

    "packs": [{"name": "code", "version": "0.1.0",
               "tools": ["CodebaseRegister", "CodeLink", "CodeLinks", "CodeAnchorsUpdate"]}]

A reply without `packs` means no pack is loaded.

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
| Local terms | `memory:symbol`, `memory:shapeDigest`, `memory:branch`, `memory:anchorState` (defined in `code-links.ttl`) | no standard exists |

## Vocabulary and shapes

What a link is does not live in the Python code. Two files in the package define it:

- `neptune_memory_pack_code/code-links.ttl`: the vocabulary. It defines the four local terms and the six
  anchor states. Every other term is a standard one, used as published.
- `neptune_memory_pack_code/code-links.shacl.ttl`: the shapes of a valid codebase and a valid anchor (which
  properties, how many, which patterns). The anchor shape is closed, so an anchor has no place for code.

The Python code is the adapter: it reads the code-graph tool's output and computes the identifiers and
digests. Another tool can produce links too, as long as they fit the shapes; nothing in the vocabulary or
the shapes names the tool. The tests keep the two sides equal: the constants in `vocab.py` and the patterns
the server tools enforce are compared with these files, and what the tools store is validated against the shapes.

To check data against the shapes yourself:

    pip install './contrib/packs/code[validate]'
    pyshacl -s neptune_memory_pack_code/code-links.shacl.ttl <your-data.ttl>

The pack has no ontology of code structure (functions, classes, calls). That stays with the code-graph tool
where the code is, and is not copied into the memory graph.

## Limits

The tools are tested against a stand-in graph and the server's own document validator, not yet against a
live Neptune Analytics graph. Links are whatever people and agents created: they are not a complete list of
the records that apply to a piece of code.

## Third-party software

`nm-code` runs Graphify (the `graphifyy` package on PyPI, Apache-2.0, https://github.com/Graphify-Labs/graphify)
as a separate program to build the code graph. Graphify is installed as a dependency; none of its code is
copied into this pack or into the server image. "Graphify" is a mark of Graphify Labs. This pack is not
affiliated with or endorsed by Graphify Labs.

