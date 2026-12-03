"""
Storage Evolution and Migration Protocol package (EP-0125).
"""

from tur.migrations.base import (
    Migration,
    MigrationPlan,
    MigrationRegistry,
    MigrationResult,
    MigrationStepResult,
    RollbackResult,
    SnapshotInfo,
    default_registry,
    detect_storage_schema_version,
    ensure_storage_compatible,
)
from tur.migrations.runner import (
    MigrationRunner,
    MigrationValidationError,
    create_snapshot,
    list_snapshots,
    prune_snapshots,
    resolve_snapshot,
    restore_snapshot,
    safe_extract_tar,
    verify_store_integrity,
)
from tur.models import (
    CURRENT_STORAGE_SCHEMA_VERSION,
    MIN_SUPPORTED_STORAGE_SCHEMA_VERSION,
    StorageMigrationRequired,
    StorageMigrationRequiredError,
)

__all__ = [
    'CURRENT_STORAGE_SCHEMA_VERSION',
    'MIN_SUPPORTED_STORAGE_SCHEMA_VERSION',
    'Migration',
    'MigrationPlan',
    'MigrationRegistry',
    'MigrationResult',
    'MigrationRunner',
    'MigrationStepResult',
    'MigrationValidationError',
    'RollbackResult',
    'SnapshotInfo',
    'StorageMigrationRequired',
    'StorageMigrationRequiredError',
    'create_snapshot',
    'default_registry',
    'detect_storage_schema_version',
    'ensure_storage_compatible',
    'list_snapshots',
    'prune_snapshots',
    'resolve_snapshot',
    'restore_snapshot',
    'safe_extract_tar',
    'verify_store_integrity',
]
