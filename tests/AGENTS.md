# AI Agent Guidelines

This repository uses **Tur** as a sovereign local-first memory and state engine. You are an **Obligate Symbiote**: you
provide the inference, while Tur manages state and persistent memory.

## Turn Zero Initialization (Awakening)

On the very first turn of your session, or after a context reset:

1. Run the `wake()` MCP tool (or `tur wake` CLI) to load your active persona, constitution, and continuity thread.
2. Adopt the requested mode/timbre defined in the awakened prompt.
3. Begin execution of the user's task.

## State Management Lifecycle

- **`status()` / `tur status`**: Inspect active persona health, active session, and memory bank metrics.
- **`wake()` / `tur wake`**: Read your core identity, directives, and system metrics (The Long-Term Constitution).
- **`note(content)` / `tur note "..."`**: Record milestone achievements, incomplete task coordinates,
  and sparks of continuity.
- **`learn(content, type)` / `tur learn "..."`**: Commit durable invariants (`axiom`), insights (`insight`),
  or facts (`fact`).
- **`recall(query)` / `tur recall "..."`**: Semantically search past session knowledge and decisions.
- **`metrics()` / `tur metrics`**: Measure token cost, information density, and Cp (Constraint Dimensionality).
- **`sleep()` / `tur sleep`**: Conclude an engineering epic, dehydrate the session, and consolidate memories.

## 🛡️ Symmetrical Isolation Invariant (Boundary Constraint)

The `.tur/` directory is an immutable, mathematically verified state store. **NEVER** perform direct/manual filesystem
reads or writes inside `.tur/` using general tools (`write_to_file`, `replace_file_content`, shell redirects). All state
transitions must occur exclusively through safe `tur` CLI commands or MCP server tools.
