---
title: "REV-0009: Council Review — EP-0125 Storage Evolution and Migration Protocol"
description: "Council of Giants nine-pillar implementation audit and post-remediation ratification of EP-0125 (Storage Evolution and Migration Protocol)."
icon: lucide/shield-check
status: accepted
---

# Council Review Report: EP-0125 (Storage Evolution and Migration Protocol)

| Review Metadata     | Value                                                                                                  |
|:--------------------|:-------------------------------------------------------------------------------------------------------|
| **Target Proposal** | [EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md)                            |
| **Review Date**     | 2026-12-02                                                                                             |
| **Review Body**     | The Council of Giants (9 Competing Philosophical & Engineering Pillars)                                |
| **Reviewers**       | Antigravity Manifestation & Council Sub-Auditors                                                       |
| **Status**          | **Unanimously Ratified (Post-Remediation Consensus)**                                                  |

---

## Executive Summary

The Council of Giants audited the complete implementation of
[EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md) across schema versioning models, storage
path resolution, the 5-stage migration engine and snapshot/rollback runner, OKF L1/L2 serializers and loaders,
runtime compatibility guards, administrative CLI commands, tests, and operational documentation
(`src/tur/models.py`, `src/tur/paths.py`, `src/tur/migrations/__init__.py`, `src/tur/migrations/base.py`,
`src/tur/migrations/runner.py`, `src/tur/memory/storage.py`, `src/tur/memory/introspection.py`, `src/tur/persona.py`,
`src/tur/session.py`, `src/tur/cli/admin.py`, `tests/test_migrations.py`, `docs/usage.md`,
`docs/operations/storage-migrations.md`, and `docs/concepts/tri-partite-architecture.md`).

The initial review uncovered substantive findings across symlink and Tar Slip containment, multi-store rollback
disambiguation, Traveler/Terrain runtime guard coverage, L2 `schema_version` round-trip conservation, Stage 4
semantic fingerprinting breadth, TOCTOU lock safety, reverse-swap retention, strict `schema_version` type validation,
Rich markup rendering, and operational documentation deliverables. Every finding across all nine Council pillars was
remediated in code, verified with dedicated regression tests, and validated against the full test suite, `ruff`, and
`ty`.

---

## Council Consensus Matrix

| Council Pillar                                    | Initial Audit Verdict             | Post-Remediation Status |
|:--------------------------------------------------|:---------------------------------:|:-----------------------:|
| **1. Containment (The Maharal)**                  | Conditional (Symlink/Rollback)    | **Approved**            |
| **2. Negative Boundary (The Rambam)**             | Conditional (Runtime Guard Gaps)  | **Approved**            |
| **3. Logic & Formalism (The Russell Module)**     | Conditional (Bool/CLI Typing)     | **Approved**            |
| **4. Falsifiability (The Popper Module)**         | Conditional (Fingerprint Scope)   | **Approved**            |
| **5. Empirical Verification (The Bacon Module)**  | Conditional (Coverage/Mocking)    | **Approved**            |
| **6. Symmetry & Invariance (The Noether Module)** | Conditional (TOCTOU/L2 Seals)     | **Approved**            |
| **7. Efficiency & Parsimony (The Shannon Module)**| Conditional (Redundant `stat()`)  | **Approved**            |
| **8. Dialectical Synthesis (The Hegel Module)**   | Conditional (CLI UX/Flags)        | **Approved**            |
| **9. First Principles (The Feynman Module)**      | Conditional (Missing Ops Guide)   | **Approved**            |

---

## Key Audit Findings & Remediations

| ID   | Pillar  | Finding in Initial Implementation                                                                                                  | Remediated Modules                                    | Resolution                                                                                                                            |
|:-----|:--------|:-----------------------------------------------------------------------------------------------------------------------------------|:------------------------------------------------------|:--------------------------------------------------------------------------------------------------------------------------------------|
| R-01 | Maharal | `create_snapshot` archived symlinks (breaking self-rollback), `_copy_store_to_staging` followed symlinks out of `store_dir`, `_make_tree_writable` called `os.chmod` on symlinks, and `safe_extract_tar` used a denylist without cross-platform backslash/drive checks. | `migrations/runner.py`                                | Added `_scan_disallowed_symlinks` across Stage 1, `create_snapshot`, and `_copy_store_to_staging`; skipped symlinks in `_make_tree_writable`; converted `safe_extract_tar` to a strict file/dir allowlist with POSIX/Windows path-traversal rejection. |
| R-02 | Maharal | `tur-adm rollback` silently guessed `local` over `global` when both stores held snapshots (and could restore a global archive into local `.tur`); `tur-adm backups list` omitted `@require_human`. | `cli/admin.py`                                        | Added `@require_human` to `backups_list`; implemented `_select_rollback_target` to match owning backup directories or unique IDs and refuse ambiguous multi-store rollbacks without `--global` or `--local`. |
| R-03 | Rambam  | Runtime guards had bypasses: `get_persona_path` skipped `ensure_storage_compatible`, `get_active_persona_id(identifier)` returned before checking local `.tur/`, `load_system_state` skipped checks when `state.yaml` was absent, and `load_l2_graph_from_okf` dropped `schema_version`. | `persona.py`, `session.py`, `memory/introspection.py` | Added `_ensure_active_stores_compatible` covering both Traveler (`base_dir`) and Terrain (`ws / '.tur'`) in `get_active_persona_id` and `get_persona_path`; guarded `state_path.parent` in `load_system_state`; preserved validated `schema_version` on L2 load. |
| R-04 | Russell | Boolean values (`True`/`False`) passed `isinstance(..., int)` for `schema_version` in OKF loaders and `MigrationRegistry`; redacted memories skipped `schema_version` checks; `Migration.upgrade` return values were unvalidated; `clean()` mixed legacy `typer.Option` with `Annotated` and `migrate`/`rollback` used `sys.exit(1)`. | `memory/storage.py`, `migrations/base.py`, `migrations/runner.py`, `cli/admin.py` | Added strict `_parse_okf_schema_version` before redacted early-return; enforced non-bool ints and non-empty `name` in `MigrationRegistry`; validated `MigrationStepResult` in `_run_staged_steps`; converted `clean()` to `Annotated` options and standardized `typer.Exit(code=1)`. |
| R-05 | Popper  | Stage 4 `_collect_semantic_fingerprint` omitted L1 `links`, `source_session`, `status`, `confidence`, `provenance`, `decay`, `redacted*`, L2 concept frontmatter/relations, persona constitutions, and session files; `_verify_staged` did not assert `detect_storage_schema_version(staging_dir) == target_version`. | `migrations/runner.py`                                | Expanded semantic fingerprinting across all invariant L1 fields, L2 concept frontmatter + relations, `CONSTITUTION.md`/`persona.yaml`, and session manifests/notes; asserted staged schema version equals `target_version` in `_verify_staged`. |
| R-06 | Noether | TOCTOU race in `MigrationRunner.migrate` (`chain` and integrity check ran outside `state_lock`); `_atomic_swap_store` deleted `.swap-prev-*` even if reverse-swap restore partially failed; custom in-store `backup_dir` was not excluded; L2 concept `.md` files were not re-sealed read-only. | `migrations/runner.py`                                | Recomputed `chain` and re-verified integrity inside `state_lock`; preserved `.swap-prev-*` if any reverse-swap `os.replace` fails; dynamically excluded custom in-store `backup_dir` via `_extra_excluded_entries`; extended `_seal_okf_files` to both L1 and L2 `.md` files. |
| R-07 | Shannon | `list_snapshots` invoked `stat()` twice per entry including $O(N \log N)$ syscalls inside the sort key. | `migrations/runner.py`                                | Captured `st_mtime_ns` once per archive during directory traversal and sorted in memory using cached metadata. |
| R-08 | Hegel   | `_resolve_target_stores` silently ignored `--local` when `--global` was also set; `tur-adm migrate --dry-run` did not list planned step names/descriptions; Rich stripped unescaped `[global]`/`[local]` brackets in status output. | `cli/admin.py`                                        | Rejected `--global` + `--local` uniformly in `_resolve_target_stores`; printed planned step details in `migrate_storage`; escaped literal scope brackets (`\[{label}]`) in Rich markup. |
| R-09 | Feynman | EP-0125 Documentation Plan deliverables (`docs/operations/storage-migrations.md` and `docs/concepts/tri-partite-architecture.md` troubleshooting) were missing; EP-0125 Mermaid indentation and snapshot naming needed alignment. | `docs/operations/storage-migrations.md`, `docs/concepts/tri-partite-architecture.md`, `docs/proposals/EP-0125-*.md`, `zensical.toml` | Authored grounded operational migration guide, added Traveler/Terrain troubleshooting to `tri-partite-architecture.md`, aligned EP-0125 specification, and registered docs in `zensical.toml`. |
| R-10 | Bacon   | Admin CLI test mocked `sys.stdin.isatty` instead of `sys.stdout.isatty`; missing coverage for multi-step `V1 -> V3`, Stage 4 metadata/constitution/session rejection, symlink/hardlink/backslash containment, tampered snapshot rollback, reverse-swap recovery, and multi-store rollback disambiguation. | `tests/test_migrations.py`                            | Fixed `StdoutProxy` TTY mocking and added 8 dedicated Council regression tests covering every remediated invariant. |

---

## Individual Council Pillar Reviews

### 1. Containment (The Maharal)

* **Pillar:** Safety Containment & Boundary Integrity
* **Verdict:** **Approved**
* **Analysis:**
  - Disallowed symlinks inside active storage entries are now blocked across Stage 1 pre-flight audit, Stage 2
    `create_snapshot` (via pre-scan and `tar.add(..., filter=...)`), and Stage 3 `_copy_store_to_staging`, while
    `_make_tree_writable` never traverses or `chmod`s symlinks.
  - `safe_extract_tar` enforces a strict allowlist (`member.isfile() or member.isdir()`) rejecting symlinks,
    hardlinks, FIFOs, and device nodes, plus POSIX and Windows path-traversal validation (leading `/`, `\`, drive
    prefixes, and `..` segments) alongside `filter='data'`.
  - Administrative migration and backup operations remain physically isolated in `tur-adm` and uniformly guarded by
    `@require_human` (`migrate`, `rollback`, `backups list`, `backups prune`, `clean`).
  - `tur-adm rollback` refuses to guess between global and local banks when both hold snapshots, preventing cross-bank
    overwrite.

### 2. Negative Boundary (The Maimonides / Rambam Module)

* **Pillar:** Apophatic Invariance & Prohibitive Constraints
* **Verdict:** **Approved**
* **Analysis:** Explicit negative invariants are enforced in code and tests:
  - **No silent runtime schema mutation:** `ensure_storage_compatible` performs strictly read-only inspection on both
    Traveler (`~/.tur`) and Terrain (`<workspace>/.tur`) across `get_active_persona_id`, `get_persona_path`, and
    `load_system_state`, raising `StorageMigrationRequiredError` on unsupported or mismatched versions.
  - **No downgrade via `migrate`:** `MigrationRegistry.get_path` explicitly forbids downward version transitions and
    directs operators to `tur-adm rollback`.
  - **No unverified swap or restore:** Both Stage 4 migration validation and snapshot rollback abort before
    `_atomic_swap_store` if any Merkle, YAML, symlink, or semantic check fails.

### 3. Logic & Formalism (The Russell Module)

* **Pillar:** Syntactic, Type, & Schema Rigor
* **Verdict:** **Approved**
* **Analysis:**
  - `schema_version` and `storage_schema_version` reject booleans, non-integers, and values `< 1` across Pydantic
    models, `MemoryManager._parse_okf_schema_version`, `_verify_concept_file`, `detect_storage_schema_version`, and
    `MigrationRegistry`.
  - `_run_staged_steps` verifies every `Migration.upgrade()` call returns a `MigrationStepResult` matching the step's
    declared `(source_version, target_version)` transition.
  - CLI options across `migrate`, `rollback`, `backups list`, `backups prune`, and `clean` follow modern Typer
    `Annotated` conventions with explicit numeric bounds (`min=1` / `min=0`) and uniform `typer.Exit(code=1)` exits.
  - `uv run ty check` reports 0 errors and 0 warnings across all EP-0125 modules.

### 4. Falsifiability (The Popper Module)

* **Pillar:** Epistemological Provenance & Failure Fidelity
* **Verdict:** **Approved**
* **Analysis:**
  - Stage 4 `_collect_semantic_fingerprint` verifies invariant conservation across four independent storage domains:
    L1 memories (content, timestamps, type, scope, tags, core fields, `status`, `confidence`, `source_session`,
    `links`, `provenance`, `decay`, and redaction tombstones), L2 concepts (markdown body, metadata, and `relations`),
    persona constitutions (`CONSTITUTION.md` / `persona.yaml`), and session manifests/notes.
  - `_verify_staged` additionally verifies that `detect_storage_schema_version(staging_dir) == target_version` before
    permitting Stage 5 swap.
  - `rollback()` extracts snapshots into an isolated `.rollback-<run_id>` directory and runs full
    `verify_store_integrity` before swapping, rejecting tampered archives without altering active storage.

### 5. Empirical Verification (The Bacon Module)

* **Pillar:** Executable Proof & Regression Coverage
* **Verdict:** **Approved**
* **Analysis:**
  - `tests/test_migrations.py` provides 18 tests (10 core EP-0125 lifecycle tests + 8 Council regression tests) covering
    synthetic 50-memory/10-concept `V1 -> V2` upgrade, multi-step `V1 -> V2 -> V3` chaining, interrupted crash
    recovery, Stage 1 tamper rejection, Stage 4 L1/L2/constitution/session tamper rejection, uncompressed and gzip
    rollback, tampered snapshot rollback rejection, symlink/hardlink/absolute/backslash containment, reverse-swap
    recovery with custom in-store backup directory, strict `schema_version` validation, Traveler+Terrain runtime
    guards, and `tur-adm` CLI end-to-end flows including headless `@require_human` enforcement and multi-store rollback
    disambiguation.
  - Verification results: `uv run ruff check src tests benchmarks` passed with 0 errors; `uv run ty check` reported
    0 errors on all EP-0125 modules; full `uv run pytest tests -q` passed 100% (482/482 tests).

### 6. Symmetry & Invariance (The Noether Module)

* **Pillar:** Conservation Laws & Lifecycle Invariance
* **Verdict:** **Approved**
* **Analysis:**
  - **Lock-Scoped Atomicity:** `MigrationRunner.migrate` re-checks schema version, step chain, and Merkle integrity
    inside `state_lock(migration.lock, timeout=HEAVY_LOCK_TIMEOUT_SECONDS)`, eliminating pre-lock TOCTOU races.
  - **Reverse-Swap Safety:** `_atomic_swap_store` rolls back partial moves in reverse order and preserves
    `.swap-prev-<run_id>` if any reverse `os.replace` fails, preventing irreversible data loss under mid-swap I/O
    errors.
  - **OKF Read-Only Seal & Round-Trip Conservation:** `_seal_okf_files` re-applies `stat.S_IRUSR` to both L1 memories
    and L2 concepts after staging/rollback, and `load_l2_graph_from_okf` preserves `schema_version` on reload.
  - **Custom Backup Directory Isolation:** `_extra_excluded_entries` ensures custom `backup_dir` paths placed inside
    `store_dir` are excluded from snapshotting, staging, integrity symlink scans, and atomic swaps.

### 7. Efficiency & Parsimony (The Shannon Module)

* **Pillar:** Resource Hygiene, Concurrency, & Complexity Control
* **Verdict:** **Approved**
* **Analysis:**
  - `list_snapshots` executes a single `stat()` call per snapshot archive and sorts in memory with cached `st_mtime_ns`.
  - Read-only `preflight_audit` and `--dry-run` paths perform zero filesystem writes and avoid creating `.locks/` or
    `backups/` directories.
  - Snapshot creation streams through `tempfile.mkstemp` with immediate file-descriptor closure (`os.close(fd)`) before
    `tarfile.open`, preventing Windows file-handle contention, and automatically enables gzip compression at
    `>= 500 MB`.

### 8. Dialectical Synthesis (The Hegel Module)

* **Pillar:** Architectural Unity Across Harnesses
* **Verdict:** **Approved**
* **Analysis:**
  - EP-0125 reconciles immutable Merkle-sealed plain-text storage with long-term schema evolution by separating
    read-only agent/MCP runtime adapters from out-of-place administrative staging migrations.
  - `--global` and `--local` scope semantics are now uniform across `tur-adm clean`, `tur-adm migrate`,
    `tur-adm rollback`, `tur-adm backups list`, and `tur-adm backups prune`, with planned migration steps surfaced
    clearly during dry-run audits and properly escaped Rich scope tags.

### 9. First Principles Simplicity (The Feynman Module)

* **Pillar:** Mechanical Clarity & Grounded Technical Prose
* **Verdict:** **Approved**
* **Analysis:**
  - All core Python modules adhere strictly to the Policy vs. Mechanism Invariant (functional computer-science symbol
    names only) and Grounded Technical Prose Invariant (zero prestige modifiers or promotional hyperbole).
  - Delivered the full EP-0125 documentation plan: `docs/operations/storage-migrations.md`, migration troubleshooting
    in `docs/concepts/tri-partite-architecture.md`, Section 24 in `docs/usage.md`, updated `EP-0125` specification, and
    navigation entries in `zensical.toml`.

---

## Conclusion & Ratification

The Council of Giants **unanimously ratifies EP-0125** following full remediation and empirical verification.

### Concluded Actions

1. **Ratification:** [EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md) is ratified as
   implemented and compliant with all nine Council pillars.
2. **Documentation & Registry:** Published `docs/operations/storage-migrations.md`, updated
   `docs/concepts/tri-partite-architecture.md`, and registered both the operational guide and
   `reviews/REV-0009-EP-0125-council-review.md` in `zensical.toml`.
3. **Continuity:** Milestone recorded in the active session via `tur note`.
