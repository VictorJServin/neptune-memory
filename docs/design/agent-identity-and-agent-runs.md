# Agent identity and AgentRuns

## Why

An agent is an actor, and a scope is what it works on. NeptuneMemory already models actors (`prov:SoftwareAgent`, `prov:Person`) and scopes, but until now nothing tied the two together for a stretch of work, so three everyday questions had no reliable answer:

1. **Who is this pane?** The identity came from an environment variable or a file in the folder the harness started in. Several panes started in one folder looked like one agent, and one agent that moved between projects looked like several.
2. **What was it working on, for whom, with which model?** Attribution was a property of whatever process happened to write, so a model switch in the middle of a session, or a person handing an agent to a colleague, left no trace.
3. **How much did that piece of work cost, and how long did it take?** Without a unit of work there is nothing to add tokens and minutes up to.

This feature adds that unit, the **AgentRun**, and a way for a pane to bind itself to an agent and a scope that works the same in Kiro, Claude Code and Codex, on any machine.

## What it is

**AgentAssume(agent, scope, model)** binds this pane to an agent (an `actor/AG-...` id or a name among the current person's agents) and, optionally, to a scope (an id or a name) and the model driving the harness. It opens an AgentRun and keeps the binding for this pane until it is released, across turns and harness restarts. Other panes are not affected.

**AgentRelease()** closes the run and clears the pane's bindings.

**SetModel(model)** closes the current run and opens a successor with the new model, so a switch is recorded as two intervals instead of silently rewriting history.

An **AgentRun** (`memory:AgentRun`, a `prov:Activity`) is one stretch of work by one agent in one scope:

| Edge | Meaning |
|---|---|
| `dcterms:isPartOf` Scope | what the agent worked on |
| `dcterms:isPartOf` Session | the session it ran in |
| `prov:wasAssociatedWith` SoftwareAgent | who did the work |
| `prov:wasAssociatedWith` Person | for whom |
| `prov:used` HarnessVersion, ModelVersion, ScopeContextSnapshot | the harness, the model, and a fingerprint of the procedures, manifests and constraints in effect |
| `prov:wasInformedBy` AgentRun | the run it replaced in the same pane |
| `memory:parentRun` AgentRun | the run that dispatched it, for a subagent |

Every Interaction and graph Episode written during the run is `dcterms:isPartOf` it. Runs start and end only in AgentAssume, AgentRelease and SetModel: an ordinary write never starts or rotates one, and a write from a pane with no open run is recorded exactly as without this feature.

## How a run ends

No harness reports the end of a session, so a run ends in one of three ways:

1. AgentRelease or SetModel closes it.
2. A new run in the **same pane** replaces it.
3. It goes stale: nothing happened in it for `NEPTUNE_MEMORY_RUN_STALE_HOURS` (default 12), and the next run in that scope closes it.

A run in another pane that is still working is never closed by a newcomer. Two panes can work the same scope at the same time and keep separate runs.

## How to use it

At the start of work, tell the agent who it is and what it works on:

```
You are claude-code, working on the NeptuneMemory Development scope.
```

The agent calls `AgentAssume("claude-code", scope="NeptuneMemory Development")`, follows the definition and constraints the reply carries (see Agent definitions below), and works. When the work is done it calls `AgentRelease()`. If you change models mid-session, it calls `SetModel("<model id>")`.

| Harness | What happens |
|---|---|
| Claude Code, Kiro | The hooks read the pane's binding each turn: constraints come from the bound scope, and each turn is recorded under the active run. |
| Codex | No hooks. The agent calls AgentAssume itself and loads its constraints with ConstraintList. |
| Workers dispatched with Submit | The worker inherits the task's scope; a subagent declares its parent run and never closes it. |

A pane with no binding behaves as before: the scope comes from the folder's `neptune-memory-state/scope-id` and the session from Unified Session Identity.

## Agent definitions

What an agent IS lives on its `prov:SoftwareAgent` node, so a pane on any machine becomes the agent from the graph alone, with no per-machine agent files:

| Edge or property | Target | Meaning |
|---|---|---|
| `memory:instructions` | Procedure | the agent's role instructions, versioned like any Procedure |
| `memory:capabilityManifest` | Resource tagged `capability-manifest` | the tools it needs, as JSON, versioned like any Resource |
| `memory:usesProcedure` | Procedures | its skills and runbooks |
| `memory:hasConstraint` | Constraints | rules that apply to it wherever it works |
| `memory:defaultScope` | Scope | what it works on when no scope is given |
| `dcterms:description` | text | one line on what it is for |

**AgentDefine(agent, instructions="", tools=None, procedures=None, constraints=None, default_scope="", description="")** creates or updates the definition. Only the parts passed change. Instructions become a Procedure titled "<name> instructions": a changed text adds a version, the same text adds none. Tools become the manifest Resource, each tool `{"name", "server", "required", "probe", "activation": {"kiro", "claude-code", "codex"}}`, versioned the same way. `procedures` and `constraints` replace the linked sets (`[]` clears them, omitting them leaves them).

**AgentGet(agent)** returns the definition: `agent_id`, `name`, `description`, `instructions` (`procedure_id`, `version`, `text`), `tools`, `procedures` (`id`, `title`, `summary`), `constraints` (`id`, `text`) and `default_scope` (`id`, `name`).

**AgentAssume** returns the same definition under `definition`, plus `scope_constraints` (the bound scope's constraints, walking up the scope tree), and binds the agent's default scope when no scope is given. Its note tells the agent to follow the instructions as its role, verify each required tool with its probe and activate it for the harness if missing, use the procedures, and obey both constraint sets. An agent with no definition still assumes, and the note says how to create one.

Example:

```
AgentDefine("doc-writer",
    description="Writes and maintains the product docs",
    instructions="# Role\nYou write and review docs. Follow the style guide procedure ...",
    tools=[{"name": "GraphSearch", "server": "neptune-memory", "required": True,
            "probe": "GraphSearch('style guide', limit=1) returns a result",
            "activation": {"kiro": "add neptune-memory to the agent's mcpServers",
                           "claude-code": "claude mcp add neptune-memory <command>",
                           "codex": "add [mcp_servers.neptune-memory] to ~/.codex/config.toml"}}],
    procedures=["PR-xxxxxxxx"], constraints=["CN-xxxxxxxx"],
    default_scope="Docs")

AgentAssume("doc-writer")   # on any machine: binds Docs and returns the definition
```

## Advantages

- **One call makes a pane the agent.** Instructions, tools, procedures and rules come back from AgentAssume, on any machine and in any harness, with nothing to copy between machines.
- **Identity is the actor, not the folder.** The same agent keeps its identity across panes, machines and harnesses because it is a node in the graph, and several agents can work in one folder without becoming one.
- **Scope follows the work.** An agent can move from one project to another without restarting, and every turn is filed under the right scope.
- **Exact attribution.** Each piece of work records the agent, the person it acted for, the harness and the model, so "Claude Code acting for a colleague on the payments scope with model X" is a fact in the graph, not an inference.
- **A unit for cost and time.** A run is the natural thing to add tokens, minutes and credits up to, per scope, agent and model, and model switches show as separate intervals.
- **Context that can be audited.** The ScopeContextSnapshot says which procedures and constraints were in effect when the work happened.
- **Concurrent panes.** Each pane keeps its own run, so parallel work is never cut short or misattributed.
- **Works with what exists.** It uses the actor model already in the graph, keeps Unified Session Identity for sessions, and falls back to the folder when a pane is not bound.

## What it is not

- It is identity resolution, not authentication: with shared AWS credentials, the graph records who an agent says it is.
- It does not move the conversation. The context window belongs to the harness; NeptuneMemory rebuilds context from memory (scope, constraints, decisions, recent work) when a pane binds.
