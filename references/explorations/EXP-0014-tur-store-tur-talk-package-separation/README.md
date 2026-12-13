# EXP-0014: Tur-Store / Tur-Talk Package Separation

| Field           | Value                                                                                              |
|:----------------|:---------------------------------------------------------------------------------------------------|
| **EXP**         | 0014                                                                                               |
| **Title**       | Tur-Store / Tur-Talk Package Separation                                                            |
| **Author**      | Eran Rivlis, Ariel                                                                                 |
| **Status**      | Concluded                                                                                          |
| **Type**        | Architectural & Research Exploration                                                               |
| **Created**     | 2026-12-13                                                                                         |
| **Updated**     | 2026-12-13                                                                                         |
| **Related EPs** | [EP-0001](../../docs/proposals/EP-0001-project-boundaries.md), [EP-0123](../../docs/proposals/EP-0123-reactive-signal-delivery.md) |

---

## 1. Abstract & Context

During the implementation of EP-0127 (MCP SDK v2 Migration) and EP-0123 (Reactive Signal Delivery), the question
arose whether Tur's **signal delivery layer** (Tier 1 resource notifications + Tier 2 conditional MCP sampling) and its
**storage layer** (SQLite session databases, vector clocks, Merkle hashing, OKF persistence) should be extracted into
standalone packages: `tur-store` and `tur-talk`.

The core question:

> Can `tur-store` (storage) and `tur-talk` (communication/signal delivery) be cleanly separated as independently
> versioned, independently installable Python packages, or are they architecturally entangled with Tur's core
> (persona state, L1/L2 memory, MCP server) such that extraction would create more coupling than it removes?

## 2. Exploration & Options Analysis

### Option A: Status Quo (No Extraction)

Keep `tur-session`, `tur-memory`, `tur-mcp_server`, and signal delivery logic all within the single `tur` package.

**Pros:**
- Zero circular dependency risk — all imports stay within one package
- Zero packaging overhead — one `pyproject.toml`, one `uv.lock`, one CI matrix
- No abstraction tax — signal logic can directly import `tur.session`, `tur.locking`, `tur.vector_clock`, `tur.memory`
- Simplest deployment and testing model

**Cons:**
- Communication layer is not independently reusable outside of Tur
- Signal delivery logic (~400 lines) cannot be used by other projects without adopting all of Tur
- Core package is larger than necessary for users who only need `tur wake` / `tur learn` / `tur recall`

### Option B: Extract `tur-store` as a Standalone Package

Extract `session.py`, `memory/`, `models.py`, `locking.py`, `paths.py`, `vector_clock.py`, `text.py`, `user.py` into a
separate `tur-store` package.

**Pros:**
- Storage layer could be reused by non-Tur projects needing Merkle content-addressed state
- Core `tur` package would be smaller for consumers who don't need storage internals

**Cons:**
- `session.py` imports from **8 different Tur modules** (`tur.locking`, `tur.memory`, `tur.models`, `tur.paths`,
  `tur.persona`, `tur.text`, `tur.user`, `tur.vector_clock`)
- Extracting `session.py` means extracting ~70% of `tur` just to get the ~20% that signal logic needs
- Would create circular import risk: `tur-talk` → `tur-store` → ? → `tur-talk`
- Another package to version, publish, pin, and CI-test

### Option C: Extract `tur-talk` as a Standalone Package (Signal Delivery Only)

Extract just the signal watcher, `SignalDeliveryState`, Tier 1 resource notifications, and Tier 2 conditional MCP
sampling into `tur-talk`.

**Pros:**
- Communication protocol could be reused by other projects needing inter-manifestation signaling
- Smaller surface area than `tur-store`

**Cons:**
- Signal logic depends on `tur.session.get_signals_since`, SQLite WAL, busy_timeout, foreign_keys — cannot be extracted
  without pulling in the full session/database layer
- Would require abstract interfaces or callback protocols to avoid circular imports
- ~400 lines extracted is not enough to justify a separate published package

### Option D: Internal Module Separation (No Package Split)

Keep everything in `tur` but reorganize `src/tur/` into internal subpackages:

```
src/tur/
├── store/          # session.py, memory/, models.py, locking.py, paths.py, vector_clock.py
├── talk/           # signal watcher, SignalDeliveryState, Tier 1/2 delivery (imports from tur.store)
├── cli/            # agent.py, admin.py
└── mcp_server.py   # imports from tur.store and tur.talk
```

**Pros:**
- Code organization without packaging overhead
- Clear module boundaries within a single package
- Zero versioning, publishing, or CI complexity
- Easy to refactor as dependencies become clearer

**Cons:**
- No independent versioning of communication vs. storage
- Still one `pyproject.toml`, one `uv.lock`

---

## 3. Architectural Synthesis & Constraint Alignment

### Constraint Mapping

| Constraint | Application to This Exploration |
|------------|---------------------------------|
| **EP-0001 (Project Boundaries)** | Core vs. Periphery separation — `tur-talk` is periphery to `tur-store`'s core, but the coupling is too deep for clean separation |
| **EP-0003 (Policy vs. Mechanism)** | The communication layer is mechanism (SQLite, vector clocks, MCP sampling); Tur's persona is policy — clean separation is philosophically aligned but technically difficult |
| **EP-0004 (Command Grammar)** | Signal delivery is part of the canonical command grammar; extraction would fragment the grammar |
| **Shannon (Efficiency)** | ~400 lines of signal logic is not enough to justify a separate package's deployment overhead |
| **Golem (Containment)** | Extracting storage would expose internal SQLite schema and locking primitives, breaking Tur's boundary containment |

### Key Architectural Findings

1. **`tur/session.py` is the linchpin** — It imports from `tur.locking`, `tur.memory`, `tur.models`, `tur.paths`, `tur.persona`, `tur.text`, `tur.user`, and `tur.vector_clock`. Any extraction of signal logic must either pull in 80% of Tur or build fragile abstraction layers.

2. **The signal watcher is not self-contained** — `_signal_watcher_loop` calls `get_signals_since()` which queries SQLite with WAL mode, busy_timeout, and foreign_keys configured by Tur's `get_db_connection()`. A standalone `tur-talk` would need to either replicate this DB setup or accept a callback interface.

3. **No external consumer exists yet** — No external project has expressed a need for "inter-manifestation signal delivery with Lamport vector clocks and MCP sampling" as a standalone library. The YAGNI principle applies.

4. **EP-0001 (Project Boundaries)** — Tur's Core is the state engine (persona, memory, session). The MCP server and CLI are Periphery. The signal watcher lives in the MCP server (Periphery), which is the correct architectural layer for it.

## 4. The Verdict / Actionable Design

### Decision: Do Not Extract `tur-store` or `tur-talk` as Standalone Packages

**Rationale:** The communication and storage layers are architecturally entangled with Tur's core. Extraction would create more coupling (through abstract interfaces) than it removes, and the ~400 lines of signal logic do not justify a separate published package.

### Recommended Action: Internal Module Separation

Instead of publishing separate packages, reorganize `src/tur/` into internal subpackages:

```
src/tur/
├── store/          # session.py, memory/, models.py, locking.py, paths.py, vector_clock.py
├── talk/           # signal watcher, SignalDeliveryState, Tier 1/2 delivery (imports from tur.store)
├── cli/            # agent.py, admin.py
└── mcp_server.py   # imports from tur.store and tur.talk
```

This provides:
- Clear module boundaries within a single package
- Zero versioning, publishing, or CI complexity
- Easy future extraction if an external consumer emerges
- No circular import risk (all within one package)

### Immediate Next Steps (None Required)

No code changes are required. The current architecture is sound:
- Signal delivery lives in `tur.mcp_server` (Periphery), correctly separated from Tur's Core (session/memory/persona)
- The `[algebra]` optional extra (EP-0139) already demonstrates Tur's pattern of optional, zero-bloat-core dependencies
- If EP-0145 (Graphinate Dashboard) or EP-0150 (Chaos Engineering) need to consume signals externally, revisit this exploration at that time

## 5. Related Enhancement Proposals & Artifacts

| EP | Title | Relationship |
|:---|:---|:---|
| [EP-0001](../../docs/proposals/EP-0001-project-boundaries.md) | Project Boundaries (Core vs. Periphery) | Governs core vs. periphery separation |
| [EP-0123](../../docs/proposals/EP-0123-reactive-signal-delivery.md) | Reactive Signal Delivery | The feature whose delivery layer was considered for extraction |
| [EP-0127](../../docs/proposals/EP-0127-mcp-sdk-v2-migration.md) | MCP SDK v2 Migration | Completed migration that motivated this exploration |
| [EP-0139](../../docs/proposals/EP-0139-tensor-algebraic-provenance-and-simplicial-homology.md) | Tensor-Algebraic Provenance | Introduced `[algebra]` optional extra — precedent for optional deps |
| [EP-0145](../../docs/proposals/EP-0145-graphinate-topology-visualizer-and-mermaid-dashboard.md) | Graphinate Topology Visualizer | Potential future consumer of signal delivery |
| [EP-0150](../../docs/proposals/EP-0150-adversarial-chaos-engineering-and-swarm-stress-fuzzing.md) | Adversarial Chaos Engineering | Potential future consumer of signal delivery |

### Bundled Artifacts

| File | Description |
|:---|:---|
| `raw/exploration-notes.md` | Raw transcript of the exploration discussion |
