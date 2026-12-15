---
title: "Audits & Reviews"
description: "Index of Council of Giants architectural audits, proposal reviews, and release gate reports for Tur."
icon: lucide/shield-check
---

# Council Audits & Reviews

This index catalogs all Council of Giants architectural audits, proposal reviews, and implementation verification reports stored in `docs/reviews/`.

---

## Chronological Index of Reviews

| Review | Title | Target Scope | Date | Status | Summary |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **[REV-0001](REV-0001-council-audit-report.md)** | [Introspection & Delegation Alignment Audit](REV-0001-council-audit-report.md) | `introspect` CLI/MCP & Harness Delegation | — | **Completed** | Initial 9-pillar alignment audit of `introspect` and Harness Delegation against active EPs and concept docs. |
| **[REV-0002](REV-0002-EP-0113-review-report.md)** | [EP-0113 Core Memory Protocol Review](REV-0002-EP-0113-review-report.md) | [EP-0113](../proposals/EP-0113-core-memory-protocol.md) | 2026-07-12 | **Approved w/ Conditions** | Nine-pillar design review of the Core Memory Protocol and `evolve` surface. |
| **[REV-0003](REV-0003-EP-0122-council-review.md)** | [EP-0122 Algebraic Meditation Consensus Review](REV-0003-EP-0122-council-review.md) | [EP-0122](../proposals/EP-0122-algebraic-meditation-consensus.md) | 2026-08-21 | **Approved** | Pre-implementation design review of Provenance Semirings ($\mathbb{N}[X]$) and JTMS lattices. |
| **[REV-0004](REV-0004-canonical-ontology-and-skill-overhaul.md)** | [Canonical Ontology, Skill Overhaul & Metaphorical Symbiosis](REV-0004-canonical-ontology-and-skill-overhaul.md) | [EP-0126](../proposals/EP-0126-canonical-ontology-and-relational-extensibility.md), `SKILL.md` | 2026-08-22 | **Accepted** | Council audit of canonical ontology enums, skill bundling, and conceptual terminology alignment. |
| **[REV-0005](REV-0005-layer-1-substrate-hardening-review.md)** | [Layer 1 Substrate Hardening Review](REV-0005-layer-1-substrate-hardening-review.md) | [EP-0128](../proposals/EP-0128-os-native-directory-resolution.md), [EP-0129](../proposals/EP-0129-file-locking-architecture.md) | 2026-08-25 | **Accepted** | Design review of OS-native directory resolution (`platformdirs`) and sidecar file locking (`filelock`). |
| **[REV-0006](REV-0006-substrate-hardening-implementation-audit.md)** | [Layer 1 Substrate Hardening Implementation Audit](REV-0006-substrate-hardening-implementation-audit.md) | [EP-0128](../proposals/EP-0128-os-native-directory-resolution.md), [EP-0129](../proposals/EP-0129-file-locking-architecture.md) | 2026-08-26 | **Accepted** | Implementation audit and post-remediation verification of `paths.py` and `locking.py` (259/259 tests). |
| **[REV-0007](REV-0007-EP-0144-council-review.md)** | [EP-0144 Dense Semantic Embeddings Review](REV-0007-EP-0144-council-review.md) | [EP-0144](../proposals/EP-0144-zero-dependency-dense-semantic-embeddings.md) | 2026-09-14 | **Approved** | Nine-pillar audit of ONNX vector retrieval and sparse semantic matching. |
| **[REV-0008](REV-0008-EP-0152-council-review.md)** | [EP-0152 Sovereign Note-Based Dreaming Review](REV-0008-EP-0152-council-review.md) | [EP-0152](../proposals/EP-0152-sovereign-note-based-dreaming-and-session-lifecycle.md) | 2026-12-01 | **Accepted** | Implementation audit and post-remediation ratification of sovereign note-based dreaming and session archival. |
| **[REV-0009](REV-0009-EP-0125-council-review.md)** | [EP-0125 Storage Evolution & Migration Review](REV-0009-EP-0125-council-review.md) | [EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md) | 2026-12-02 | **Reopened** *(by REV-0014)* | Implementation audit of storage schema versioning and migration runner; reopened for lock coordination, `.swap-prev-*` safety, and Stage 4 gaps. |
| **[REV-0010](REV-0010-EP-0123-council-review.md)** | [EP-0123 Reactive Signal Delivery Review](REV-0010-EP-0123-council-review.md) | [EP-0123](../proposals/EP-0123-reactive-signal-delivery.md) | 2026-12-13 | **Reopened** *(by REV-0014)* | Audit of Tier 1/Tier 2 reactive signal delivery; reopened for MCP v2 crash, `tur-adm signal` no-op, inverted anti-cascade guard, and broken watcher tests. |
| **[REV-0011](REV-0011-EP-0151-council-review.md)** | [EP-0151 Distributed Manifestation Review](REV-0011-EP-0151-council-review.md) | [EP-0151](../proposals/EP-0151-distributed-manifestation-architecture.md) | 2026-12-13 | **Reopened** *(by REV-0014)* | Audit of Distributed Manifestation rename and coordination surface; reopened for `task.py` lease/race defects and spec drift. |
| **[REV-0012](REV-0012-EP-0139-council-review.md)** | [EP-0139 Tensor Provenance & Simplicial Homology Review](REV-0012-EP-0139-council-review.md) | [EP-0139](../proposals/EP-0139-tensor-algebraic-provenance-and-simplicial-homology.md) | 2026-12-13 | **Reopened** *(by REV-0014)* | Audit of `tur.algebra`; reopened for reversed `contract()`, vacuous $\beta_2 \equiv 0$, self-loop crash, and `algebrax` core dependency duplication. |
| **[REV-0013](REV-0013-EP-0138-council-review.md)** | [EP-0138 Epistemic Elevation & Principle Crystallization Review](REV-0013-EP-0138-council-review.md) | [EP-0138](../proposals/EP-0138-dynamic-epistemic-elevation-and-principle-crystallization.md) | 2026-12-13 | **Reopened** *(by REV-0014)* | Audit of `tur.evolution`; reopened for broken `approve-principle` frontmatter persistence, lost staged metadata, and dead $\Phi$ fields. |
| **[REV-0014](REV-0014-post-v0.17.0-council-audit.md)** | [Post-v0.17.0 Comprehensive Release Gate Audit](REV-0014-post-v0.17.0-council-audit.md) | `v0.17.0..57675f4` (19 commits) | 2026-12-13 | **REJECT / HOLD** | Nine-pillar empirical release gate audit uncovering 13 P0, 15 P1, and 9 P2 findings across all post-`v0.17.0` changes. |
