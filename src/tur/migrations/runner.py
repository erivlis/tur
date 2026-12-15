"""
5-Stage Atomic Storage Migration Engine, Snapshot Manager, and Rollback Runner (EP-0125).

Stages:
  1. Pre-Flight Audit & Dry-Run (read-only Merkle & schema verification)
  2. Atomic Pre-Migration Tarball Snapshot (read-only 0o444)
  3. Out-of-Place Staging Transformation (.staging-<uuid>)
  4. Semantic & Merkle Integrity Verification (zero data loss proof)
  5. Reversible Atomic Directory Swap & Version Bump
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from tur._helpers import yaml_safe_load
from tur.locking import HEAVY_LOCK_TIMEOUT_SECONDS, state_lock
from tur.memory.storage import MemoryManager
from tur.migrations.base import (
    STATE_FILENAME,
    Migration,
    MigrationPlan,
    MigrationRegistry,
    MigrationResult,
    MigrationStepResult,
    RollbackResult,
    SnapshotInfo,
    default_registry,
    detect_storage_schema_version,
)
from tur.models import CURRENT_STORAGE_SCHEMA_VERSION
from tur.paths import BACKUPS_DIRNAME, PERSONAS_FILENAME, resolve_backups_dir

EXCLUDED_TOP_LEVEL_ENTRIES: frozenset[str] = frozenset({BACKUPS_DIRNAME, '.locks', 'models'})
SAFE_CLEANUP_PREFIXES: tuple[str, ...] = ('.staging-', '.rollback-')
RECOVERY_SWAP_PREFIX: str = '.swap-prev-'
TRANSIENT_PREFIXES: tuple[str, ...] = (*SAFE_CLEANUP_PREFIXES, RECOVERY_SWAP_PREFIX)
AUTO_COMPRESS_THRESHOLD_BYTES: int = 500 * 1024 * 1024  # 500 MB
_SNAPSHOT_NAME_RE = re.compile(
    r'^snapshot-v(?P<ver>\d+)-(?P<ts>\d{8}_\d{6})(?:_[0-9a-f]+)?(?P<ext>\.tar(?:\.gz)?)$'
)


class MigrationValidationError(RuntimeError):
    """Raised when Stage 1 or Stage 4 integrity/semantic verification fails."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        self.errors = errors or []
        super().__init__(message)


def _extra_excluded_entries(store_dir: Path, backup_dir: Path | None) -> frozenset[str]:
    """Return top-level entry name to exclude if *backup_dir* resides inside *store_dir*."""
    if backup_dir is None:
        return frozenset()
    try:
        rel = backup_dir.resolve().relative_to(store_dir.resolve())
    except ValueError:
        return frozenset()
    if rel.parts:
        return frozenset({rel.parts[0]})
    return frozenset()


def _is_excluded_entry(name: str, extra_excluded: frozenset[str] = frozenset()) -> bool:
    return name in EXCLUDED_TOP_LEVEL_ENTRIES or name in extra_excluded or name.startswith(TRANSIENT_PREFIXES)


def _scan_disallowed_symlinks(root_dir: Path, extra_excluded: frozenset[str] = frozenset()) -> list[str]:
    """Detect any symlinks within active storage entries of *root_dir*."""
    errors: list[str] = []
    if not root_dir.exists() or not root_dir.is_dir():
        return errors

    for entry in sorted(root_dir.iterdir()):
        if _is_excluded_entry(entry.name, extra_excluded):
            continue
        if entry.is_symlink():
            errors.append(f'{entry.name}: disallowed symlink in storage bank')
            continue
        if entry.is_dir():
            for dirpath, dirnames, filenames in os.walk(entry, followlinks=False):
                dp = Path(dirpath)
                for dname in list(dirnames):
                    cand = dp / dname
                    if cand.is_symlink():
                        errors.append(f'{cand.relative_to(root_dir)}: disallowed symlink in storage bank')
                        dirnames.remove(dname)
                for fname in filenames:
                    cand = dp / fname
                    if cand.is_symlink():
                        errors.append(f'{cand.relative_to(root_dir)}: disallowed symlink in storage bank')
    return errors


def _make_tree_writable(root: Path) -> None:
    """Recursively ensure non-symlink files and directories under *root* are user-writable."""
    if root.is_symlink() or not root.exists():
        return
    if root.is_file():
        with contextlib.suppress(OSError):
            os.chmod(root, stat.S_IRUSR | stat.S_IWUSR)
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        if not dp.is_symlink():
            with contextlib.suppress(OSError):
                os.chmod(dp, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        for name in filenames:
            target = dp / name
            if not target.is_symlink():
                with contextlib.suppress(OSError):
                    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        for name in dirnames:
            target = dp / name
            if not target.is_symlink():
                with contextlib.suppress(OSError):
                    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)


def _rmtree_force(path: Path) -> None:
    """Remove a directory tree safely even when it contains read-only (0o444) memory files."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        path.unlink(missing_ok=True)
        return
    _make_tree_writable(path)
    shutil.rmtree(path)


def _set_readonly(file_path: Path) -> None:
    """Apply read-only permissions (0o444 on POSIX, S_IREAD on Windows)."""
    mode = stat.S_IREAD if os.name == 'nt' else 0o444
    with contextlib.suppress(OSError):
        os.chmod(file_path, mode)


def _atomic_yaml_write(target_path: Path, data: Any) -> None:
    """Atomically write YAML data with fsync and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(dir=target_path.parent, prefix=f'.tmp_{target_path.name}_')
    try:
        with open(fd, 'w', encoding='utf-8') as f:
            yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
            f.flush()
            os.fsync(f.fileno())
        if target_path.exists():
            with contextlib.suppress(OSError):
                os.chmod(target_path, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp_str, target_path)
    except Exception:
        with contextlib.suppress(OSError):
            Path(tmp_str).unlink(missing_ok=True)
        raise


def _iter_store_memory_files(root_dir: Path) -> list[Path]:
    """Return all L1 memory files strictly contained inside *root_dir*."""
    personas_root = root_dir / 'personas'
    if not personas_root.exists() or not personas_root.is_dir():
        return []

    found: list[Path] = []
    seen: set[Path] = set()
    for p_dir in sorted(personas_root.iterdir()):
        if not p_dir.is_dir() or p_dir.is_symlink():
            continue
        mem_root = p_dir / 'memories'
        candidate_dirs = [
            mem_root / 'active',
            mem_root / 'archive',
            mem_root / 'subsumed',
            mem_root,
            p_dir / 'subsumed',
        ]
        for directory in candidate_dirs:
            if not directory.exists() or not directory.is_dir() or directory.is_symlink():
                continue
            for file_path in sorted(list(directory.glob('*.md')) + list(directory.glob('*.yaml'))):
                if file_path.is_symlink() or not file_path.is_file() or file_path in seen:
                    continue
                parent_name = file_path.parent.name
                is_legacy = parent_name == 'memories' and file_path.suffix == '.yaml'
                if parent_name not in ('active', 'archive', 'subsumed') and not is_legacy:
                    continue
                seen.add(file_path)
                found.append(file_path)
    return found


def _iter_store_concept_files(root_dir: Path) -> list[Path]:
    """Return all L2 OKF concept markdown files strictly contained inside *root_dir*."""
    personas_root = root_dir / 'personas'
    if not personas_root.exists() or not personas_root.is_dir():
        return []

    found: list[Path] = []
    for p_dir in sorted(personas_root.iterdir()):
        if not p_dir.is_dir() or p_dir.is_symlink():
            continue
        for bucket in ('active', 'archive'):
            c_dir = p_dir / 'concepts' / bucket
            if c_dir.exists() and c_dir.is_dir() and not c_dir.is_symlink():
                found.extend(sorted(f for f in c_dir.glob('*.md') if f.is_file() and not f.is_symlink()))
    return found


def _verify_concept_file(file_path: Path) -> str | None:
    """Verify that an L2 concept OKF file has valid YAML frontmatter, schema_version, and markdown body."""
    try:
        raw = file_path.read_text(encoding='utf-8')
        if not raw.startswith('---'):
            return 'Missing OKF frontmatter delimiter'
        parts = raw.split('---', 2)
        if len(parts) < 3:
            return 'Incomplete OKF frontmatter structure'
        data = yaml_safe_load(parts[1])
        if not isinstance(data, dict):
            return 'OKF frontmatter is not a YAML mapping'
        if 'schema_version' in data:
            sv = data['schema_version']
            if isinstance(sv, bool) or not isinstance(sv, int) or sv < 1:
                return f'Invalid concept schema_version: {sv!r}'
    except Exception as exc:
        return f'Failed to parse concept file: {exc}'
    return None


def _verify_metadata_yamls(root_dir: Path) -> list[str]:
    """Validate top-level and persona metadata YAML files inside *root_dir*."""
    errors: list[str] = []
    for fname in (PERSONAS_FILENAME, STATE_FILENAME):
        path = root_dir / fname
        if path.exists() and path.is_file() and not path.is_symlink():
            try:
                loaded = yaml_safe_load(path.read_text(encoding='utf-8'))
                if loaded is not None and not isinstance(loaded, dict):
                    errors.append(f'{fname}: root YAML value must be a mapping')
            except Exception as exc:
                errors.append(f'{fname}: invalid YAML ({exc})')

    personas_root = root_dir / 'personas'
    if personas_root.exists() and personas_root.is_dir():
        for sess_idx in sorted(personas_root.glob('*/sessions.yaml')):
            if sess_idx.is_symlink():
                continue
            try:
                loaded = yaml_safe_load(sess_idx.read_text(encoding='utf-8'))
                if loaded is not None and not isinstance(loaded, dict):
                    errors.append(f'{sess_idx.relative_to(root_dir)}: root YAML value must be a mapping')
            except Exception as exc:
                errors.append(f'{sess_idx.relative_to(root_dir)}: invalid YAML ({exc})')
    return errors


def verify_store_integrity(
    root_dir: Path,
    *,
    extra_excluded: frozenset[str] = frozenset(),
) -> tuple[int, list[str]]:
    """Verify containment, metadata YAML, and Merkle integrity of all files strictly inside *root_dir*.

    Returns ``(checked_file_count, error_messages)``.
    """
    errors: list[str] = _scan_disallowed_symlinks(root_dir, extra_excluded=extra_excluded)
    errors.extend(_verify_metadata_yamls(root_dir))
    checked = 0

    for mem_file in _iter_store_memory_files(root_dir):
        checked += 1
        err = MemoryManager._verify_file_integrity(mem_file)
        if err:
            errors.append(f'{mem_file.relative_to(root_dir)}: {err}')

    for concept_file in _iter_store_concept_files(root_dir):
        checked += 1
        err = _verify_concept_file(concept_file)
        if err:
            errors.append(f'{concept_file.relative_to(root_dir)}: {err}')

    return checked, errors


def _canonicalize_yaml_value(value: Any) -> Any:
    """Convert arbitrary YAML-parsed structures into deterministic, hashable/comparable tuples."""
    if isinstance(value, dict):
        return tuple(sorted((str(k), _canonicalize_yaml_value(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_canonicalize_yaml_value(item) for item in value)
    return value


def _fingerprint_memories(root_dir: Path) -> list[tuple[Any, ...]]:
    records: list[tuple[Any, ...]] = []
    for mem_file in _iter_store_memory_files(root_dir):
        mem = MemoryManager._load_file(mem_file)
        rel_parts = mem_file.relative_to(root_dir).parts
        persona_id = rel_parts[1] if len(rel_parts) > 1 else ''
        bucket = mem_file.parent.name
        if mem is None:
            records.append((persona_id, bucket, mem_file.name, None))
            continue
        links_sig = tuple(sorted((lnk.uri, lnk.relation) for lnk in mem.links))
        prov_sig = (
            (
                mem.provenance.observed_at.isoformat(),
                mem.provenance.git_sha,
                mem.provenance.source_agent,
                mem.provenance.source_harness,
                mem.provenance.context_ref,
            )
            if mem.provenance is not None
            else None
        )
        decay_sig = (
            (
                mem.decay.half_life_days,
                mem.decay.last_verified_at.isoformat(),
                mem.decay.staleness_status,
            )
            if mem.decay is not None
            else None
        )
        records.append(
            (
                persona_id,
                bucket,
                mem.timestamp.isoformat(),
                mem.type.value,
                mem.scope.value,
                mem.content,
                tuple(sorted(mem.tags)),
                mem.core_type,
                mem.derived_principle,
                mem.ethical_covenant,
                mem.status,
                mem.confidence,
                mem.source_session,
                links_sig,
                prov_sig,
                decay_sig,
                mem.redacted,
                mem.redacted_at.isoformat() if mem.redacted_at is not None else None,
                mem.redaction_reason,
                mem.id if mem.redacted else None,
                mem.embedding_model,
                tuple(mem.embedding_vector) if mem.embedding_vector is not None else None,
                mem.elevation_level,
                mem.falsification_resistance_score,
                mem.corroboration_count,
                mem.refutation_count,
                mem.degree_centrality,
                _canonicalize_yaml_value(mem.staged_principle),
            )
        )
    records.sort(key=repr)
    return records


def _fingerprint_concepts(root_dir: Path) -> list[tuple[Any, ...]]:
    records: list[tuple[Any, ...]] = []
    for concept_file in _iter_store_concept_files(root_dir):
        rel = str(concept_file.relative_to(root_dir)).replace('\\', '/')
        raw = concept_file.read_text(encoding='utf-8')
        parts = raw.split('---', 2)
        if len(parts) >= 3:
            fm = yaml_safe_load(parts[1]) or {}
            body = parts[2].strip()
        else:
            fm = {}
            body = raw.strip()
        if isinstance(fm, dict):
            relations = fm.get('relations') or []
            rel_sig = (
                tuple(
                    sorted(
                        (
                            str(r.get('target', '')),
                            str(r.get('type', '')),
                            float(r.get('confidence', 1.0)),
                            str(r.get('created_at', '')),
                        )
                        for r in relations
                        if isinstance(r, dict)
                    )
                )
                if isinstance(relations, list)
                else ()
            )
            meta_sig: tuple[Any, ...] = (
                fm.get('title'),
                fm.get('node_type'),
                tuple(sorted(str(t) for t in fm.get('tags', []))) if isinstance(fm.get('tags'), list) else (),
                tuple(sorted(str(s) for s in fm.get('sources', []))) if isinstance(fm.get('sources'), list) else (),
                float(fm.get('confidence', 1.0)),
                bool(fm.get('pinned', False)),
                fm.get('status'),
                _canonicalize_yaml_value(fm.get('provenance')),
                fm.get('decay_rate'),
                _canonicalize_yaml_value(fm.get('jtms_dilemma')),
                _canonicalize_yaml_value(fm.get('justifications')),
                rel_sig,
            )
        else:
            meta_sig = ()
        records.append((rel, body, meta_sig))
    records.sort(key=repr)
    return records


def _fingerprint_constitutions(root_dir: Path) -> list[tuple[Any, ...]]:
    records: list[tuple[Any, ...]] = []
    personas_root = root_dir / 'personas'
    if not personas_root.exists() or not personas_root.is_dir():
        return records

    for p_dir in sorted(personas_root.iterdir()):
        if not p_dir.is_dir() or p_dir.is_symlink():
            continue
        for fname in ('CONSTITUTION.md', 'persona.yaml'):
            fpath = p_dir / fname
            if not fpath.exists() or not fpath.is_file() or fpath.is_symlink():
                continue
            rel = str(fpath.relative_to(root_dir)).replace('\\', '/')
            raw = fpath.read_text(encoding='utf-8')
            if fname.endswith('.md') and raw.startswith('---'):
                parts = raw.split('---', 2)
                if len(parts) >= 3:
                    fm = yaml_safe_load(parts[1])
                    if isinstance(fm, dict):
                        fm_clean = {k: v for k, v in fm.items() if k != 'schema_version'}
                        records.append((rel, _canonicalize_yaml_value(fm_clean), parts[2].strip()))
                        continue
            elif fname.endswith('.yaml'):
                parsed = yaml_safe_load(raw)
                if isinstance(parsed, dict):
                    clean = {k: v for k, v in parsed.items() if k != 'schema_version'}
                    records.append((rel, _canonicalize_yaml_value(clean), ''))
                    continue
            records.append((rel, None, raw.strip()))
    records.sort(key=repr)
    return records


def _fingerprint_sessions(root_dir: Path) -> list[tuple[Any, ...]]:
    records: list[tuple[Any, ...]] = []
    personas_root = root_dir / 'personas'
    if not personas_root.exists() or not personas_root.is_dir():
        return records

    for p_dir in sorted(personas_root.iterdir()):
        if not p_dir.is_dir() or p_dir.is_symlink():
            continue
        candidates: list[Path] = []
        sess_idx = p_dir / 'sessions.yaml'
        if sess_idx.exists() and sess_idx.is_file() and not sess_idx.is_symlink():
            candidates.append(sess_idx)
        for s_dir in (p_dir / 'sessions', p_dir / 'sessions' / 'archive'):
            if s_dir.exists() and s_dir.is_dir() and not s_dir.is_symlink():
                candidates.extend(sorted(f for f in s_dir.glob('*.yaml') if f.is_file() and not f.is_symlink()))
        for fpath in candidates:
            rel = str(fpath.relative_to(root_dir)).replace('\\', '/')
            raw = fpath.read_text(encoding='utf-8')
            try:
                parsed = yaml_safe_load(raw)
                if isinstance(parsed, dict):
                    clean = {k: v for k, v in parsed.items() if k not in ('schema_version', 'storage_schema_version')}
                    records.append((rel, _canonicalize_yaml_value(clean)))
                else:
                    records.append((rel, _canonicalize_yaml_value(parsed)))
            except Exception:
                records.append((rel, raw))
    records.sort(key=repr)
    return records


def _fingerprint_sqlite_db(db_path: Path) -> tuple[Any, ...]:
    """Capture a deterministic table-and-row fingerprint of a SQLite database."""
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        table_sigs: list[tuple[str, tuple[tuple[Any, ...], ...]]] = []
        for table in tables:
            safe_table = table.replace('"', '""')
            rows = conn.execute(f'SELECT * FROM "{safe_table}"').fetchall()
            sorted_rows = tuple(sorted((tuple(r) for r in rows), key=repr))
            table_sigs.append((table, sorted_rows))
        return tuple(table_sigs)
    finally:
        conn.close()


def _fingerprint_ancillary_artifacts(root_dir: Path) -> list[tuple[Any, ...]]:
    """Capture semantic fingerprints for user.yaml, knowledge_graph.yaml, and SQLite DBs."""
    records: list[tuple[Any, ...]] = []
    user_yaml = root_dir / 'user.yaml'
    if user_yaml.exists() and user_yaml.is_file() and not user_yaml.is_symlink():
        parsed = yaml_safe_load(user_yaml.read_text(encoding='utf-8'))
        if isinstance(parsed, dict):
            clean = {k: v for k, v in parsed.items() if k not in ('schema_version', 'storage_schema_version')}
            records.append(('user.yaml', _canonicalize_yaml_value(clean)))
        else:
            records.append(('user.yaml', _canonicalize_yaml_value(parsed)))

    personas_root = root_dir / 'personas'
    if personas_root.exists() and personas_root.is_dir():
        for p_dir in sorted(personas_root.iterdir()):
            if not p_dir.is_dir() or p_dir.is_symlink():
                continue
            kg_path = p_dir / 'knowledge_graph.yaml'
            if kg_path.exists() and kg_path.is_file() and not kg_path.is_symlink():
                rel = str(kg_path.relative_to(root_dir)).replace('\\', '/')
                parsed = yaml_safe_load(kg_path.read_text(encoding='utf-8'))
                if isinstance(parsed, dict):
                    clean = {k: v for k, v in parsed.items() if k != 'schema_version'}
                    records.append((rel, _canonicalize_yaml_value(clean)))
                else:
                    records.append((rel, _canonicalize_yaml_value(parsed)))

    for entry in sorted(root_dir.iterdir()):
        if _is_excluded_entry(entry.name) or entry.is_symlink() or not entry.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(entry, followlinks=False):
            for fname in sorted(filenames):
                if not fname.endswith('.db'):
                    continue
                db_path = Path(dirpath) / fname
                if db_path.is_symlink():
                    continue
                rel = str(db_path.relative_to(root_dir)).replace('\\', '/')
                records.append((rel, _fingerprint_sqlite_db(db_path)))

    records.sort(key=repr)
    return records


def _collect_semantic_fingerprint(root_dir: Path) -> dict[str, list[tuple[Any, ...]]]:
    """Capture invariant semantic content across memories, concepts, constitutions, sessions, and ancillary state."""
    return {
        'memories': _fingerprint_memories(root_dir),
        'concepts': _fingerprint_concepts(root_dir),
        'constitutions': _fingerprint_constitutions(root_dir),
        'sessions': _fingerprint_sessions(root_dir),
        'ancillary': _fingerprint_ancillary_artifacts(root_dir),
    }


def _compare_semantic_fingerprints(
    before: dict[str, list[tuple[Any, ...]]],
    after: dict[str, list[tuple[Any, ...]]],
) -> list[str]:
    """Compare pre- and post-migration semantic fingerprints and return discrepancy messages."""
    errors: list[str] = []
    if len(before['memories']) != len(after['memories']):
        errors.append(
            f'Memory count mismatch after migration: before={len(before["memories"])}, after={len(after["memories"])}.'
        )
    elif before['memories'] != after['memories']:
        errors.append('Semantic memory content, metadata, links, provenance, or status changed during migration.')

    if len(before['concepts']) != len(after['concepts']):
        errors.append(
            f'Concept count mismatch after migration: before={len(before["concepts"])}, after={len(after["concepts"])}.'
        )
    elif before['concepts'] != after['concepts']:
        errors.append('L2 concept content, metadata, or relations changed during migration.')

    if len(before['constitutions']) != len(after['constitutions']):
        errors.append(
            'Persona constitution count mismatch after migration: '
            f'before={len(before["constitutions"])}, after={len(after["constitutions"])}.'
        )
    elif before['constitutions'] != after['constitutions']:
        errors.append('Persona constitution identity or axioms changed during migration.')

    if len(before['sessions']) != len(after['sessions']):
        errors.append(
            f'Session file count mismatch after migration: before={len(before["sessions"])}, '
            f'after={len(after["sessions"])}.'
        )
    elif before['sessions'] != after['sessions']:
        errors.append('Session manifest or session notes content changed during migration.')

    if len(before.get('ancillary', [])) != len(after.get('ancillary', [])):
        errors.append(
            f'Ancillary state count mismatch after migration: '
            f'before={len(before.get("ancillary", []))}, after={len(after.get("ancillary", []))}.'
        )
    elif before.get('ancillary', []) != after.get('ancillary', []):
        errors.append('Ancillary state (user.yaml, knowledge_graph.yaml, or SQLite DB) changed during migration.')
    return errors


def _compute_store_size_bytes(store_dir: Path, extra_excluded: frozenset[str] = frozenset()) -> int:
    total = 0
    for entry in store_dir.iterdir():
        if _is_excluded_entry(entry.name, extra_excluded) or entry.is_symlink():
            continue
        if entry.is_file():
            with contextlib.suppress(OSError):
                total += entry.stat().st_size
        elif entry.is_dir():
            for root, _dirs, files in os.walk(entry, followlinks=False):
                for fname in files:
                    cand = Path(root) / fname
                    if not cand.is_symlink():
                        with contextlib.suppress(OSError):
                            total += cand.stat().st_size
    return total


def _copy_store_to_staging(
    store_dir: Path,
    staging_dir: Path,
    extra_excluded: frozenset[str] = frozenset(),
) -> None:
    """Copy all active storage contents (excluding backups/locks/models/transient dirs) into staging."""
    symlink_errors = _scan_disallowed_symlinks(store_dir, extra_excluded=extra_excluded)
    if symlink_errors:
        raise PermissionError(f'Cannot stage storage bank containing symlinks: {symlink_errors[0]}')

    staging_dir.mkdir(parents=True, exist_ok=True)
    for entry in store_dir.iterdir():
        if _is_excluded_entry(entry.name, extra_excluded):
            continue
        target = staging_dir / entry.name
        if entry.is_dir():
            shutil.copytree(entry, target, symlinks=False)
        elif entry.is_file():
            shutil.copy2(entry, target)
    _make_tree_writable(staging_dir)


def _stamp_store_version(staging_dir: Path, target_version: int) -> None:
    """Record *target_version* in personas.yaml and/or state.yaml inside *staging_dir*."""
    stamped_any = False
    for fname in (PERSONAS_FILENAME, STATE_FILENAME):
        meta_path = staging_dir / fname
        if meta_path.exists() and meta_path.is_file():
            data = yaml_safe_load(meta_path.read_text(encoding='utf-8')) or {}
            if not isinstance(data, dict):
                raise MigrationValidationError(f"Metadata file '{fname}' is not a valid YAML mapping.")
            data['storage_schema_version'] = target_version
            _atomic_yaml_write(meta_path, data)
            stamped_any = True

    if not stamped_any:
        _atomic_yaml_write(staging_dir / STATE_FILENAME, {'storage_schema_version': target_version})


def _seal_okf_files(root_dir: Path) -> None:
    """Re-apply read-only seal to OKF L1 memory and L2 concept files after staging transformation."""
    for okf_file in (*_iter_store_memory_files(root_dir), *_iter_store_concept_files(root_dir)):
        if okf_file.suffix == '.md':
            with contextlib.suppress(OSError):
                os.chmod(okf_file, stat.S_IRUSR)


def safe_extract_tar(tar: tarfile.TarFile, dest_dir: Path) -> None:
    """Safely extract tar archive members preventing Tar Slip (CWE-22), symlinks, hardlinks, and devices."""
    from pathlib import PurePosixPath, PureWindowsPath

    resolved_dest = dest_dir.resolve()
    safe_members: list[tarfile.TarInfo] = []
    for member in tar.getmembers():
        if not (member.isfile() or member.isdir()):
            raise PermissionError(
                f"Archive contains a symlink or hardlink (disallowed entry): '{member.name}'"
            )
        raw_name = member.name
        win_path = PureWindowsPath(raw_name)
        posix_path = PurePosixPath(raw_name.replace('\\', '/'))
        if (
            raw_name.startswith(('/', '\\'))
            or bool(win_path.drive)
            or '..' in posix_path.parts
            or '..' in win_path.parts
        ):
            raise PermissionError(f"Archive contains a path traversal entry: '{member.name}'")

        member_path = (resolved_dest / posix_path).resolve()
        try:
            member_path.relative_to(resolved_dest)
        except ValueError as exc:
            raise PermissionError(f"Archive contains a path traversal entry: '{member.name}'") from exc
        safe_members.append(member)

    if hasattr(tarfile, 'data_filter'):
        tar.extractall(path=resolved_dest, members=safe_members, filter='data')
    else:
        tar.extractall(path=resolved_dest, members=safe_members)


def create_snapshot(
    store_dir: Path,
    *,
    schema_version: int | None = None,
    backup_dir: Path | None = None,
    compress: bool | None = None,
) -> Path:
    """Create an atomic, read-only (0o444) pre-migration tarball snapshot of *store_dir*."""
    resolved_store = store_dir.resolve()
    if not resolved_store.exists() or not resolved_store.is_dir():
        raise FileNotFoundError(f"Storage bank directory does not exist: '{resolved_store}'")

    version = schema_version if schema_version is not None else detect_storage_schema_version(resolved_store)
    target_backups = (backup_dir or resolve_backups_dir(resolved_store)).resolve()
    extra_excluded = _extra_excluded_entries(resolved_store, target_backups)

    symlink_errors = _scan_disallowed_symlinks(resolved_store, extra_excluded=extra_excluded)
    if symlink_errors:
        raise PermissionError(f'Cannot snapshot storage bank containing symlinks: {symlink_errors[0]}')

    target_backups.mkdir(parents=True, exist_ok=True)

    use_gzip = (
        compress
        if compress is not None
        else (_compute_store_size_bytes(resolved_store, extra_excluded=extra_excluded) >= AUTO_COMPRESS_THRESHOLD_BYTES)
    )
    timestamp = datetime.now(UTC).strftime('%Y%m%d_%H%M%S')
    short_id = uuid.uuid4().hex[:8]
    ext = '.tar.gz' if use_gzip else '.tar'
    snapshot_name = f'snapshot-v{version}-{timestamp}_{short_id}{ext}'
    snapshot_path = target_backups / snapshot_name
    tar_mode = 'w:gz' if use_gzip else 'w'

    def _reject_special_member(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo:
        if not (tarinfo.isfile() or tarinfo.isdir()):
            raise PermissionError(f"Cannot archive disallowed entry in snapshot: '{tarinfo.name}'")
        return tarinfo

    fd, tmp_str = tempfile.mkstemp(dir=target_backups, prefix=f'.tmp_{snapshot_name}_')
    os.close(fd)
    tmp_path = Path(tmp_str)
    try:
        with tarfile.open(tmp_path, mode=tar_mode) as tar:  # type: ignore[call-overload]
            for entry in sorted(resolved_store.iterdir()):
                if _is_excluded_entry(entry.name, extra_excluded):
                    continue
                tar.add(entry, arcname=entry.name, filter=_reject_special_member)
        os.replace(tmp_path, snapshot_path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise

    _set_readonly(snapshot_path)
    return snapshot_path


def list_snapshots(backup_dir: Path) -> list[SnapshotInfo]:
    """List backup snapshots in *backup_dir* ordered newest-first."""
    resolved = backup_dir.resolve()
    if not resolved.exists() or not resolved.is_dir():
        return []

    records: list[tuple[int, SnapshotInfo]] = []
    for candidate in resolved.iterdir():
        if not candidate.is_file() or candidate.is_symlink():
            continue
        match = _SNAPSHOT_NAME_RE.match(candidate.name)
        if not match:
            continue
        try:
            st = candidate.stat()
        except OSError:
            continue
        ver = int(match.group('ver'))
        ts_raw = match.group('ts')
        try:
            created = datetime.strptime(ts_raw, '%Y%m%d_%H%M%S').replace(tzinfo=UTC)
        except ValueError:
            created = datetime.fromtimestamp(st.st_mtime, tz=UTC)
        records.append(
            (
                st.st_mtime_ns,
                SnapshotInfo(
                    snapshot_id=candidate.name.removesuffix('.tar.gz').removesuffix('.tar'),
                    path=candidate.resolve(),
                    schema_version=ver,
                    created_at=created,
                    size_bytes=st.st_size,
                    compressed=match.group('ext') == '.tar.gz',
                ),
            )
        )

    records.sort(key=lambda item: (item[1].created_at, item[0]), reverse=True)
    return [info for _mtime_ns, info in records]


def resolve_snapshot(backup_dir: Path, snapshot_ref: str | None = None) -> Path:
    """Resolve a snapshot path by explicit path, ID, filename, or latest available snapshot."""
    if snapshot_ref is None:
        snaps = list_snapshots(backup_dir)
        if not snaps:
            raise FileNotFoundError(f"No migration snapshots found in '{backup_dir}'.")
        return snaps[0].path

    candidate_path = Path(snapshot_ref)
    if candidate_path.exists() and candidate_path.is_file():
        return candidate_path.resolve()

    snaps = list_snapshots(backup_dir)
    for snap in snaps:
        if snap.snapshot_id == snapshot_ref or snap.path.name == snapshot_ref:
            return snap.path

    prefix_matches = [s for s in snaps if s.snapshot_id.startswith(snapshot_ref)]
    if len(prefix_matches) == 1:
        return prefix_matches[0].path
    if len(prefix_matches) > 1:
        raise ValueError(f"Ambiguous snapshot prefix '{snapshot_ref}'; matches {len(prefix_matches)} snapshots.")

    raise FileNotFoundError(f"Snapshot '{snapshot_ref}' not found in '{backup_dir}'.")


def prune_snapshots(backup_dir: Path, *, keep: int = 5, dry_run: bool = False) -> list[Path]:
    """Prune older migration snapshots in *backup_dir*, retaining the newest *keep* archives."""
    if keep < 0:
        raise ValueError('keep must be >= 0.')
    snaps = list_snapshots(backup_dir)
    to_remove = [s.path for s in snaps[keep:]]
    if dry_run:
        return to_remove

    removed: list[Path] = []
    for path in to_remove:
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        path.unlink(missing_ok=True)
        removed.append(path)
    return removed


def _checkpoint_store_sqlite_dbs(
    store_dir: Path,
    extra_excluded: frozenset[str] = frozenset(),
) -> None:
    """Flush SQLite WAL journals into main `.db` files before snapshotting or staging."""
    for entry in sorted(store_dir.iterdir()):
        if _is_excluded_entry(entry.name, extra_excluded) or entry.is_symlink() or not entry.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(entry, followlinks=False):
            for fname in sorted(filenames):
                if not fname.endswith('.db'):
                    continue
                db_path = Path(dirpath) / fname
                if db_path.is_symlink():
                    continue
                conn = sqlite3.connect(db_path, timeout=5.0)
                try:
                    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                finally:
                    conn.close()


def _acquire_runtime_locks(
    store_dir: Path,
    stack: contextlib.ExitStack,
    extra_excluded: frozenset[str] = frozenset(),
) -> None:
    """Acquire any existing runtime locks (session.lock, compaction.lock) in deterministic order."""
    lock_paths: list[Path] = []
    for entry in sorted(store_dir.iterdir()):
        if _is_excluded_entry(entry.name, extra_excluded) or entry.is_symlink() or not entry.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(entry, followlinks=False):
            dp = Path(dirpath)
            if dp.name != '.locks':
                continue
            for fname in sorted(filenames):
                if fname in ('session.lock', 'compaction.lock'):
                    lock_paths.append(dp / fname)
    for lock_path in sorted(set(lock_paths)):
        stack.enter_context(state_lock(lock_path, timeout=HEAVY_LOCK_TIMEOUT_SECONDS))


def _validate_extracted_snapshot(staging_dir: Path, snapshot_path: Path) -> None:
    """Verify an extracted snapshot contains at least one valid Tur storage artifact."""
    top_entries = [e for e in staging_dir.iterdir() if not _is_excluded_entry(e.name)]
    if not top_entries:
        raise MigrationValidationError(
            f"Snapshot '{snapshot_path.name}' is empty; refusing to overwrite active storage.",
            errors=['Empty snapshot archive'],
        )
    has_manifest = any((staging_dir / name).is_file() for name in (PERSONAS_FILENAME, STATE_FILENAME, 'user.yaml'))
    has_tur_dir = any(
        (staging_dir / dname).is_dir() and any((staging_dir / dname).iterdir())
        for dname in ('personas', 'memories', 'sessions')
    )
    if not (has_manifest or has_tur_dir):
        raise MigrationValidationError(
            f"Snapshot '{snapshot_path.name}' does not contain a recognizable Tur storage bank; "
            'refusing to overwrite active storage.',
            errors=['Archive lacks Tur storage manifests and directories'],
        )


def _atomic_swap_store(
    store_dir: Path,
    staging_dir: Path,
    run_id: str,
    *,
    extra_excluded: frozenset[str] = frozenset(),
) -> None:
    """Atomically swap staged entries into *store_dir* with full reverse-swap rollback on error."""
    backup_prev = store_dir / f'.swap-prev-{run_id}'
    backup_prev.mkdir(parents=True, exist_ok=True)

    active_entries = [e for e in store_dir.iterdir() if not _is_excluded_entry(e.name, extra_excluded)]
    staged_entries = [e for e in staging_dir.iterdir() if not _is_excluded_entry(e.name, extra_excluded)]

    moved_to_prev: list[str] = []
    moved_to_active: list[str] = []
    try:
        for entry in active_entries:
            os.replace(entry, backup_prev / entry.name)
            moved_to_prev.append(entry.name)

        for entry in staged_entries:
            os.replace(entry, store_dir / entry.name)
            moved_to_active.append(entry.name)
    except Exception:
        # Roll back partial swap in reverse order; keep backup_prev if any restore fails
        restore_failed = False
        for name in reversed(moved_to_active):
            active_target = store_dir / name
            if active_target.exists():
                try:
                    os.replace(active_target, staging_dir / name)
                except OSError:
                    restore_failed = True
        for name in reversed(moved_to_prev):
            prev_target = backup_prev / name
            if prev_target.exists():
                try:
                    os.replace(prev_target, store_dir / name)
                except OSError:
                    restore_failed = True
        if not restore_failed and not any(backup_prev.iterdir()):
            with contextlib.suppress(OSError):
                _rmtree_force(backup_prev)
        raise

    _rmtree_force(backup_prev)


class MigrationRunner:
    """Orchestrates EP-0125's 5-stage storage migration lifecycle and snapshot rollback."""

    def __init__(
        self,
        store_dir: Path,
        *,
        registry: MigrationRegistry | None = None,
        backup_dir: Path | None = None,
    ) -> None:
        self.store_dir = store_dir.resolve()
        self.registry = registry if registry is not None else default_registry
        self.backup_dir = (backup_dir or resolve_backups_dir(self.store_dir)).resolve()
        self._extra_excluded = _extra_excluded_entries(self.store_dir, self.backup_dir)

    def _lock_target(self) -> Path:
        locks_dir = self.store_dir / '.locks'
        locks_dir.mkdir(parents=True, exist_ok=True)
        return locks_dir / 'migration.lock'

    def preflight_audit(self, target_version: int | None = None) -> MigrationPlan:
        """Stage 1: Read-only audit of storage integrity and migration plan computation."""
        if not self.store_dir.exists() or not self.store_dir.is_dir():
            raise FileNotFoundError(f"Storage bank directory does not exist: '{self.store_dir}'")

        current_ver = detect_storage_schema_version(self.store_dir)
        effective_target = (
            target_version
            if target_version is not None
            else self.registry.latest_version(CURRENT_STORAGE_SCHEMA_VERSION)
        )
        chain = self.registry.get_path(current_ver, effective_target)
        checked_files, integrity_errors = verify_store_integrity(
            self.store_dir,
            extra_excluded=self._extra_excluded,
        )

        steps_summary = [
            {
                'source_version': step.source_version,
                'target_version': step.target_version,
                'name': step.name,
                'description': step.description,
            }
            for step in chain
        ]
        return MigrationPlan(
            store_dir=self.store_dir,
            current_version=current_ver,
            target_version=effective_target,
            needs_migration=len(chain) > 0,
            file_count=checked_files,
            steps=steps_summary,
            preflight_errors=integrity_errors,
        )

    def _run_staged_steps(
        self,
        chain: list[Migration],
        staging_dir: Path,
        target_version: int,
    ) -> list[MigrationStepResult]:
        step_results: list[MigrationStepResult] = []
        for step in chain:
            result = step.upgrade(staging_dir)
            if not isinstance(result, MigrationStepResult):
                raise MigrationValidationError(
                    f"Migration step '{step.name}' returned {type(result).__name__} instead of MigrationStepResult."
                )
            if result.source_version != step.source_version or result.target_version != step.target_version:
                raise MigrationValidationError(
                    f"Migration step '{step.name}' reported version transition "
                    f'V{result.source_version}->V{result.target_version}, expected '
                    f'V{step.source_version}->V{step.target_version}.'
                )
            step_results.append(result)
        _stamp_store_version(staging_dir, target_version)
        return step_results

    def _verify_staged(
        self,
        staging_dir: Path,
        chain: list[Migration],
        before_fingerprint: dict[str, list[tuple[Any, ...]]],
        target_version: int,
    ) -> int:
        checked_files, integrity_errors = verify_store_integrity(staging_dir)
        after_fingerprint = _collect_semantic_fingerprint(staging_dir)
        semantic_errors = _compare_semantic_fingerprints(before_fingerprint, after_fingerprint)

        version_errors: list[str] = []
        try:
            staged_ver = detect_storage_schema_version(staging_dir)
            if staged_ver != target_version:
                version_errors.append(
                    f'Staged schema version mismatch: expected V{target_version}, detected V{staged_ver}.'
                )
        except Exception as exc:
            version_errors.append(f'Failed to detect staged schema version: {exc}')

        custom_errors: list[str] = []
        for step in chain:
            custom_errors.extend(step.validate_staged(staging_dir))

        all_errors = [*integrity_errors, *semantic_errors, *version_errors, *custom_errors]
        if all_errors:
            raise MigrationValidationError(
                f'Stage 4 verification failed with {len(all_errors)} error(s): ' + '; '.join(all_errors[:5]),
                errors=all_errors,
            )
        return checked_files

    def migrate(
        self,
        *,
        target_version: int | None = None,
        dry_run: bool = False,
        compress_snapshot: bool | None = None,
    ) -> MigrationResult:
        """Execute the 5-stage atomic migration lifecycle on *self.store_dir*."""
        plan = self.preflight_audit(target_version=target_version)
        if plan.preflight_errors:
            raise MigrationValidationError(
                f'Stage 1 pre-flight audit failed with {len(plan.preflight_errors)} integrity error(s): '
                + '; '.join(plan.preflight_errors[:5]),
                errors=plan.preflight_errors,
            )

        if dry_run or not plan.needs_migration:
            return MigrationResult(
                store_dir=self.store_dir,
                previous_version=plan.current_version,
                new_version=plan.target_version if dry_run else plan.current_version,
                dry_run=dry_run,
                snapshot_path=None,
                steps_executed=[],
                verified_files=plan.file_count,
            )

        with contextlib.ExitStack() as lock_stack:
            lock_stack.enter_context(state_lock(self._lock_target(), timeout=HEAVY_LOCK_TIMEOUT_SECONDS))
            _acquire_runtime_locks(self.store_dir, lock_stack, extra_excluded=self._extra_excluded)
            _checkpoint_store_sqlite_dbs(self.store_dir, extra_excluded=self._extra_excluded)

            # Re-verify current version, migration path, and integrity under exclusive lock (TOCTOU safe)
            locked_version = detect_storage_schema_version(self.store_dir)
            if locked_version >= plan.target_version:
                return MigrationResult(
                    store_dir=self.store_dir,
                    previous_version=locked_version,
                    new_version=locked_version,
                    dry_run=False,
                    snapshot_path=None,
                    steps_executed=[],
                    verified_files=plan.file_count,
                )

            chain = self.registry.get_path(locked_version, plan.target_version)
            _checked, locked_errors = verify_store_integrity(
                self.store_dir,
                extra_excluded=self._extra_excluded,
            )
            if locked_errors:
                raise MigrationValidationError(
                    f'Stage 1 pre-flight audit failed under lock with {len(locked_errors)} integrity error(s): '
                    + '; '.join(locked_errors[:5]),
                    errors=locked_errors,
                )

            before_fingerprint = _collect_semantic_fingerprint(self.store_dir)

            # Stage 2: Atomic pre-migration snapshot
            snapshot_path = create_snapshot(
                self.store_dir,
                schema_version=locked_version,
                backup_dir=self.backup_dir,
                compress=compress_snapshot,
            )

            # Stage 3: Out-of-place staging transformation
            run_id = uuid.uuid4().hex[:12]
            staging_dir = self.store_dir / f'.staging-{run_id}'
            try:
                _copy_store_to_staging(
                    self.store_dir,
                    staging_dir,
                    extra_excluded=self._extra_excluded,
                )
                step_results = self._run_staged_steps(chain, staging_dir, plan.target_version)

                # Stage 4: Semantic & Merkle verification
                verified_files = self._verify_staged(
                    staging_dir,
                    chain,
                    before_fingerprint,
                    plan.target_version,
                )
                _seal_okf_files(staging_dir)

                # Stage 5: Atomic swap & version bump
                _atomic_swap_store(
                    self.store_dir,
                    staging_dir,
                    run_id,
                    extra_excluded=self._extra_excluded,
                )
                MemoryManager.clear_cache()
            finally:
                _rmtree_force(staging_dir)

            return MigrationResult(
                store_dir=self.store_dir,
                previous_version=locked_version,
                new_version=plan.target_version,
                dry_run=False,
                snapshot_path=snapshot_path,
                steps_executed=step_results,
                verified_files=verified_files,
            )

    def rollback(self, snapshot_ref: str | None = None) -> RollbackResult:
        """Restore *self.store_dir* atomically from a verified pre-migration snapshot."""
        if not self.store_dir.exists() or not self.store_dir.is_dir():
            raise FileNotFoundError(f"Storage bank directory does not exist: '{self.store_dir}'")

        snapshot_path = resolve_snapshot(self.backup_dir, snapshot_ref)
        with contextlib.ExitStack() as lock_stack:
            lock_stack.enter_context(state_lock(self._lock_target(), timeout=HEAVY_LOCK_TIMEOUT_SECONDS))
            _acquire_runtime_locks(self.store_dir, lock_stack, extra_excluded=self._extra_excluded)
            _checkpoint_store_sqlite_dbs(self.store_dir, extra_excluded=self._extra_excluded)

            run_id = uuid.uuid4().hex[:12]
            staging_dir = self.store_dir / f'.rollback-{run_id}'
            staging_dir.mkdir(parents=True, exist_ok=True)
            try:
                with tarfile.open(snapshot_path, mode='r:*') as tar:
                    safe_extract_tar(tar, staging_dir)

                _validate_extracted_snapshot(staging_dir, snapshot_path)

                verified_files, errors = verify_store_integrity(staging_dir)
                if errors:
                    raise MigrationValidationError(
                        f"Snapshot '{snapshot_path.name}' failed integrity verification: " + '; '.join(errors[:5]),
                        errors=errors,
                    )

                restored_version = detect_storage_schema_version(staging_dir)
                _seal_okf_files(staging_dir)
                _atomic_swap_store(
                    self.store_dir,
                    staging_dir,
                    run_id,
                    extra_excluded=self._extra_excluded,
                )
                MemoryManager.clear_cache()
            finally:
                _rmtree_force(staging_dir)

            return RollbackResult(
                store_dir=self.store_dir,
                snapshot_path=snapshot_path,
                restored_version=restored_version,
                verified_files=verified_files,
            )


def restore_snapshot(
    store_dir: Path,
    snapshot_ref: str | None = None,
    *,
    backup_dir: Path | None = None,
) -> RollbackResult:
    """Convenience function to restore *store_dir* from a pre-migration snapshot."""
    runner = MigrationRunner(store_dir, backup_dir=backup_dir)
    return runner.rollback(snapshot_ref=snapshot_ref)
