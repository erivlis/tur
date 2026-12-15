---
title: "Storage Migrations & Rollback Operations"
description: "Operational reference for Tur storage schema versioning, the 5-stage atomic migration lifecycle, snapshot management, and rollback recovery (EP-0125)."
icon: lucide/database-backup
---

# Storage Migrations & Rollback Operations

Tur persists persona state as plain-text YAML manifests and Open Knowledge Format (OKF) Markdown files across two
isolated storage banks:

- **Global Traveler store (`~/.tur/` or `$TUR_HOME`)** — portable persona identities, universal memories, and shared
  models.
- **Local Terrain store (`<workspace>/.tur/`)** — workspace-scoped session state, incarnation memories, and local
  indexes.

[EP-0125](../proposals/EP-0125-storage-evolution-and-migration-protocol.md) defines how these storage banks evolve
across schema versions without in-place mutation or data loss.

## 1. Schema Versioning Contract

Every storage bank and OKF document carries an explicit positive integer schema version:

- **Storage manifests (`personas.yaml` and `state.yaml`):**
  ```yaml
  storage_schema_version: 1
  ```
- **OKF L1 memories and L2 concepts (YAML frontmatter):**
  ```yaml
  ---
  schema_version: 1
  hash: a1b2c3d4e5f6...
  ---
  ```

Files created before EP-0125 omit `storage_schema_version` or `schema_version` and are interpreted read-only as schema
version `1`.

### Runtime Non-Mutation Invariant

Agent-facing commands (`tur wake`, `tur status`, `tur recall`, `tur introspect`, `tur learn`, `tur note`, `tur sleep`)
and MCP server tools never rewrite storage schemas silently. When a storage bank's detected version is outside the
supported range `[MIN_SUPPORTED_STORAGE_SCHEMA_VERSION, CURRENT_STORAGE_SCHEMA_VERSION]`, runtime loaders raise
`StorageMigrationRequiredError` (`StorageMigrationRequired`) and direct the operator to run `tur-adm migrate` or
upgrade Tur.

## 2. The 5-Stage Atomic Migration Lifecycle

All persistent migrations execute through `MigrationRunner` (`src/tur/migrations/runner.py`) under an exclusive file
lock (`<store>/.locks/migration.lock`):

1. **Stage 1 — Pre-Flight Audit (Read-Only):** Detects current schema version, resolves the sequential step chain
   ($V_n \to V_{n+1} \to \dots \to V_k$), rejects disallowed symlinks, validates YAML manifests (`personas.yaml`,
   `state.yaml`, `sessions.yaml`), and verifies SHA-256 Merkle hashes for all L1 memories and L2 concept frontmatter.
2. **Stage 2 — Atomic Pre-Migration Snapshot:** Archives active storage contents (excluding `backups/`, `.locks/`,
   `models/`, and transient directories) into `<store>/backups/snapshot-v{ver}-{YYYYMMDD_HHMMSS}_{short_id}.tar`
   (or `.tar.gz` when `--compress` is set or store size is `>= 500 MB`) using atomic write-and-replace and read-only
   permissions (`0o444` on POSIX, read-only attribute on Windows).
3. **Stage 3 — Out-of-Place Staging Transformation:** Copies active storage into `<store>/.staging-<uuid>/`, executes
   each registered `Migration.upgrade(staging_dir)` step sequentially, and stamps `storage_schema_version` in staged
   manifests.
4. **Stage 4 — Semantic & Merkle Integrity Verification:** Re-verifies Merkle hashes, OKF schemas, staged target
   version, custom step validators, and pre/post semantic fingerprints across all L1 memories (content, tags,
   timestamps, links, provenance, decay, status, redaction fields), L2 concepts (body, metadata, relations), persona
   constitutions (`CONSTITUTION.md` / `persona.yaml`), and session manifests/notes. Any failure aborts before swap and
   removes the staging directory while leaving active storage untouched.
5. **Stage 5 — Reversible Atomic Swap:** Re-seals OKF L1 and L2 Markdown files read-only (`0o400`), swaps active
   entries into `.swap-prev-<run_id>`, moves verified staged entries into place via `os.replace`, clears in-process
   memory caches, and cleans up `.swap-prev-<run_id>`. If an I/O failure occurs mid-swap, entries are restored in
   reverse order and `.swap-prev-<run_id>` is retained if any reverse restore fails.

## 3. Administrative CLI Reference (`tur-adm`)

All migration, rollback, and snapshot commands live exclusively in the human-facing `tur-adm` binary.

```bash
# Preview migration status and planned steps without modifying disk
tur-adm migrate --dry-run

# Migrate all detected storage banks (global + local)
tur-adm migrate --yes

# Migrate only local workspace storage to a specific version with gzip compression
tur-adm migrate --local --target 2 --compress --yes

# List available snapshots (table or JSON)
tur-adm backups list
tur-adm backups list --json

# Restore from the latest snapshot (specify --global or --local when both stores have snapshots)
tur-adm rollback --local --yes

# Restore from a specific snapshot ID, prefix, or archive path
tur-adm rollback --snapshot snapshot-v1-20261202_083000_a1b2c3d4 --yes

# Prune older snapshots while keeping the newest N per store
tur-adm backups prune --keep 5 --dry-run
tur-adm backups prune --keep 5 --yes

# Storage hygiene: remove abandoned .staging-/.rollback- dirs and old snapshots
# (.swap-prev-* recovery dirs are preserved unless --include-swap-recovery is passed)
tur-adm clean --keep-snapshots 5 --yes
```

## 4. Troubleshooting

| Symptom | Cause | Resolution |
|:--------|:------|:-----------|
| `StorageMigrationRequired: schema version X is newer than supported version Y` | Store was migrated by a newer release of Tur. | Upgrade Tur to a release supporting schema `X`, or restore an older snapshot via `tur-adm rollback`. |
| `StorageMigrationRequired: Inconsistent storage_schema_version` | `personas.yaml` and `state.yaml` disagree on `storage_schema_version`. | Inspect both files or restore a verified pre-migration snapshot with `tur-adm rollback`. |
| `Stage 1 pre-flight audit failed` | A memory file failed SHA-256 Merkle verification, YAML is malformed, or a disallowed symlink exists inside active storage. | Repair or remove the reported artifact before re-running `tur-adm migrate --dry-run`. |
| `Both global and local storage banks have migration snapshots` | `tur-adm rollback` was invoked without `--global` or `--local` while both banks hold snapshots. | Re-run with `--global`, `--local`, or an explicit `--snapshot <id>`. |
| Leftover `.staging-*` or `.rollback-*` directory | Hard process kill (`SIGKILL`) or power loss during Stage 3/4 extraction. | Active storage remains intact; run `tur-adm clean --dry-run` then `tur-adm clean` to inspect and remove transient directories. |
| Leftover `.swap-prev-*` directory | Hard process kill or I/O error during Stage 5 atomic swap. | **Do not delete blindly.** Inspect active storage and `.swap-prev-*`, or restore from the pre-migration snapshot via `tur-adm rollback`. Only pass `tur-adm clean --include-swap-recovery` after confirming active storage is intact. |
