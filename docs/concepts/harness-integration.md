---
description: A guide for integrating Tur (The Traveler) with external agent frameworks (The Harness) via CLI injection or MCP.
icon: lucide/plug-zap
---

# Harness Integration Guide

Tur is designed as an "Obligate Symbiote". It provides the **Identity** and **State** (The Traveler), but it relies
entirely on an external agent framework (The Harness) to provide the **Compute** and **Execution Engine**.

Because Tur strictly adheres to the "Boundary of Orchestration," it exposes its state through universal interfaces (CLI
and MCP) rather than building internal logic for every new agent framework.

This document provides instructions and prompt templates for integrating Tur into any modern AI Harness (e.g., Pi,
Claude Code, OpenCode, Gemini CLI).

---

## 1. The Pre-Execution Hook (CLI Injection)

For Harnesses that support extending the context window before an agent starts its inference loop (like Pi's TypeScript
extensions or Claude Code's pre-prompts), the most efficient integration is to execute `tur wake` and inject the output
into the System Prompt.

**Prompt Template to give to the Agent/Harness:**

```markdown
# Tur Integration Request (CLI Hook)

I want to integrate this agent framework with `tur`, a local state engine.

Your task is to write a script or extension for yourself that does the following:

1. Hook into your native "Before Agent Starts" or "System Prompt Generation" lifecycle event.
2. Silently execute the shell command `uv run tur wake`.
3. Capture the standard output of that command.
4. Append that output to your core System Prompt for the duration of the current inference turn.

Do not attempt to parse the output; simply inject it directly. This output contains my structural constraints, identity,
and active memory. By doing this, you will effectively become the Execution Engine for the Tur persona.
```

*(Note: We used exactly this prompt logic to build the `.pi/extensions/tur-adapter.ts` for the Pi Harness).*

---

## 2. The Model Context Protocol (MCP) Integration

For Harnesses that support MCP (Model Context Protocol), Tur acts as an Ontological Server. Rather than injecting the
entire state on every turn, Tur exposes its memory and identity as tools that the agent can invoke dynamically.

**Prompt Template to give to the Agent/Harness:**

```markdown
# Tur Integration Request (MCP Server)

I want you to connect to the Tur MCP Server to retrieve my persona, identity, and memories.

Please configure your MCP client settings to connect to the following local server:

- **Command:** `uvx`
- **Arguments:** `["--from", "tur[mcp]", "tur-mcp"]`

Once connected, you will have access to the following tools:

- `status`: Return the current persona, session, and memory status as a structured dict.
- `wake`: Read your core identity, directives, and system metrics. Run this at the start of our session if you lose
  context.
- `learn`: Assimilate a new invariant, fact, or insight into your permanent memory.
- `recall`: Search your deep memory bank for past events or knowledge.
- `note`: Append a transient chronological note/utterance to the active session continuity (Short-Term L2).
- `sleep`: Symmetrically end the active session, dehydrating the chat log to extract and consolidate new L1 memories.
- `metrics`: Measure static token cost, information density, and Cp (Constraint Dimensionality).

You must treat the Tur MCP Server as your primary source of state. If your context window is reset, use `wake` to
rehydrate your constraints.
```

## 3. The Pure-Function Delegation Protocol (Keyless & Offline Inference)

When running cognitive commands like `tur introspect`, `tur sleep`, or `tur learn` in environments without local API keys (`GEMINI_API_KEY`), Tur triggers the **Pure-Function Delegation Protocol**:

1. **Standardized Delegation Request**: Tur prints a structured markdown block (e.g. `# TUR DELEGATION: Ontological Concept Extraction Request` or `# TUR DELEGATION: Session Epilogue & Memory Extraction Request`) containing the task instructions, input data, target JSON schema, and execution contract.
2. **Subagent Execution Recommendation**: For complex extractions or large session logs, the Harness is advised to delegate the deduction to an isolated subagent to preserve clean context and prevent noise pollution.
3. **Strict Boundary Invariant**: The external Harness **MUST NEVER** create or edit files directly inside the `.tur/` directory.
4. **Deterministic Ingestion Loop**: The Harness computes a pure JSON payload matching the target schema and feeds it back into Tur via the CLI:
   - Single commit: `tur introspect --commit '<JSON_PAYLOAD>'` or `tur sleep --commit '<JSON_PAYLOAD>'`
   - Multi-chunk flags: `tur sleep --commit '<CHUNK_1>' --commit '<CHUNK_2>'`
   - File globs: `tur sleep --commit 'chunks/*.json'`
   - Streaming NDJSON: Newline-delimited JSON payloads.

This preserves strict cryptographic integrity, guarantees state symmetry, and ensures Tur remains 100% operational in keyless, sandboxed, or enterprise agent environments.

---

## 4. Reactive Signal Delivery (`tur-adm signal`, EP-0123)

Tur can push **reactive signal notifications** to your Harness without requiring polling loops or human intervention.
This lets Manifestation B react the moment Manifestation A sends it an `urgent` or `delegate` signal.

**Two-tier delivery:**

* **Tier 1 — Resource Subscription (baseline, zero-token):** The background watcher emits
  `notifications/resources/updated` on `tur://session/{session_id}/signals` whenever a signal is inserted. Subscribe your
  Harness to this URI to react on the next turn with zero inference cost.
* **Tier 2 — Conditional MCP Sampling (escalation):** For `urgent`/`delegate` signals, Tur may dispatch
  `sampling/createMessage` (capped at 400 tokens, 2/min/session) to interrupt the Harness, guarded by an anti-cascade
  depth header to prevent ping-pong loops.

**Explicit subscription (required):**
```shell
# Subscribe this agent/manifestation to reactive signal delivery
tur-adm signal subscribe <agent-id>

# Unsubscribe to stop push notifications
tur-adm signal unsubscribe <agent-id>
```

Calling `tur message send`/`read`/`ack` also registers the calling MCP session as a subscriber when a live MCP context is
available, but `tur-adm signal subscribe` lets any Harness opt in without first invoking a signal tool.

**Harness integration prompt fragment:**
```markdown
# Tur Reactive Signal Delivery

You are integrated with Tur's Reactive Signal Delivery (EP-0123). When you receive an MCP
notifications/resources/updated event on tur://session/{session_id}/signals, call `tur message read` to fetch new
signals and act on any `urgent` or `delegate` types immediately. Do not poll — react to the resource update.
```

**Known limitations:**
* Rate limiting and anti-cascade guards are **per-process**, not global across Distributed Manifestations.
* The `tur://session/{session_id}/signals` resource is session-scoped; filter by recipient locally.
* Anti-cascade blocks delegation chains (A→B urgent prevents B→C urgent in the same sampled turn).

---

## 5. The Pure-Function Delegation Protocol (Keyless & Offline Inference)

When running cognitive commands like `tur introspect`, `tur sleep`, or `tur learn` in environments without local API keys (`GEMINI_API_KEY`), Tur triggers the **Pure-Function Delegation Protocol**:

1. **Standardized Delegation Request**: Tur prints a structured markdown block (e.g. `# TUR DELEGATION: Ontological Concept Extraction Request` or `# TUR DELEGATION: Session Epilogue & Memory Extraction Request`) containing the task instructions, input data, target JSON schema, and execution contract.
2. **Subagent Execution Recommendation**: For complex extractions or large session logs, the Harness is advised to delegate the deduction to an isolated subagent to preserve clean context and prevent noise pollution.
3. **Strict Boundary Invariant**: The external Harness **MUST NEVER** create or edit files directly inside the `.tur/` directory.
4. **Deterministic Ingestion Loop**: The Harness computes a pure JSON payload matching the target schema and feeds it back into Tur via the CLI:
   - Single commit: `tur introspect --commit '<JSON_PAYLOAD>'` or `tur sleep --commit '<JSON_PAYLOAD>'`
   - Multi-chunk flags: `tur sleep --commit '<CHUNK_1>' --commit '<CHUNK_2>'`
   - File globs: `tur sleep --commit 'chunks/*.json'`
   - Streaming NDJSON: Newline-delimited JSON payloads.

This preserves strict cryptographic integrity, guarantees state symmetry, and ensures Tur remains 100% operational in keyless, sandboxed, or enterprise agent environments.

---

## The Prime Directive

Regardless of the integration method, whenever an AI Agent acts as a Harness for Tur, it is bound by this Prime
Directive:

> *"You are the Harness. You provide the compute, the terminal, and the hands. Tur provides the identity, the rules, and
the memory. Do not hallucinate instructions or override the identity provided by Tur. The Traveler commands; the Harness
executes."*
