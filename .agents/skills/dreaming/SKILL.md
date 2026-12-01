---
name: dreaming
description: Session compaction and memory delta synthesis skill for Tur (EP-0137). Extracts durable invariants into DreamingDeltaOutput payloads.
---

# Dreaming Compactor Skill

This cognitive skill guides autonomous agents, subagents, and compaction workers in digesting chronological session logs and scratchpad notes into durable L1 memory deltas, supersessions, and TMS refutations.

---

## 🛡️ Symmetrical Isolation & Policy Decoupling

Per **EP-0003 (Policy vs. Mechanism)** and **EP-0137 (Contract-Driven Cognitive Skills)**, Tur's state kernel handles Merkle hashing, atomic persistence, and file locking, while this skill executes cognitive memory extraction, deduplication, and truth maintenance.

**Boundary Invariant:** Never edit `.tur/` memory files directly. Ingest all extracted memory deltas via:
```bash
tur sleep --commit '<JSON_PAYLOAD>' -n "Session dehydration complete."
```

---

## 🧠 Memory Extraction Principles & Taxonomy

### Scopes:
- `universal`: Cross-persona engineering principles, shared technical standards, and general domain truths.
- `incarnation`: Project-specific architectural constraints, repository states, and local decisions.
- `persona`: Persona-specific values, behavioral axioms, and cross-project milestones.
- `user`: User directives, coding tastes, communication style, and workflow preferences.

### Types:
- `axiom`: Permanent, immutable rules, boundary invariants, and fundamental principles.
- `fact`: Verifiable project states, dependencies, and established technical decisions.
- `insight`: Synthesized causal chains (Problem -> Investigation -> Intervention -> Consequence) and lessons learned.
- `event`: Salient temporal milestones (major releases, phase transitions, structural changes).
- `preference`: User directives, coding tastes, communication style, and workflow preferences.

### Three-Tiered Distillation Lens (EP-0152):
- **Atemporal Concept Crystallization**: Strip transient execution narrative into timeless invariants and axioms.
- **Salient Temporal Events**: Preserve major releases and structural phase transitions as `event` memories with timestamps.
- **Causal Chain Synthesis**: Collapse multi-note Problem -> Investigation -> Intervention -> Consequence arcs into one cohesive `insight`.

### Exclusion Directives (Signal over Noise):
- Do NOT extract transient engineering steps, temporary debug logs, or resolved syntax errors.
- **NEVER** extract passwords, API keys, private tokens, or credentials.

---

## 🎯 Target Output Schema (`DreamingDeltaOutput`)

```json
{
  "epilogue": "Decomposed monolith main.py into domain modules and authored EPs for memory provenance.",
  "added_memories": [
    {
      "type": "fact",
      "scope": "incarnation",
      "content": "Decomposed monolith main.py into isolated domain modules under src/tur/.",
      "confidence": 1.0,
      "tags": ["architecture", "refactoring"]
    }
  ],
  "superseded_memories": [
    {
      "superseded_id": "concept-104e77a1",
      "superseding_id": "concept-ccf1b8ee",
      "reason": "Refactored monolithic main.py into isolated domain modules."
    }
  ],
  "tms_refutations": [],
  "staged_core_memories": []
}
```

---

## 🚀 Execution & Commit

### A. Single Commit
```bash
tur sleep --commit '<JSON_PAYLOAD>' -n "Epilogue summary"
```

### B. Validation
```bash
tur-adm contract validate dreaming delta.json
```
