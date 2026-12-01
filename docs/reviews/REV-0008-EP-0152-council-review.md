---
title: "REV-0008: Council Review — EP-0152 Sovereign Note-Based Dreaming & Session Lifecycle"
description: "Council of Giants nine-pillar implementation audit and post-remediation ratification of EP-0152 (Sovereign Note-Based Dreaming, Consolidation Provenance, and Session Lifecycle Pruning)."
icon: lucide/shield-check
status: accepted
---

# Council Review Report: EP-0152 (Sovereign Note-Based Dreaming, Consolidation Provenance, and Session Lifecycle Pruning)

| Review Metadata     | Value                                                                                                  |
|:--------------------|:-------------------------------------------------------------------------------------------------------|
| **Target Proposal** | [EP-0152](../proposals/EP-0152-sovereign-note-based-dreaming-and-session-lifecycle.md)                 |
| **Review Date**     | 2026-12-01                                                                                             |
| **Review Body**     | The Council of Giants (9 Competing Philosophical & Engineering Pillars)                                |
| **Reviewers**       | Antigravity Manifestation & Council Sub-Auditors                                                       |
| **Status**          | **Unanimously Ratified (Post-Remediation Consensus)**                                                  |

---

## Executive Summary

The Council of Giants audited the complete implementation of
[EP-0152](../proposals/EP-0152-sovereign-note-based-dreaming-and-session-lifecycle.md) across core data models,
session storage and pruning, dreaming extraction and commit execution, CLI/MCP interfaces, documentation, and agent
skills (`src/tur/models.py`, `src/tur/session.py`, `src/tur/memory/dreaming.py`, `src/tur/contracts/dreaming.py`,
`src/tur/contracts/executor.py`, `src/tur/_helpers.py`, `src/tur/cli/agent.py`, `src/tur/cli/admin.py`,
`src/tur/mcp_server.py`, `docs/usage.md`, `README.md`, `AGENTS.md`, and `.agents/skills/`).

The initial review uncovered substantive defects across containment, archival conservation, consolidation provenance,
payload validation, event-loop safety, and CLI/MCP lifecycle ordering. Every finding across all 9 Council pillars was
remediated in code, locked down with dedicated regression tests, and verified against the full test suite, `ruff`, and
`ty`.

---

## Council Consensus Matrix

| Council Pillar                                    | Initial Audit Verdict        | Post-Remediation Status |
|:--------------------------------------------------|:----------------------------:|:-----------------------:|
| **1. Containment (The Maharal)**                  | Conditional (Security Gaps)  | **Approved**            |
| **2. Negative Boundary (The Rambam)**             | Conditional (Boundary Leaks) | **Approved**            |
| **3. Logic & Formalism (The Russell Module)**     | Conditional (Schema/Types)   | **Approved**            |
| **4. Falsifiability (The Popper Module)**         | Conditional (Silent Coercion)| **Approved**            |
| **5. Empirical Verification (The Bacon Module)**  | Conditional (Coverage Gaps)  | **Approved**            |
| **6. Symmetry & Invariance (The Noether Module)** | Conditional (Archive Drift)  | **Approved**            |
| **7. Efficiency & Parsimony (The Shannon Module)**| Conditional (FD/Loop Issues) | **Approved**            |
| **8. Dialectical Synthesis (The Hegel Module)**   | Conditional (CLI/MCP Drift)  | **Approved**            |
| **9. First Principles (The Feynman Module)**      | Conditional (Prose/Docs)     | **Approved**            |

---

## Key Audit Findings & Remediations

| ID   | Pillar  | Finding in Initial Implementation                                                                       | Remediated Modules                                  | Resolution                                                                                                     |
|:-----|:--------|:--------------------------------------------------------------------------------------------------------|:----------------------------------------------------|:---------------------------------------------------------------------------------------------------------------|
| R-01 | Maharal | `validate_session_id` was skipped on `force=True` and in `get_session_db`/`apply_dreaming_output`; `prune --delete` lacked confirmation; `_vacuum_session_dbs` walked unverified DB paths. | `session.py`, `contracts/executor.py`, `cli/admin.py` | Validated `session_id` unconditionally; added `--yes/-y` + `typer.confirm` to `prune --delete`; restricted vacuum to persona-owned non-active non-symlink DBs. |
| R-02 | Maharal | `staged_core_memories` saved without `status="pending_approval"`, bypassing human ratification gates.   | `contracts/executor.py`, `memory/dreaming.py`       | Set `status="pending_approval"` on staged core memories and counted `added + staged_core` in consolidation totals. |
| R-03 | Noether | Archive rotation created split-brain state: `compile_session_notes`, `get_parent_session_id`, `end_session_logic`, `note_logic`, and `tur-adm session note` missed archived YAML or resurrected pruned `session.db`. | `session.py`, `cli/admin.py`                        | Routed reads through `_resolve_session_notes_file`; preserved `status='archived'` in `end_session_logic`; skipped SQLite mirroring for archived sessions. |
| R-04 | Noether | `_fetch_single_session_notes` dropped YAML-only legacy and >10/min rate-limited notes when `session.db` existed, and ingested non-`inform` IASP signals. | `session.py`                                        | Merged all YAML notes with SQLite `type = 'inform'` metadata/broadcasts, closed SQLite connections in `finally`, and sliced `[-fetch_limit:]`. |
| R-05 | Noether | `rotate_session_archive` ran inside `perform_sleep_dreaming` before `end_session_logic`, causing an off-by-one ($N+1$) active retention horizon. | `memory/dreaming.py`, `cli/agent.py`, `mcp_server.py`, `session.py` | Added `auto_rotate=False` for coordinated callers and standardized lifecycle order to `note -> dream -> end -> rotate`. |
| R-06 | Popper  | Unrecognized `--commit` payloads silently succeeded and marked sessions consolidated; `--force` overwrote historical `derived_memory_ids`; inherited seed sparks were re-dreamed as meaningful notes. | `models.py`, `session.py`, `memory/dreaming.py`     | Added `Note.is_seed`, filtered seed/synthetic notes via `_is_meaningful_note`, rejected unknown commit schemas with `ValueError`, and unioned `derived_memory_ids` on `--force`. |
| R-07 | Russell | Prompt embedded Python `dict` `repr` instead of JSON schema; negative bounds allowed on `--keep`/`--max-age-days` and `note_count_at_consolidation`; `tur learn --json` ignored `added_memories`. | `models.py`, `memory/dreaming.py`, `cli/agent.py`, `cli/admin.py` | Serialized schema with `json.dumps`; enforced `ge=0` / `min=0`; supported `added_memories` in `tur learn --json`; disambiguated `tur sleep <persona> -n "..."`. |
| R-08 | Shannon | Sync `perform_sleep_dreaming` blocked MCP's AnyIO event loop and risked deadlocking MCP sampling; WAL/SHM files were unlinked before checking `session.db` deletion. | `_helpers.py`, `mcp_server.py`, `session.py`        | Offloaded MCP `sleep()` dreaming via `anyio.to_thread.run_sync`, bridged AnyIO worker threads via `anyio.from_thread.run` in `run_async`, and unlinked `session.db` before `-wal`/`-shm`. |
| R-09 | Hegel   | MCP `sleep()` lacked `commit_payload`, cleared `_active_session_id` even for historical `--session-id` calls, and ended sessions on delegation errors; `tired_logic` defaulted scope to `'local'` without `consolidated_from` links. | `mcp_server.py`, `session.py`                       | Added `commit_payload` to MCP `sleep()`, gated `_active_session_id` reset on ID match, kept sessions open on delegation/errors, and fixed `tired_logic` scope/provenance. |
| R-10 | Feynman | Prestige modifier `"high-leverage"` in `contracts/dreaming.py`, conflicting extraction guidance, and stale CLI/skill docs. | `contracts/dreaming.py`, `memory/dreaming.py`, `docs/`, `.agents/skills/` | Replaced `"high-leverage"` with `"durable"`, grounded extraction rules, made error text interface-agnostic, and synchronized docs and skills. |

---

## Individual Council Pillar Reviews

### 1. Containment (The Maharal)

* **Pillar:** Safety Containment & Boundary Integrity
* **Verdict:** **Approved**
* **Analysis:**
  - `validate_session_id` now guards every session path boundary (`get_session_db`, `_fetch_single_session_notes`,
    `ensure_session_not_consolidated` including `force=True`, and `apply_dreaming_output`), eliminating path traversal
    vectors.
  - `tur-adm session prune` preserves strict physical privilege separation in `tur-adm`, defaults to read-only dry run
    (`dry_run=True` performs zero filesystem writes or lock-creating side effects), and gates `--delete` behind
    interactive confirmation unless `--yes` / `-y` is supplied.
  - `_vacuum_session_dbs` validates ownership against the target persona's session index, skips active sessions and
    symlinks, and acquires `HEAVY_LOCK_TIMEOUT_SECONDS` for pruning mutations.
  - Staged core memories emitted during dreaming are explicitly tagged and saved with `status="pending_approval"`,
    preventing autonomous persona constitution mutation without human ratification.

### 2. Negative Boundary (The Maimonides / Rambam Module)

* **Pillar:** Apophatic Invariance & Prohibitive Constraints
* **Verdict:** **Approved**
* **Analysis:** Explicit negative invariants are enforced in code and tests:
  - **No silent double-dreaming:** Consolidated sessions reject re-dreaming unless `--force` / `force=True` is set.
  - **No silent acceptance of invalid commit payloads:** Unrecognized JSON shapes raise `ValueError` and leave session
    consolidation state untouched.
  - **No re-dreaming of continuity seeds:** Inherited `is_seed=True` sparks and synthetic `'Session started.'` entries
    are excluded from dreaming eligibility.
  - **No resurrection of pruned SQLite files:** Appending notes to an archived session updates archived YAML without
    recreating deleted `session.db` files.
  - **No premature session closure on failure or delegation:** Both `tur sleep` and MCP `sleep()` leave the active
    session open when dreaming delegates to the caller or raises an error.

### 3. Logic & Formalism (The Russell Module)

* **Pillar:** Syntactic, Type, & Schema Rigor
* **Verdict:** **Approved**
* **Analysis:**
  - Pydantic and CLI bounds are formally constrained: `SessionConsolidationInfo.note_count_at_consolidation` enforces
    `ge=0`, `Note.is_seed` defaults cleanly to `False` for pre-EP-0152 YAML compatibility, and `tur-adm session prune`
    enforces `min=0` on `--keep` and `--max-age-days`.
  - Dreaming prompts embed valid RFC 8259 JSON schemas serialized with `json.dumps(..., separators=(',', ':'))`.
  - Memory construction is pre-validated before any file write in `_build_validated_memories`, tags are deduplicated
    deterministically via `list(dict.fromkeys(...))`, and `tur learn --json` accepts both `memories` and
    `added_memories` payloads.
  - All 11 EP-0152 `ty check src` diagnostics were resolved (remaining diagnostics are pre-existing unrelated
    `TyperGroup.parse_args` overrides and context-manager deprecation warnings).

### 4. Falsifiability (The Popper Module)

* **Pillar:** Epistemological Provenance & Failure Fidelity
* **Verdict:** **Approved**
* **Analysis:**
  - `mark_session_consolidated` refuses to overwrite corrupt session YAML, counts non-seed notes when `note_count == 0`,
    upserts a missing `SessionEntry(status='ended')` into `sessions.yaml` when needed, and unions prior
    `derived_memory_ids` on `--force` re-dreaming so audit trails remain monotonic.
  - `consolidation_model` records the actual execution provenance (`'commit'`, `'mcp-sampling'`, or the configured LLM
    model identifier) rather than hardcoding defaults.
  - LLM responses shaped as `DreamingDeltaOutput` are routed through `apply_dreaming_output`, while legacy `memories`
    lists pass through pre-validated batch saving.

### 5. Empirical Verification (The Bacon Module)

* **Pillar:** Executable Proof & Regression Coverage
* **Verdict:** **Approved**
* **Analysis:**
  - Added 11 targeted Council regression tests across `tests/test_dreaming.py`, `tests/test_session.py`,
    `tests/test_cli_agent.py`, `tests/test_cli_admin.py`, and `tests/test_mcp_server.py` covering seed spark exclusion,
    `--force` provenance union, unrecognized commit rejection, staged core `pending_approval`, tag deduplication, valid
    JSON schema serialization, YAML+SQLite merge and IASP `inform` filtering, archive read/write conservation, path
    traversal and negative bounds, legacy pre-EP-0152 YAML compatibility, positional persona disambiguation, exact
    $N=20$ horizon rotation, `tur learn --json` `added_memories`, admin `prune --delete` confirmation and archived note
    inspection, and MCP delegation/historical session preservation.
  - Verification results: `uv run ruff check src tests benchmarks` passed with 0 errors; `uv run ty check src` reported
    0 errors in EP-0152 modules; full `uv run pytest tests -q` passed 100% (464/464 tests).

### 6. Symmetry & Invariance (The Noether Module)

* **Pillar:** Conservation Laws & Lifecycle Invariance
* **Verdict:** **Approved**
* **Analysis:**
  - **Read/Write Archive Conservation:** Moving a session YAML from `sessions/` to `sessions/archive/` preserves read
    visibility (`compile_session_notes`, `get_parent_session_id`, `read_notes_logic`, `tur-adm session note`) and write
    invariants (`end_session_logic` keeps `status='archived'`; `note_logic` does not recreate pruned DBs).
  - **Storage-Tier Conservation:** `_fetch_single_session_notes` treats YAML as canonical for chronological notes while
    enriching metadata and incorporating SQLite-only `inform` broadcasts, preventing note loss under SQLite rate limits.
  - **Retention Horizon Symmetry:** Standardizing `end_session_logic -> rotate_session_archive` across CLI `tur sleep`,
    MCP `sleep()`, and `tired_logic` enforces an exact $N$-session active horizon (`DEFAULT_SESSION_RETENTION_HORIZON = 20`).
  - **Workspace Propagation:** Explicit `workspace_dir` parameters propagate cleanly through index, file, consolidation,
    rotation, and prune helpers.

### 7. Efficiency & Parsimony (The Shannon Module)

* **Pillar:** Resource Hygiene, Concurrency, & Complexity Control
* **Verdict:** **Approved**
* **Analysis:**
  - All SQLite connections in `_fetch_single_session_notes`, `_vacuum_session_dbs`, and `tired_logic` are explicitly
    closed in `finally` blocks, preventing file-descriptor leaks and Windows file-lock contention during DB pruning.
  - `_unlink_session_db` removes `session.db` first and only removes `-wal`/`-shm` sidecars after confirming the main
    file is gone, preventing SQLite WAL corruption on locked files.
  - MCP `sleep()` offloads synchronous dreaming via `anyio.to_thread.run_sync`, and `run_async` detects AnyIO worker
    threads to bridge coroutines via `anyio.from_thread.run`, preventing event-loop blocking and MCP sampling deadlocks.
  - Complex orchestration functions were factored into small cohesive helpers (`_build_validated_memories`,
    `_commit_dreaming_payloads`, `_collect_prune_candidates`, `_apply_prune_targets`), satisfying `ruff` complexity
    limits (`C901`).

### 8. Dialectical Synthesis (The Hegel Module)

* **Pillar:** Architectural Unity Across Harnesses
* **Verdict:** **Approved**
* **Analysis:**
  - EP-0152 resolves the contradiction between harness-dependent transcript dreaming and offline traveler sovereignty by
    elevating Tur's own session notes to the primary consolidation input while preserving explicit `--from-log`
    transcript fallback and stateless `--commit` / MCP `commit_payload` / MCP sampling execution tiers.
  - CLI `tur sleep`, MCP `sleep()`, and `tired_logic` now share uniform lifecycle semantics (`note -> dream -> end ->
    rotate`), identical provenance links (`consolidated_from`), and symmetric status reporting (`session_consolidated`,
    `derived_memory_count`).

### 9. First Principles Simplicity (The Feynman Module)

* **Pillar:** Mechanical Clarity & Grounded Technical Prose
* **Verdict:** **Approved**
* **Analysis:**
  - Removed the `"high-leverage"` prestige modifier from `src/tur/contracts/dreaming.py`, made
    `SessionAlreadyConsolidatedError` interface-agnostic (`Re-run with --force / force=True to re-dream.`), and
    aligned `DREAMING_EXTRACTION_PRINCIPLES` with the actual three-tier extraction rules.
  - Updated `README.md`, `AGENTS.md`, `docs/usage.md`, `EP-0152`, `EP-0002`, and both packaged (`src/tur/.agents/skills/`)
    and local (`.agents/skills/`) `tur` and `dreaming` skills to reflect exact implemented flags, MCP parameters, and
    provenance behavior.

---

## Conclusion & Ratification

The Council of Giants **unanimously ratifies EP-0152** following full remediation and empirical verification.

### Concluded Actions

1. **Ratification:** [EP-0152](../proposals/EP-0152-sovereign-note-based-dreaming-and-session-lifecycle.md) is
   ratified as implemented and compliant with all nine Council pillars.
2. **Registry:** Registered in `zensical.toml` under `Audits & Reviews` as `reviews/REV-0008-EP-0152-council-review.md`.
3. **Continuity:** Milestone recorded in the active session via `tur note`.
