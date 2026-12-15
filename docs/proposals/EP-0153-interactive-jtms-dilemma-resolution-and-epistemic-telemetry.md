---
title: "EP-0153: Interactive JTMS Dilemma Resolution and Automated Epistemic Telemetry"
description: "Defines explicit CLI/MCP workflows for settling conditioned JTMS dilemmas and an automated telemetry pipeline for computing memory falsification resistance scores."
icon: lucide/git-branch
status: draft
---

# EP-0153: Interactive JTMS Dilemma Resolution and Automated Epistemic Telemetry

| Field | Value |
| :--- | :--- |
| **EP** | 0153 |
| **Title** | Interactive JTMS Dilemma Resolution and Automated Epistemic Telemetry |
| **Author** | Eran Rivlis, Ariel |
| **Sponsor** | Eran Rivlis |
| **Delegate** | The Council of Giants (Explorer, Popper & Steward Modules) |
| **Status** | Draft |
| **Type** | Standards Track |
| **Created** | 2026-12-14 |
| **Updated** | 2026-12-14 |

## Abstract

This proposal closes two unbuilt interactive cognitive lifecycles identified during the [REV-0014](../reviews/REV-0014-post-v0.17.0-council-audit.md) audit of [EP-0122](EP-0122-algebraic-meditation-consensus.md) and [EP-0138](EP-0138-dynamic-epistemic-elevation-and-principle-crystallization.md): (1) an explicit CLI and MCP workflow for inspecting and resolving conditioned Justification-Based Truth Maintenance System (JTMS) dilemmas with downstream label propagation, and (2) an automated, deterministic telemetry pipeline that updates `corroboration_count`, `refutation_count`, `degree_centrality`, and `falsification_resistance_score` ($\Phi$) during recall, dreaming, TMS evaluation, and introspection.

## Motivation

Both EP-0122 and EP-0138 established strong data structures and mathematical foundations, but left their operational feedback loops incomplete:

1. **Permanent JTMS Dilemmas (EP-0122 Structural Hole):** When `apply_jtms_containment` detects a contradiction between manifestations, it demotes conflicting assertions to `status='conditioned'` and creates an `OpenQuestion` dilemma node surfaced on every `tur wake`. However, Tur provides **no command or MCP tool** to resolve a dilemma, accept or refute a branch, propagate `IN`/`OUT` status to dependent L2 nodes, or retire the `OpenQuestion`. Dilemmas accumulate indefinitely.
2. **Static Zero $\Phi$ Scores (EP-0138 Structural Hole):** `Memory` defines `corroboration_count`, `refutation_count`, `degree_centrality`, and `falsification_resistance_score` ($\Phi$), and `tur.evolution.compute_phi()` uses them to evaluate elevation eligibility ($\Phi \ge 50.0$ for Principle staging). Yet no subsystem in Tur writes or increments these fields, so $\Phi(m) \equiv 0.0$ for every real memory unless manually fabricated.

Decoupling these two net-new workflows into a dedicated Standards Track EP keeps `v0.18.0` focused on core bug remediation while providing a clean, testable specification for the next feature cycle.

## Rationale

- **Explorer & Steward Balance:** Separating net-new interactive lifecycles from `REV-0014` bug fixes prevents scope creep during release hardening while ensuring the structural holes are formally designed rather than forgotten.
- **Falsifiability (Popper):** Cross-checking JTMS contradiction status before allowing $\Phi \ge 50.0$ Principle staging directly addresses the Popper concern recorded in `REV-0013` (preventing correlated noise or contested assertions from crystallizing into constitutional principles).
- **Symmetry (Noether):** Every cognitive inspection and resolution primitive is mirrored across the Python engine (`tur.memory` / `tur.evolution`), Tier 2 CLI (`tur memory ...`), and MCP server (`tur-mcp`), while sovereign constitutional approval remains strictly isolated in `tur-adm`.
- **Containment (Maharal):** All dilemma resolutions and telemetry updates remain deterministic, lock-protected, Merkle-auditable, and non-destructive to historical provenance.

## Specification

### 1. Interactive JTMS Dilemma Resolution Lifecycle

#### 1.1 Data & Propagation Contract

Each `OpenQuestion` dilemma node references its competing branch node IDs (`branch_ids`) and their `JustifiedAssertion` records (`in_list`, `out_list`). Resolving a dilemma supports four explicit resolution modes:

- `accept` (`--winner <node_id>`): Marks the chosen branch `status='active'` (`IN`), marks competing branch(es) `status='refuted'` (`OUT`) via apophatic refutation, and propagates `OUT`/`CONDITIONED` to downstream dependent nodes whose `in_list` depends on a refuted branch.
- `refute-all`: Marks all competing branches `status='refuted'` (`OUT`) and cascades invalidation.
- `coexist` (`--scope-note <reason>`): Restores branches to `status='active'` with distinct contextual scopes (for false-positive lexical contradictions), removes the spurious `contradicts` edge, and records the disambiguation rationale.
- `defer`: Keeps the dilemma open while recording an explicit deferral note and snooze horizon.

Every resolution appends a signed provenance audit note to the dilemma node and transitions the `OpenQuestion` node to `status='resolved'` (archived from active `wake()` injection) unless `mode == 'defer'`.

#### 1.2 CLI & MCP Interface

| Operation | Tier 2 CLI (`tur`) | MCP Tool (`tur-mcp`) |
| :--- | :--- | :--- |
| List open dilemmas | `tur memory dilemmas [--all] [--json]` | `list_dilemmas(include_resolved: bool = False)` |
| Resolve a dilemma | `tur memory resolve-dilemma <dilemma_id> --mode <accept\|refute-all\|coexist\|defer> [--winner <node_id>] [--reason <text>]` | `resolve_dilemma(dilemma_id, mode, winner_id=None, reason=None)` |

### 2. Automated Epistemic Elevation Telemetry Pipeline

#### 2.1 Deterministic Signal Sources

To replace static zero values with grounded, auditable metrics, Tur updates `Memory` elevation telemetry deterministically at four lifecycle hooks:

1. **Corroboration (`corroboration_count`):** Incremented when:
   - Dreaming (`sleep`) or `learn` observes an independent assertion semantically corroborating an existing active memory from a distinct session or manifestation (deduplicated per `(session_id, agent_id)` so repeated reads in one turn cannot inflate $\Phi$).
   - A JTMS dilemma resolution selects a branch backed by the memory (`mode='accept'`).
2. **Refutation (`refutation_count`):** Incremented when:
   - Active TMS (`EP-0134`), `learn --supersedes`, or apophatic refutation (`EP-0122`) refutes or supersedes the memory or its derived L2 concept.
   - A JTMS dilemma resolution refutes the memory's branch.
3. **Graph Centrality (`degree_centrality`):** Recomputed during `run_introspection()` and `run_meditation_sync()` from the L2 cognitive map (`nx.degree_centrality(graph)` mapped back to backing L1 memory IDs via provenance links), normalized to `[0.0, 1.0]`.
4. **Falsification Resistance Score ($\Phi$):** Recomputed via `compute_phi(memory)` whenever any of the three inputs changes, and persisted cleanly in OKF frontmatter.

#### 2.2 JTMS Contradiction Gate Before Principle Crystallization

`evaluate_elevation()` is extended to inspect the L2 graph for active unresolved JTMS dilemmas or `status='conditioned'` / `status='refuted'` concepts linked to the candidate memory:

- Any memory linked to an active unresolved JTMS dilemma is **blocked** from automatic Principle eligibility (`eligible=False`, `reason='active_jtms_dilemma'`) regardless of $\Phi$.
- Candidates clearing both $\Phi \ge 50.0$ and the JTMS gate are surfaced via a dedicated inspection surface.

#### 2.3 CLI & MCP Inspection Surface

| Operation | Tier 2 CLI (`tur`) | MCP Tool (`tur-mcp`) |
| :--- | :--- | :--- |
| Inspect elevation candidates | `tur memory elevation-candidates [--min-phi <float>] [--json]` | `list_elevation_candidates(min_phi: float = 10.0)` |

Sovereign human ratification remains exclusively under `tur-adm persona pending-principles` and `tur-adm persona approve-principle <id>`.

## Backwards Compatibility

- **Additive Only:** Existing `Memory` OKF files without telemetry fields default cleanly to `corroboration_count=0`, `refutation_count=0`, `degree_centrality=0.0`, `falsification_resistance_score=0.0`.
- **Legacy Dilemmas:** Existing `OpenQuestion` dilemma nodes created by `EP-0122` remain discoverable by `tur memory dilemmas` via `type == 'OpenQuestion'` and `jtms_dilemma == True`.
- **No Constitutional Auto-Mutation:** Agents can inspect candidates and stage proposals, never self-ratify principles.

## How to Teach This / Documentation Plan

- Document `tur memory dilemmas`, `tur memory resolve-dilemma`, and `tur memory elevation-candidates` in `docs/usage.md` and `.agents/skills/tur/SKILL.md`.
- Update `docs/concepts/algebraic-meditation.md` with the complete dilemma resolution state machine (including Mermaid diagram).
- Update `docs/proposals/EP-0122-algebraic-meditation-consensus.md` and `docs/proposals/EP-0138-dynamic-epistemic-elevation-and-principle-crystallization.md` with cross-references to `EP-0153`.

## Reference Implementation

To be implemented after `REV-0014` Waves 1–4 complete across:
- `src/tur/memory/consensus.py` (or refactored `src/tur/memory/jtms.py`): `list_dilemmas()`, `resolve_dilemma()`, downstream label propagation.
- `src/tur/evolution.py`: telemetry update hooks, JTMS gate in `evaluate_elevation()`, `list_elevation_candidates()`.
- `src/tur/cli/agent.py` & `src/tur/mcp_server.py`: symmetric CLI/MCP bindings.

## Rejected Ideas

1. **Automatic LLM-Driven Dilemma Resolution During `sleep()`:** Rejected (Maharal / Popper). Silent auto-resolution of contradictions risks hallucinated consensus; dilemmas require explicit attribution and auditability.
2. **Incrementing `corroboration_count` on Every `recall()` Hit:** Rejected (Popper). High retrieval frequency measures popularity or prompt centrality, not epistemic falsification resistance; corroboration must require independent observational confirmation across distinct sessions or manifestations.
3. **Bundling This Work Into `REV-0014` Hotfix Commits:** Rejected (Steward). Mixing net-new interactive CLI/MCP surfaces with P0 runtime bug remediation delays release stabilization and obscures review boundaries.

## Open Questions

- [ ] Should `corroboration_count` weight corroborations from distinct model substrates / harness manifestations higher than same-harness cross-session corroborations?
- [ ] Should `coexist` resolutions persist an explicit negative-contradiction pair cache so subsequent `run_meditation_sync()` runs never re-flag the same pair?
- [ ] Should decayed Axioms with `refutation_count > corroboration_count` emit an explicit demotion recommendation in `tur memory elevation-candidates`?

## Change Log

* **2026-12-14:**
    * Initial Draft separating unbuilt interactive JTMS dilemma resolution and automated $\Phi$ telemetry from `REV-0014` release hardening.
