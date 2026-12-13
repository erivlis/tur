---
description: Algebraic consensus over L2 Cognitive Maps using N[X] provenance semirings, CRDT join semilattices, Doyle JTMS contradiction containment, and apophatic boundary invariants.
icon: lucide/git-merge
---

# Algebraic Meditation Consensus

When multiple parallel manifestations of the same persona operate concurrently within a session and transition to idle via `tur tired` (or MCP `tired()`), their staged discoveries must be reconciled into a single L2 Cognitive Map (`knowledge_graph.yaml` and OKF `concepts/*.md`).

Defined by [EP-0122](../proposals/EP-0122-algebraic-meditation-consensus.md) and implemented in `src/tur/memory/consensus.py`, **Meditation Sync** replaces majority voting, timestamp last-write-wins (LWW), and unstructured LLM text merges with four deterministic algebraic structures.

## 1. The $\mathbb{N}[X]$ Provenance Semiring

Every node and edge in the L2 Cognitive Map carries a serialized polynomial `ProvenancePolynomial` over manifestation indeterminates $X$:

- **Disjunction ($\oplus$):** Independent derivations from distinct manifestations sum their monomials ($A \oplus B$). Shared discoveries across independent harnesses reinforce belief rather than creating duplicate nodes.
- **Conjunction ($\otimes$):** Sequential causal derivations multiply monomials ($A \otimes B$), recording multi-step lineage across manifestations.
- **Multiplicative Identity ($1$):** Neutral baseline premise.
- **Absorbing Zero ($0$):** Refutation annihilator ($0 \otimes P = 0$), collapsing falsified premises and their dependent branches while copying prior lineage into `historical_provenance`.

In storage (`knowledge_graph.yaml` and OKF YAML frontmatter), polynomials serialize deterministically as plain dictionaries (`{"terms": [{"vars": [...], "coeff": int}]}`) so `yaml.safe_load` parses them without custom tags.

## 2. CRDT Join Semilattice (`semilattice_join`)

Localized manifestation subgraphs are merged with `semilattice_join(graph_a, graph_b)`, which satisfies the join-semilattice axioms:

- **Commutativity:** $G_A \sqcup G_B = G_B \sqcup G_A$
- **Associativity:** $(G_A \sqcup G_B) \sqcup G_C = G_A \sqcup (G_B \sqcup G_C)$
- **Idempotence:** $G_A \sqcup G_A = G_A$

For provenance polynomials, the lattice join ($\sqcup$) computes the component-wise maximum of monomial coefficients—matching $\oplus$ for disjoint manifestations while remaining strictly idempotent under replay. Node and edge confidences track per-manifestation scores in `source_confidences` and compute noisy-OR reinforcement:

$$c_{\text{merged}} = 1 - \prod_{h \in H} (1 - c_h)$$

Single-agent discoveries (minority insights) are never attenuated or pruned by majority count, and single-agent sessions degrade transparently ($G_1 \sqcup \emptyset = G_1$).

```mermaid
flowchart LR
    A["Manifestation A\n(c = 0.80, prov = A)"] --> J["semilattice_join (⊔)"]
    B["Manifestation B\n(c = 0.75, prov = B)"] --> J
    J --> M["Unified L2 Node\nprov = A ⊕ B\nc = 1 - (0.20)(0.25) = 0.95"]
    A2["Minority Insight A\n(c = 0.70, prov = A)"] --> J
    J --> M2["Preserved Minority Node\nprov = A, c = 0.70"]
```

## 3. Doyle JTMS Contradiction Containment

When parallel manifestations emit contradictory claims (either via explicit `contradicts` edges, semantic opposition detected by `ContradictionInterceptor`, or conflicting relation types on the same `(u, v)` edge), `apply_jtms_containment` preserves both branches instead of clobbering either claim:

1. Both competing nodes transition to `status: conditioned` and receive symmetric `JustifiedAssertion` records with explicit `(IN, OUT)` premise lists.
2. Conflicting relation types on the same `(u, v)` edge are retained in `edge['jtms_branches']` with `conflict: true`.
3. A deterministic `OpenQuestion` node (`jtms_dilemma: true`) is attached to the competing endpoints with an `Awaiting Empirical Resolution` directive.
4. During `wake()` compilation (`src/tur/compiler.py` and `src/tur/templates/persona.j2`), unresolved dilemma nodes are prioritized in budgeted wakes and rendered with their branch `(IN, OUT)` justifications so the next manifestation can resolve the conflict with an empirical test vector.

```mermaid
flowchart TD
    CA["Claim A (status: conditioned)\nIN: [agent_a] | OUT: [agent_b]"] ---|competes_with| CB["Claim B (status: conditioned)\nIN: [agent_b] | OUT: [agent_a]"]
    CA --> DQ["OpenQuestion (jtms_dilemma: true)\nAwaiting Empirical Resolution"]
    CB --> DQ
    DQ -->|Next wake()| R["Empirical Test Vector\nResolves Branch"]
```

## 4. Apophatic Boundary Preservation & Zero-Annihilator Cascade

Negative invariants—nodes of type `Constraint`, `ApophaticBoundary`, `BoundaryNode`, or nodes originating a `refutes` edge—are protected by `enforce_apophatic_boundaries` and `HebbianGraphDecayer`:

- **Zero-Decay Immunity:** Apophatic nodes receive `decay_rate: 0.0` and are skipped during Hebbian decay and pruning regardless of retrieval frequency or age.
- **Absorbing Zero Refutation (`apply_apophatic_refutation`):** Refuting a target node multiplies its active provenance by $0$ (`annihilated: true`, `status: refuted`, `confidence: 0.0`), cascades $0 \otimes P = 0$ along downstream `depends_on` and `refines` edges (skipping pinned invariants), preserves prior derivation history in `historical_provenance`, and anchors a pinned `ApophaticBoundary` hull node connected via `refutes`.

## 5. CLI & MCP Usage

### Staging Payloads for Meditation Sync

Manifestations stage local discoveries when calling `tired`:

```bash
# CLI: stage a structured graph or memory list payload
tur tired --agent-id agent_alpha --staged-payload '{"nodes": [...], "edges": [...]}'
```

When all registered manifestations in a session are idle, `session.tired_logic` executes `run_meditation_sync`, persists `knowledge_graph.yaml` and OKF `concepts/*.md` atomically under `compaction.lock`, and clears `staged_memories`.

### Inspecting Node Provenance

Inspect any L2 node's $\mathbb{N}[X]$ polynomial, manifestation confidences, JTMS `(IN, OUT)` justifications, and causal neighborhood:

```bash
# Tier 2 canonical command
tur memory provenance <node_id> [--json]

# EP-0122 diagnostic alias
tur inspect-provenance <node_id> [--json]
```

Via MCP (`tur-mcp`), invoke `inspect_provenance(node_id="<node_id>")` to retrieve the same structured provenance report, or `tired(staged_payload="...")` to stage discoveries during multi-manifestation sessions.
