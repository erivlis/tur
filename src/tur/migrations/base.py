"""
Storage schema versioning, compatibility checks, and migration registry for Tur (EP-0125).
"""

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from tur._helpers import yaml_safe_load
from tur.models import (
    CURRENT_STORAGE_SCHEMA_VERSION,
    MIN_SUPPORTED_STORAGE_SCHEMA_VERSION,
    StorageMigrationRequiredError,
)
from tur.paths import PERSONAS_FILENAME

STATE_FILENAME = 'state.yaml'


class MigrationStepResult(BaseModel):
    """Summary of a single discrete schema migration step (V_n -> V_{n+1})."""

    source_version: int = Field(..., ge=1)
    target_version: int = Field(..., ge=2)
    name: str
    files_scanned: int = Field(default=0, ge=0)
    files_modified: int = Field(default=0, ge=0)
    summary: str = ''


class MigrationPlan(BaseModel):
    """Pre-flight audit and dry-run migration plan for a storage bank."""

    store_dir: Path
    current_version: int = Field(..., ge=1)
    target_version: int = Field(..., ge=1)
    needs_migration: bool
    file_count: int = Field(default=0, ge=0)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    preflight_errors: list[str] = Field(default_factory=list)


class MigrationResult(BaseModel):
    """Result returned after executing or previewing a storage migration."""

    store_dir: Path
    previous_version: int = Field(..., ge=1)
    new_version: int = Field(..., ge=1)
    dry_run: bool = False
    snapshot_path: Path | None = None
    steps_executed: list[MigrationStepResult] = Field(default_factory=list)
    verified_files: int = Field(default=0, ge=0)
    rolled_back: bool = False


class SnapshotInfo(BaseModel):
    """Metadata describing a pre-migration backup snapshot tarball."""

    snapshot_id: str
    path: Path
    schema_version: int | None = None
    created_at: datetime
    size_bytes: int = Field(..., ge=0)
    compressed: bool = False


class RollbackResult(BaseModel):
    """Result returned after restoring a storage bank from a snapshot."""

    store_dir: Path
    snapshot_path: Path
    restored_version: int = Field(..., ge=1)
    verified_files: int = Field(default=0, ge=0)


class Migration(ABC):
    """Base contract for deterministic storage schema migrations (V_n -> V_{n+1})."""

    source_version: int
    target_version: int
    name: str
    description: str = ''

    @abstractmethod
    def upgrade(self, staging_dir: Path) -> MigrationStepResult:
        """Transform files strictly inside *staging_dir* from source_version to target_version."""

    def validate_staged(self, staging_dir: Path) -> list[str]:
        """Optional domain validation over *staging_dir* after upgrade. Return error strings if invalid."""
        return []


class MigrationRegistry:
    """Ordered registry of discrete storage migrations supporting V_n -> V_{n+1} step resolution."""

    def __init__(self) -> None:
        self._steps: dict[tuple[int, int], Migration] = {}

    def register(self, migration: Migration) -> None:
        """Register a migration step validating monotonic +1 version progression."""
        src = migration.source_version
        dst = migration.target_version
        if isinstance(src, bool) or not isinstance(src, int) or src < 1:
            raise ValueError(f'Migration source_version must be an int >= 1 (got {src!r}).')
        if isinstance(dst, bool) or not isinstance(dst, int) or dst != src + 1:
            raise ValueError(f'Migration must increment version by 1 (got {src!r} -> {dst!r}).')
        if not isinstance(migration.name, str) or not migration.name.strip():
            raise ValueError(f'Migration for {src} -> {dst} must define a non-empty name.')
        key = (src, dst)
        if key in self._steps:
            raise ValueError(f'Migration for {src} -> {dst} is already registered.')
        self._steps[key] = migration

    def get_path(self, from_version: int, to_version: int) -> list[Migration]:
        """Resolve the sequential migration chain from *from_version* to *to_version*."""
        if (
            isinstance(from_version, bool)
            or not isinstance(from_version, int)
            or from_version < 1
            or isinstance(to_version, bool)
            or not isinstance(to_version, int)
            or to_version < 1
        ):
            raise ValueError(f'Schema versions must be ints >= 1 (got {from_version!r} -> {to_version!r}).')
        if to_version < from_version:
            raise ValueError(
                f'Downgrade from schema version {from_version} to {to_version} is not supported via migrate; '
                'use `tur-adm rollback` with a snapshot instead.'
            )
        if from_version == to_version:
            return []

        chain: list[Migration] = []
        current = from_version
        while current < to_version:
            key = (current, current + 1)
            step = self._steps.get(key)
            if step is None:
                raise ValueError(
                    f'No migration registered for schema transition V{current} -> V{current + 1} '
                    f'(requested V{from_version} -> V{to_version}).'
                )
            chain.append(step)
            current += 1
        return chain

    def list_migrations(self) -> list[Migration]:
        """Return all registered migrations sorted by source version."""
        return [self._steps[key] for key in sorted(self._steps)]

    def latest_version(self, base_version: int = CURRENT_STORAGE_SCHEMA_VERSION) -> int:
        """Return the highest reachable schema version across base_version and registered steps."""
        if not self._steps:
            return base_version
        return max(base_version, *(dst for _, dst in self._steps))


default_registry = MigrationRegistry()


def _parse_version_from_yaml(
    file_path: Path,
    store_dir: Path,
    *,
    strict: bool = True,
) -> int | None:
    """Read storage_schema_version from a YAML metadata file without modifying disk."""
    if not file_path.exists() or not file_path.is_file():
        return None
    try:
        with open(file_path, encoding='utf-8') as f:
            data = yaml_safe_load(f)
    except Exception as exc:
        if not strict:
            return None
        raise StorageMigrationRequiredError(
            store_dir,
            0,
            CURRENT_STORAGE_SCHEMA_VERSION,
            reason=(
                f"Corrupt or unreadable metadata in '{file_path}': {exc}. "
                'Inspect the YAML file or restore a verified snapshot via `tur-adm rollback`.'
            ),
        ) from exc
    if data is None:
        return None
    if not isinstance(data, dict):
        if not strict:
            return None
        raise StorageMigrationRequiredError(
            store_dir,
            0,
            CURRENT_STORAGE_SCHEMA_VERSION,
            reason=(
                f"Invalid metadata root in '{file_path}': expected mapping, got {type(data).__name__}. "
                'Inspect the YAML file or restore a verified snapshot via `tur-adm rollback`.'
            ),
        )
    if 'storage_schema_version' not in data:
        return None
    raw = data['storage_schema_version']
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise StorageMigrationRequiredError(
            store_dir,
            0,
            CURRENT_STORAGE_SCHEMA_VERSION,
            reason=(
                f"Invalid 'storage_schema_version' ({raw!r}) in '{file_path}'. "
                'Run `tur-adm migrate` or inspect the storage metadata.'
            ),
        )
    return raw


def detect_storage_schema_version(store_dir: Path, *, strict: bool = True) -> int:
    """Inspect *store_dir* (read-only) and return its effective storage schema version.

    Checks ``personas.yaml`` and ``state.yaml``. When neither file explicitly defines
    ``storage_schema_version``, returns ``1`` for backwards compatibility with pre-EP-0125 stores.
    """
    resolved = store_dir.resolve()
    personas_ver = _parse_version_from_yaml(resolved / PERSONAS_FILENAME, resolved, strict=True)
    state_ver = _parse_version_from_yaml(resolved / STATE_FILENAME, resolved, strict=strict)

    if personas_ver is not None and state_ver is not None and personas_ver != state_ver:
        raise StorageMigrationRequiredError(
            resolved,
            min(personas_ver, state_ver),
            max(personas_ver, state_ver),
            reason=(
                f"Inconsistent storage_schema_version in '{resolved}': "
                f'{PERSONAS_FILENAME}={personas_ver} vs {STATE_FILENAME}={state_ver}. '
                'Run `tur-adm migrate` or `tur-adm rollback` to reconcile.'
            ),
        )

    if personas_ver is not None:
        return personas_ver
    if state_ver is not None:
        return state_ver
    return 1


def ensure_storage_compatible(
    store_dir: Path,
    *,
    min_version: int = MIN_SUPPORTED_STORAGE_SCHEMA_VERSION,
    max_version: int = CURRENT_STORAGE_SCHEMA_VERSION,
) -> int:
    """Verify read-only that *store_dir* is within supported schema bounds.

    Raises StorageMigrationRequiredError if the detected schema version is outside
    [min_version, max_version]. Never writes to disk.
    """
    if not store_dir.exists():
        return CURRENT_STORAGE_SCHEMA_VERSION
    version = detect_storage_schema_version(store_dir, strict=False)
    if version < min_version or version > max_version:
        raise StorageMigrationRequiredError(store_dir, version, max_version)
    return version
