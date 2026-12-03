---
title: "Authoring Custom Cognitive Skills"
description: "Comprehensive guide to developing, validating, and registering pluggable cognitive skills for the Tur state engine under EP-0137."
icon: lucide/blocks
---

# Authoring Custom Cognitive Skills

Under **EP-0003 (Policy vs. Mechanism)** and **EP-0137 (Contract-Driven Cognitive Skills)**, the Tur framework strictly decouples its deterministic state store (Mechanism) from reasoning heuristics, prompt engineering, and LLM interview workflows (Policy).

Tur defines strictly typed Pydantic contracts under `src/tur/contracts/`. You can author custom skills—ranging from interactive persona interviewers to local Ollama compaction pipelines—that integrate seamlessly with Tur without modifying the core Python engine.

---

## The Tri-Layer Architecture

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           1. THE HUMAN / HARNESS                                │
│                   (Developer, Claude, Copilot, Antigravity)                     │
└────────────────────────────────────────┬────────────────────────────────────────┘
                                         │  CLI / MCP Tool Invocation
                                         ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                      2. TUR CORE STATE KERNEL (Mechanism)                       │
│  - Storage Engine (OKF Markdown, Merkle DAG, SQLite Signals)                    │
│  - Multi-Process Synchronization & File Locking (EP-0129)                       │
│  - Workspace Terrain Isolation & Canonical Paths (EP-0124, EP-0128)             │
│  - Schema Validation & Merkle Integrity Verifier                                │
└────────────────────────────────────────┬────────────────────────────────────────┘
                                         │  Pure-Function Delegation Protocol
                                         ▼  (Typed JSON Schemas / Markdown I/O)
┌─────────────────────────────────────────────────────────────────────────────────┐
│                 3. PLUGGABLE COGNITIVE SKILLS & FORGES (Policy)                 │
├──────────────────────┬──────────────────────┬───────────────────────────────────┤
│    `persona-forge`   │ `dreaming-compactor` │       `graph-analyst`             │
│  Interactive persona │  L1 transcript to L2 │  Community clustering, betweenness│
│  interview & prompt  │  graph delta synthesis│  centrality, spectral health     │
└──────────────────────┴──────────────────────┴───────────────────────────────────┘
```

---

## Standardized Core Contracts

Tur provides built-in contracts accessible via the CLI and Python SDK:

| Contract | Input Schema | Output Schema | Purpose |
|:---|:---|:---|:---|
| `forge` | `PersonaForgeInput` | `PersonaForgeOutput` | Interactive persona genesis, prompt scaffolding, and axiom crystallization. |
| `dreaming` | `DreamingDeltaInput` | `DreamingDeltaOutput` | Dehydrates session notes and chat logs into durable L1 memories, supersessions, and TMS refutations. |
| `verification` | `VerificationInput` | `VerificationOutput` | Audits memory claims against repository ground truth and file provenance. |

To inspect registered contracts from the command line:
```bash
tur-adm contract list
```

To view the exact JSON Schema for any contract:
```bash
tur-adm contract show forge
tur-adm contract show dreaming
tur-adm contract show verification
```

---

## Creating a Custom Skill

### 1. Skill Directory Structure
Create a dedicated folder in your repository under `.agents/skills/<skill-name>/`:

```
.agents/skills/my-dreaming-skill/
├── SKILL.md            # Anthropic Agent Skills definition & instructions
└── run.py              # (Optional) local standalone execution script
```

### 2. Skill Frontmatter (`SKILL.md`)
Every skill must declare YAML frontmatter:

```markdown
---
name: my-dreaming-skill
description: Custom session dreaming compactor backed by Ollama and DSPy.
---

# My Dreaming Skill

Instructions for the agent...
```

### 3. Validating Skill Output
Ensure that your skill produces JSON matching the contract's output schema:

```bash
tur-adm contract validate dreaming output.json
```

---

## Ingesting Skill Outputs into Tur

Tur supports three modes of skill output ingestion:

### A. Direct Contract Commit
Commit pure JSON payloads directly into Tur:
```bash
# Bootstrap a new persona from PersonaForgeOutput
tur-adm persona init --commit '{"name": "Hephaestus", "aleph": "To forge enduring tools."}'

# Consolidate memories from DreamingDeltaOutput
tur sleep --commit output.json -n "Session dehydration complete."
```

### B. Subagent Autonomous Delegation
Delegate synthesis to an isolated subagent within your agent harness, validating and committing the result automatically.

### C. Local CLI Plugin Mode
Run a custom script or binary configured via CLI options:
```bash
tur-adm persona init --skill "python -m my_enterprise_forge"
```
