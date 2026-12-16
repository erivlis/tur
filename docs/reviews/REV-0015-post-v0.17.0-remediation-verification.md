---
title: "REV-0015: Council Re-Verification — Post-v0.17.0 Remediation & EP-0050 Release Gate Audit"
description: "Independent EP-0050 verification audit of Waves 1–4 remediation commits (57675f4..70fc7ca + gate closure) addressing all 13 P0 blockers from REV-0014."
icon: lucide/shield-check
status: verified-pending-ratification
---

# Council Review Report: REV-0015 (Post-v0.17.0 Remediation & Release Gate Re-Verification)

| Review Metadata | Value |
| :--- | :--- |
| **Target Scope** | Remediation Waves 1–4 (`57675f4..70fc7ca`: commits `2304a9f`, `b6ef92e`, `66b5a22`, `ccd9f48`, `70fc7ca`; 59 files, `+3,883 / -1,394`) + mechanical gate closure (`EP-0152`, `EP-0123`, `mcp_server.py`, `admin.py`) |
| **Baseline Superseded** | [REV-0014](REV-0014-post-v0.17.0-council-audit.md) (13 P0 blockers, 15 P1, 9 P2) |
| **Subsystems Re-Verified** | [EP-0119](../proposals/EP-0119-persona-centric-introspection.md), [EP-0122](../proposals/EP-0122-algebraic-meditation-consensus.md), [EP-0123](../proposals/EP-0123-reactive-signal-delivery.md), [EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md), [EP-0127](../proposals/EP-0127-mcp-sdk-v2-migration.md), [EP-0138](../proposals/EP-0138-dynamic-epistemic-elevation-and-principle-crystallization.md), [EP-0139](../proposals/EP-0139-tensor-algebraic-provenance-and-simplicial-homology.md), [EP-0151](../proposals/EP-0151-distributed-manifestation-architecture.md), [EP-0152](../proposals/EP-0152-sovereign-note-based-dreaming-and-session-lifecycle.md), [EP-0050](../proposals/EP-0050-independent-verification-and-release-gates.md) |
| **Review Date** | 2026-12-16 |
| **Review Body** | The Council of Giants (9 Competing Philosophical Modules) |
| **Independent Auditor** | Isolated Clean-Context Verification Auditor (`fe365d20-dcf8-45ea-a209-749f68338523`) + EP-0050 Gate Re-Verification |
| **Status** | **VERIFIED — PENDING SOVEREIGN RATIFICATION (EP-0050 Section 1.2)** |

---

## Executive Summary

Following the release hold issued in [REV-0014](REV-0014-post-v0.17.0-council-audit.md), four remediation waves (`2304a9f`, `b6ef92e`, `66b5a22`, `ccd9f48`, `70fc7ca`) were executed and independently audited under [EP-0050](../proposals/EP-0050-independent-verification-and-release-gates.md) by a fresh, read-only verification auditor (`fe365d20-dcf8-45ea-a209-749f68338523`) with zero shared author context.

1. **All 13 P0 blockers (`P0-01` through `P0-13`) are empirically verified as PASS** against live installed SDKs (`mcp==2.3.0`, `algebrax==0.20.0`), real SQLite timestamp/WAL paths, Pydantic `StrictInt` validation, and clean-room optional-extra import isolation.
2. **EP-0050 mechanical gate enforcement caught two remaining exit-code-1 blockers at `70fc7ca`:**
   - `validate_ep.py --all` failed on `EP-0152` (missing `## Reference Implementation`) and warned on `EP-0123` (`frontmatter: Implemented` vs `table: Draft`).
   - `ty check src/ tests/` exited `1` due to 4 `warning[deprecated]` diagnostics on `ctx.info(...)` (SEP-2577) in `src/tur/mcp_server.py`.
3. **Both mechanical gate blockers were remediated and re-verified:** all **6 / 6 EP-0050 Section 2 release gates** now exit `0` (`602 passed` in `pytest`, `0` `ruff` issues, `0` `C901` violations, `90/90` files formatted, `0` `ty` diagnostics, `0` `zensical` broken links, and `61/61` EPs valid).

!!! info "EP-0050 Section 1 Anti-Self-Ratification Notice"
    Per [EP-0050 Section 1.1–1.2](../proposals/EP-0050-independent-verification-and-release-gates.md), this report records independent empirical verification and sets status to **`Verified — Pending Sovereign Ratification`**. Final ratification of `REV-0015` and lifting the `REV-0014` release hold require explicit sign-off by the human Architect (Eran Rivlis).

---

## 1. EP-0050 Section 2 Mechanical Release Gates

All six mandatory gates were executed live. The table below captures the initial independent audit at `70fc7ca` and the post-closure verified result:

| # | Gate | Command | At `70fc7ca` | Post-Closure Result | Exit |
| :-: | :--- | :--- | :---: | :--- | :---: |
| 1 | **Test Suite** | `uv run --no-sync pytest -n auto -q` | `602 passed` (41.56s) | **PASS** — `602 passed` | `0` |
| 2 | **Linter & Complexity** | `uv run --no-sync ruff check src/ tests/` & `--select C901 src/` | `0` violations | **PASS** — `All checks passed!` | `0` |
| 3 | **Code Formatting** | `uv run --no-sync ruff format --check src/ tests/` | `90/90` formatted | **PASS** — `90 files already formatted` | `0` |
| 4 | **Static Type Check** | `uv run --no-sync ty check src/ tests/ --output-format concise` | 0 errors, 4 `ctx.info` warnings (`EXIT=1`) | **PASS** — `All checks passed!` (`0` diagnostics) | `0` |
| 5 | **Docs Build** | `uv run --no-sync zensical build --clean` | `No issues found` | **PASS** — `No issues found` | `0` |
| 6 | **EP Validation** | `validate_ep.py --all` | `1/61` fail (`EP-0152`), `EP-0123` warn (`EXIT=1`) | **PASS** — `All 61 EP file(s) passed validation!` | `0` |

### Verbatim Post-Closure Gate Output

```text
All checks passed!
RUFF_CHECK=0
All checks passed!
RUFF_C901=0
90 files already formatted
RUFF_FMT=0
All checks passed!
TY_CHECK=0
✨ All 61 EP file(s) passed validation!
VALIDATE_EP=0
```

---

## 2. Live SDK, Algebraic, Persistence & Clean-Room Isolation Probes

Executed directly against the active environment (`mcp==2.3.0`, `algebrax==0.20.0`, Python `3.14.4`) by the independent auditor:

```text
=== 1. MCP SDK v2.3.0 RUNTIME PROBE ===
mcp version: 2.3.0
hasattr(Context, 'session'): True
hasattr(Context, 'connection'): False
hasattr(Context, 'sample'): False
hasattr(ServerSession, 'create_message'): True
send_resource_updated sig: (self, uri: str | pydantic.networks.AnyUrl) -> None
_mcp_sample iscoroutine: True
_SignalServerSession members: ['_is_protocol', '_is_runtime_protocol', 'client_params', 'create_message', 'send_resource_updated']

=== 2. ALGEBRA & HOMOLOGY PROBE ===
contract('causes', 'implies'): {('A', 'C'): {('p1', 'p2'): 1}}
contract('implies', 'causes'): {}
betti_from_graph(nx.octahedral_graph()): {0: 1, 1: 0, 2: 1}
betti_from_graph(self-loop DiGraph): {0: 1, 1: 0, 2: 0}
CognitiveHomology(self-loop).diagnostic_summary(): {'betti_0': 1, 'betti_1': 0, 'betti_2': 0, 'knowledge_silos': False, 'circular_reasoning': True, 'epistemic_voids': False, 'diagnostics': ['Circular reasoning loops detected (directed cycle/self-loop)']}
CognitiveHomology(diamond_dag).diagnostic_summary(): {'betti_0': 1, 'betti_1': 1, 'betti_2': 0, 'knowledge_silos': False, 'circular_reasoning': False, 'epistemic_voids': False, 'diagnostics': ['Cognitive topology is coherent']}

=== 3. TASK LEASE EXPIRATION (NAIVE SQLITE VS AWARE UTC) ===
is_lease_expired (fresh naive SQLite heartbeat vs 2h-old aware claim): False
is_lease_expired (3h-old naive SQLite heartbeat vs 2h-old aware claim): True

=== 4. MODELS STRICT INT SCHEMA_VERSION PROBE ===
ValidationError raised: int_type ('schema_version',) Input should be a valid integer

=== 5. CLEAN-ROOM OPTIONAL-EXTRA ISOLATION (EP-0050 SEC 4) ===
core dependencies: ['filelock>=3.14.0', 'jinja2>=3.1.0', 'networkx>=3.6', 'platformdirs>=4.2.0', 'pydantic>=2.6.0', 'pyyaml>=6.0.0', 'rich>=13.0.0', 'typer>=0.12.0']
pyproject.toml core dep check: CLEAN
clean_room_betti: {0: 0, 1: 0, 2: 0}
clean_room_imports: OK (tur.cli.agent, tur.cli.admin)
ALL_PROBES_PASSED=True
```

---

## 3. P0-01 through P0-13 Disposition Matrix

All 13 release-blocking P0 defects from [REV-0014](REV-0014-post-v0.17.0-council-audit.md) were independently verified as **PASS**:

| ID | Subsystem | Disposition | Verified Fix & Code Evidence |
| :--- | :--- | :---: | :--- |
| **P0-01** | `EP-0127`, `EP-0123` | **PASS** | Migrated all `ctx.connection` calls to `ctx.session` (`src/tur/mcp_server.py:57-73, 1164-1249`; `src/tur/paths.py:170-196`); 0 `ctx.connection` hits remain in `src/tur/`. |
| **P0-02** | `EP-0127`, `EP-0123` | **PASS** | Replaced broken 1-arg `send_request(CreateMessageRequest(...))` with `await server_session.create_message(...)` (`src/tur/mcp_server.py:292-301`) matching `mcp==2.3.0`. |
| **P0-03** | `EP-0127` | **PASS** | Replaced absent `ctx.sample()` with `ctx.session.create_message(...)` (`src/tur/_helpers.py:57-89`); 0 `ctx.sample` hits remain in `src/tur/`. |
| **P0-04** | `EP-0123` | **PASS** | Removed cross-process no-op `tur-adm signal subscribe/unsubscribe` from `src/tur/cli/admin.py` and updated `docs/concepts/harness-integration.md` to MCP tools. |
| **P0-05** | `EP-0123` | **PASS** | Enforced anti-cascade `sampling_depth > 0` guard in `send_message` (`src/tur/mcp_server.py:1158-1162`); moved `reset_sampling_depth` to `ack_messages` (`1219`) and `signal_unsubscribe` (`1278`). |
| **P0-06** | `EP-0123` | **PASS** | Rewrote watcher tests in `tests/test_signal_delivery.py` with `create_autospec(ServerSession)` / `AsyncMock` and `assert not caplog.records`; zero swallowed `TypeError` logs. |
| **P0-07** | `EP-0119` | **PASS** | Restricted dynamic subagent loading to `ALLOWED_SUBAGENT_MODULES` + `issubclass(..., IntrospectionSubagent)` (`src/tur/memory/introspection.py:1033-1054`), enforced mandatory `IntegrityVerifier` first & `BoundaryEnforcer` last (`1108-1113`), and added `_validate_okf_node_id()` + write-all-before-prune in `save_l2_graph_to_okf()` (`1355-1435`). |
| **P0-08** | `EP-0119` | **PASS** | Offloaded `run_introspection()` via `anyio.to_thread.run_sync(...)` in MCP `introspect()` (`src/tur/mcp_server.py:705-787`), surfaced `HarnessDelegationError`, added `commit_payload` parity, and made `run_async()` fail fast on a running loop thread (`src/tur/_helpers.py:20-54`). |
| **P0-09** | `EP-0139` | **PASS** | Fixed `ProvenanceTensor.contract(r1, r2)` forward relation composition (`src/tur/algebra/tensors.py:125-157`) and added asymmetric `causes`/`implies` regression tests (`tests/test_algebra.py`). |
| **P0-10** | `EP-0139` | **PASS** | Fixed `betti_from_graph()` to build cliques up to `max_k + 2`, strip self-loops, fill transitive acyclic/bidirected cliques ($\beta_2 = 1$ on octahedron), and separate `has_directed_cycles()` from undirected $\beta_1$ on DAGs (`src/tur/algebra/homology.py`). Removed `algebrax`/`mappingtools` from core `pyproject.toml` dependencies (clean-room verified). |
| **P0-11** | `EP-0138` | **PASS** | Fixed `approve-principle` to persist ratified principles via `persona.save_constitution()`, restore full `Principle` from `staged_principle`, archive pending proposal, and emit Merkle-valid ratified record (`src/tur/cli/admin.py:822-929`). Round-tripped all EP-0138 fields in `MemoryManager`, made `promote_memory()` Merkle-valid, wired live L1/L2 $\Phi$ telemetry (`src/tur/evolution.py`), added `force=True` to MCP/CLI `evolve`, and aligned CLI flag aliases (`src/tur/cli/agent.py`). |
| **P0-12** | `EP-0125` | **PASS** | Coordinated `migration.lock` across runtime write paths via `ensure_no_active_migration()` (`src/tur/locking.py:45-61`), added sorted runtime lock acquisition + `PRAGMA wal_checkpoint(TRUNCATE)` in `MigrationRunner`, protected `.swap-prev-*` in `tur-adm clean` unless `--include-swap-recovery` is passed, and rejected empty/non-Tur tarballs in `rollback()` (`src/tur/migrations/runner.py:895-913`). |
| **P0-13** | `EP-0122`, `EP-0151` | **PASS** | Refactored `tired_logic()` into atomic `BEGIN IMMEDIATE` `_claim_consensus_sleep()` releasing SQLite write locks before disk/file locks, scoped `vector_clock` update to `WHERE id = ?`, added rollback on failure, and removed stdout `print()` (`src/tur/session.py:1531-1770`). Fixed `task.is_lease_expired()` naive-vs-aware UTC comparison and atomic `claim_task()` (`src/tur/task.py:30-35, 152-325`). |

### Companion P1 / P2 Fixes Confirmed
- **F-14:** `semilattice_join` commutative `embedding_vector` selection and `JustifiedAssertion.canonical_key()` content inclusion (`src/tur/memory/consensus.py:353-362, 660-676`); snapshot-based edge-order-independent `enforce_apophatic_boundaries()` (`841-870`).
- **F-15:** `compiler.py:245-261` accounts for JTMS dilemma banner and branch justification lines rendered by `persona.j2`.
- **F-16:** `_watch_once()` offloads SQLite polling via `anyio.to_thread.run_sync`, advances cursors post-delivery, keeps dormant subscribers (`idle_ttl_seconds=None`), and `read_signals_resource()` avoids creating empty DBs.
- **F-17 / F-18:** Stage 4 semantic fingerprint expanded to embeddings, EP-0138 fields, EP-0122 concept metadata, `user.yaml`, `knowledge_graph.yaml`, and SQLite `.db` tables; corrupt metadata YAML raises `StorageMigrationRequiredError`; `StrictInt` rejects boolean `schema_version`; `admin.py:safe_extract` delegates to `safe_extract_tar`.
- **F-20 / F-21 / F-22 / F-23 / F-24:** CLI/MCP symmetry (`evolve`, `metrics` Betti row, `task claim --harness`, `introspect --commit`), `CognitiveHomology` per-`max_k` cache, `0` `ty` diagnostics across `src/` & `tests/`, `90/90` `ruff format`, `EP-0123`/`EP-0127`/`EP-0138`/`EP-0139`/`EP-0151` metadata synced, `EP-0152` Reference Implementation added, and `REV-0007` broken links fixed.

---

## 4. Disclosed Residual Non-Blocking Items (Tracked for Follow-Up)

Per EP-0050 transparency requirements, the following non-blocking P1/P2 items remain open and are explicitly disclosed rather than hidden:

1. **[EP-0153](../proposals/EP-0153-interactive-jtms-dilemma-resolution-and-epistemic-telemetry.md) (Draft):** Interactive JTMS dilemma resolution (`list_dilemmas` / `resolve_dilemma`) and automated persistent $\Phi$ write-back remain in `Draft` for a dedicated feature epic. Note that `src/tur/evolution.py:139` currently counts `retrieval_count` toward `l2_corroboration`; align this with `EP-0153` Rejected Idea #2 when implementing `EP-0153`.
2. **Introspection & Admin P1 Debt:**
   - `PromptChainStage` (`src/tur/memory/introspection.py:661-673`) still consumes `commit_payload` on Step 1 in delegation mode; `custom_edge_types` (`572`) accepts any `is_snake_identifier`.
   - `tur-adm persona introspection` (`src/tur/cli/admin.py:312-320`) regenerates `CONSTITUTION.md` via `save_constitution()`, which may overwrite custom Markdown body prose.
   - `persona_import` (`src/tur/cli/admin.py:700`) still references `Path.home() / '.tur'` instead of `resolve_data_dir()`.
3. **Algebraic Integration & Hygiene P2 Debt:**
   - `ProvenanceTensor` is verified and tested in `tur.algebra`, but not yet wired as a hot-path backend inside `consensus.py`.
   - `tests/AGENTS.md` remains tracked in Git (awaiting Architect confirmation to remove with `git rm tests/AGENTS.md`).
   - Pre-existing `zensical.toml` `license` key warning and `pytest-asyncio` `asyncio_default_fixture_loop_scope` warning remain cosmetic noise.
   - `ClarityDistiller` and `GraphPruner` remain no-op pipeline stages.

---

## 5. Council of Giants Nine-Pillar Consensus

| # | Council Pillar | REV-0014 | REV-0015 | Basis |
| :-: | :--- | :---: | :---: | :--- |
| 1 | **Containment (The Maharal)** | REJECT | **APPROVED** | All P0 containment failures closed (subagent allowlist/subclass enforcement, mandatory safety stages, OKF traversal & atomic swap, `tur-adm signal` removed, anti-cascade guard fixed, `approve-principle` YAML frontmatter, `migration.lock` + `.swap-prev-*` guard, empty-tarball rollback rejected). |
| 2 | **Falsifiability (The Popper Module)** | REJECT | **APPROVED** | Asymmetric contraction, $\beta_2$ octahedral/self-loop/DAG homology, `AsyncMock` + `caplog` watcher tests, `semilattice_join` commutativity, order-independent apophatic refutation, naive-vs-aware lease checks, and atomic `tired_logic` all verified across 602 tests. |
| 3 | **Symmetry (The Noether Module)** | REJECT | **APPROVED** | Core vs. optional dependency symmetry restored (clean-room verified), CLI/MCP parity aligned (`evolve`, `introspect`, `metrics`, `task claim`), and all 61 EP metadata files pass `validate_ep.py --all` with 0 status mismatches. |
| 4 | **Efficiency (The Shannon Module)** | CONCERNS | **APPROVED** | 55 MB `algebrax` + `mappingtools` removed from core dependencies and `compiler.py` accounts for JTMS dilemma tokens accurately. |
| 5 | **Clarity (The Feynman Module)** | CONCERNS | **APPROVED** | Broken CLI examples, `tur approve` text, `harness-integration.md`, `storage-migrations.md`, and `REV-0007` links fixed (`zensical build` 0 broken links). Minor hygiene item: `tests/AGENTS.md`. |
| 6 | **Logic (The Russell Module)** | REJECT | **APPROVED** | `ty check src/ tests/` reduced from 49 diagnostics to `0` (`EXIT=0`), `StrictInt` enforced on `schema_version`, and `LEVEL_TO_TYPE` typed accurately. |
| 7 | **Harmony (The Steward Module)** | CONCERNS | **APPROVED** | Upgrade/recovery ergonomics hardened (`.swap-prev-*` protection, WAL checkpointing, atomic OKF persistence, `EP-0153` cleanly decoupled). |
| 8 | **Curiosity (The Explorer Module)** | CONCERNS | **CONCERNS** | `EP-0153` and live `compute_live_epistemic_telemetry()` chart clear next steps; `PromptChainStage` multi-step delegation and `ProvenanceTensor` consensus wiring remain open follow-ups. |
| 9 | **Empiricism (The Bacon Module)** | REJECT | **APPROVED** | All 6 EP-0050 Section 2 mechanical gates (`EXIT=0`), 602 unit/integration tests, live `mcp==2.3.0` / `algebrax==0.20.0` probes, and clean-room optional-extra isolation verified verbatim. |

**Tally:** **8 Approved · 1 Concerns · 0 Reject** *(improved from REV-0014: 0 Approved · 4 Concerns · 5 Reject)*.

---

## Conclusion & Ratification Gate

All 13 P0 release blockers from [REV-0014](REV-0014-post-v0.17.0-council-audit.md) are closed and all 6 mechanical release gates from [EP-0050](../proposals/EP-0050-independent-verification-and-release-gates.md) pass with exit code `0`.

**Recommended Sovereign Action:** Upon explicit sign-off by the Architect (Eran Rivlis), ratify `REV-0015`, lift the `REV-0014` release hold, and mark `REV-0009`..`REV-0013` as superseded by `REV-0015`.

---

```openmetrics
# HELP tur_rev0015_p0_blockers_remaining Remaining P0 release-blocking findings from REV-0014
# TYPE tur_rev0015_p0_blockers_remaining gauge
tur_rev0015_p0_blockers_remaining 0
# HELP tur_rev0015_pytest_passed_total Unit and integration tests passing under uv run pytest
# TYPE tur_rev0015_pytest_passed_total gauge
tur_rev0015_pytest_passed_total 602
# HELP tur_rev0015_ty_diagnostics_total Static type diagnostics reported by ty check src/ tests/
# TYPE tur_rev0015_ty_diagnostics_total gauge
tur_rev0015_ty_diagnostics_total 0
# HELP tur_rev0015_ruff_unformatted_files_total Files failing ruff format --check src/ tests/
# TYPE tur_rev0015_ruff_unformatted_files_total gauge
tur_rev0015_ruff_unformatted_files_total 0
# HELP tur_rev0015_ep_validation_failures_total EP files failing validate_ep.py --all
# TYPE tur_rev0015_ep_validation_failures_total gauge
tur_rev0015_ep_validation_failures_total 0
# HELP tur_rev0015_council_pillar_votes_total Council pillar verdicts in REV-0015
# TYPE tur_rev0015_council_pillar_votes_total gauge
tur_rev0015_council_pillar_votes_total{verdict="approved"} 8
tur_rev0015_council_pillar_votes_total{verdict="concerns"} 1
tur_rev0015_council_pillar_votes_total{verdict="reject"} 0
```
