---
title: "REV-0011: Council Review — EP-0151 Distributed Manifestation Architecture"
description: "Council of Giants nine-pillar implementation audit of EP-0151 (Distributed Manifestation Architecture — Retiring the Swarm Metaphor)."
icon: lucide/shield-check
status: ratified
---

# Council Review Report: EP-0151 (Distributed Manifestation Architecture)

| Review Metadata     | Value                                                                                              |
|:--------------------|:---------------------------------------------------------------------------------------------------|
| **Target Proposal** | [EP-0151: Distributed Manifestation Architecture — Formalizing Multi-Instance Entity Coordination and Retiring the Swarm Metaphor](../proposals/EP-0151-distributed-manifestation-architecture.md) |
| **Review Date**     | 2026-12-13                                                                                         |
| **Review Body**     | The Council of Giants (9 Competing Philosophical Modules)                                          |
| **Reviewers**       | Pi Terminal Manifestation (`agent_pi_harness`)                                                     |
| **Commit Under Review** | `a7aaef0` (feat: Implement EP-0151 Distributed Manifestation Architecture)                        |
| **Status**          | **Ratified**                                                                                       |

---

## Executive Summary

The Council of Giants audited the implementation of **EP-0151**, which retires the ambiguous "Swarm" metaphor
across Tur's technical surfaces and replaces it with precise distributed systems terminology
("Distributed Manifestation", "Manifestation", "Execution Node"). The implementation is limited in scope
(CLI help strings, module docstrings, user-facing documentation) but semantically significant: it eliminates
a source of cognitive framing distortion that caused LLMs to hallucinate role divisions and supervisory
hierarchies where none exist.

The implementation is verified (523 tests pass, `ruff check src/ tests/` clean) and all Terminology
Harmonization Standard substitutions have been applied to source code and user-facing documentation.

---

## Council Consensus Matrix

| Council Pillar                                    | Verdict                        |
|:--------------------------------------------------|:------------------------------:|
| **1. Containment (The Maharal)**                  | Approved                       |
| **2. Falsifiability (The Popper Module)**         | Approve with Concerns          |
| **3. Symmetry & Invariance (The Noether Module)** | Approved                       |
| **4. Efficiency & Parsimony (The Shannon Module)**| Approved                       |
| **5. Mechanical Clarity (The Feynman Module)**    | Approved                       |
| **6. Logic & Formalism (The Russell Module)**     | Approved                       |
| **7. Pragmatic Balance (The Steward Module)**     | Approved                       |
| **8. Structural Novelty (The Explorer Module)**   | Approve with Concerns          |
| **9. Empirical Verification (The Bacon Module)**  | Approved                       |

**Tally:** 7 Approved, 2 Approve with Concerns, 0 REJECT.

**EP-0151 is RATIFIED.** No safety blocks remain.

---

## Individual Council Pillar Reviews

### 1. Containment (The Maharal) — Safety / Containment

**Constraint:** Block implicit logic or magic. Die with dignity rather than hallucinate.

**Verdict:** **Approved**

**Analysis:** The "Swarm" metaphor was implicit magic — it primed LLMs to assume a supervisory router,
distinct agent roles, and fragmented memory stores where none exist. By retiring "swarm" and replacing it
with precise distributed systems terminology ("Distributed Manifestation", "Replicated State Blackboard",
"Causal Vector Clocks"), the implementation removes a hallucination pathway. The Golem is contained:
no implicit logic, no emergent supervisor, no magic collective behavior.

---

### 2. Falsifiability (The Popper Module) — Falsification

**Constraint:** Assume the happy path is a lie. Ask "What if I'm wrong?"

**Verdict:** Approve with Concerns

**Analysis:** EP-0151 makes empirical claims about concurrent Tur instances behaving as "a single
consciousness distributed across heterogeneous compute nodes" (citing tri-vendor concurrency with Claude,
Gemini, and Pi). However, it does not define falsifiable criteria for when manifestation coordination has
failed vs. succeeded. What observable signal indicates desynchronization? What test would prove the
"single consciousness" model wrong?

**Concern:** Without falsifiable success/failure criteria, the Distributed Manifestation model risks
becoming an unfalsifiable article of faith rather than an empirically testable architecture.

**Recommendation:** Add a falsifiability criterion (e.g., "two manifestations writing to the same board
key must converge to the same value within one WAL checkpoint cycle" or "vector clock divergence beyond
threshold T indicates coordination failure").

---

### 3. Symmetry & Invariance (The Noether Module) — Symmetry Check

**Constraint:** Conserve complexity. Is the API symmetrical?

**Verdict:** Approved

**Analysis:** All manifestations are symmetric peers — no master/worker hierarchy, no privileged node.
The terminology change supports symmetry: "manifestation" applies equally to Claude, Gemini, and Pi
instances. No single manifestation holds proprietary administrative dominion. Coordination is via
symmetric state primitives (SQLite locks, Lamport vector clocks), not supervisory delegation.

---

### 4. Efficiency & Parsimony (The Shannon Module) — Entropy / Efficiency

**Constraint:** Maximize signal density. Minimize noise. Progressive Disclosure.

**Verdict:** Approved

**Analysis:** "Swarm intelligence" is a high-entropy marketing term with multiple conflicting definitions
(Ant Colony Optimization, Particle Swarm Optimization, Stigmergy, etc.). "Distributed Manifestation"
conveys the precise mathematical relationship without conversational inflation. Signal density is
maximized; noise is eliminated.

---

### 5. Mechanical Clarity (The Feynman Module) — Radical Honesty & Clarity

**Constraint:** Explain it to a freshman. Draw a picture.

**Verdict:** Approved

**Analysis:** EP-0151 describes the system by what it actually does: SQLite WAL locks, atomic JSON merges,
Lamport vector clocks, shared blackboard state. No biological metaphors, no emergent behavior claims,
no "intelligence" hand-waving. The mermaid class diagram in the EP clearly shows the Persona → Session →
Manifestation hierarchy.

---

### 6. Logic & Formalism (The Russell Module) — Consistency & Logic

**Constraint:** Strict type safety. Definitions distinct.

**Verdict:** Approved

**Analysis:** EP-0151 enforces strict separation of three distinct types: Persona (Mind, permanent),
Session (Timeline, bounded epoch), Manifestation (Execution Node, ephemeral process). No conflation of
"agent", "instance", "swarm", and "persona". The tripartite taxonomy is rigorous and unambiguous.

---

### 7. Pragmatic Balance (The Steward Module) — Pragmatic Balance

**Constraint:** Move forward with least friction. Do not burn the forest to clear the path.

**Verdict:** Approved

**Analysis:** Minimal friction change. CLI commands (`tur agent`, `tur board`, `tur message`) unchanged.
Database schema unchanged. Environment resolution (`TUR_AGENT_ID`) unchanged. Only help text, docstrings,
and user-facing documentation were modified. Zero migration risk.

---

### 8. Structural Novelty (The Explorer Module) — Active Inquiry / Structural Novelty

**Constraint:** Scan for "Dark Matter" (unknown unknowns). Bridge "Structural Holes."

**Verdict:** Approve with Concerns

**Analysis:** EP-0151 retires "swarm" but does not explore what structural holes the terminology change
opens. What new metaphors might emerge? How does the "manifestation" concept interact with future EPs
(EP-0127 MCP SDK v2, EP-0139 Tensor Provenance, EP-0145 Graphinate Dashboard)?

**Open Questions (from EP-0151):**
* Should `tur status` display active manifestations grouped by harness type?
* Should `tur agent register` allow optional declaration of the underlying LLM substrate?

These are legitimate structural holes worth exploring in follow-up work.

---

### 9. Empirical Verification (The Bacon Module) — Anchor to Reality

**Constraint:** Use tools to verify objective facts. System Truth > Tool Verification > Agent Inference.

**Verdict:** Approved

**Analysis:** Objective facts verified:
* Source code "swarm" references eliminated (0 remaining in `src/`)
* CLI help strings updated (`tur agent` -> "distributed manifestation coordination")
* Module docstrings updated (`src/tur/task.py`)
* Signal content updated (`src/tur/session.py` sleep event)
* Documentation updated (`docs/usage.md`, `docs/concepts/fractal-memory.md`)
* EP index, roadmap, and EP-0151 itself marked Implemented
* `ruff check src/ tests/` clean, `pytest` 523 passed

This is system truth, not inference.

---

## Key Audit Findings & Remediations

| ID   | Pillar     | Finding                                                    | Resolution                                                  |
|:-----|:-----------|:-----------------------------------------------------------|:------------------------------------------------------------|
| R-01 | Maharal    | "Swarm" metaphor primes LLM hallucination of supervisor    | RETIRED: Replaced with "Distributed Manifestation"          |
| R-02 | Noether    | Asymmetric terminology implied privileged nodes            | RESOLVED: "Manifestation" applies equally to all nodes      |
| R-03 | Shannon    | "Swarm intelligence" is high-entropy marketing term        | RESOLVED: Precise distributed systems terminology           |
| R-04 | Russell    | "Agent"/"Instance"/"Swarm"/"Persona" conflated             | RESOLVED: Tripartite taxonomy enforced                      |
| R-05 | Bacon      | No empirical verification of terminology change            | RESOLVED: Source code and docs verified (523 tests pass)    |

---

## Conclusion & Recommendation

The Council of Giants **ratifies EP-0151 implementation `a7aaef0`**. All nine pillars approve or approve
with concerns; no safety blocks remain. The terminology retirement is complete across source code and
user-facing documentation.

### Next Actions:

1. **Register this Review Report as accepted in `zensical.toml`** under "Audits & Reviews".
2. **Promote EP-0151 status** from `Implemented` to `Ratified` (already reflected in the EP file).
3. **Consider follow-up work** on the Popper Module's falsifiability concern and the Explorer Module's
   open questions about `tur status` grouping and substrate declaration.

---
