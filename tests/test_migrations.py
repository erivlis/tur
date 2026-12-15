"""
Comprehensive test suite for EP-0125: Storage Evolution and Migration Protocol.
"""

from __future__ import annotations

import io
import json
import os
import stat
import tarfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from typer.testing import CliRunner

from tur import persona, session
from tur._helpers import yaml_safe_load
from tur.cli.admin import app as admin_app
from tur.memory import MemoryManager
from tur.migrations import (
    CURRENT_STORAGE_SCHEMA_VERSION,
    Migration,
    MigrationRegistry,
    MigrationRunner,
    MigrationStepResult,
    MigrationValidationError,
    StorageMigrationRequired,
    create_snapshot,
    detect_storage_schema_version,
    ensure_storage_compatible,
    list_snapshots,
    prune_snapshots,
    resolve_snapshot,
    safe_extract_tar,
    verify_store_integrity,
)
from tur.models import Memory, MemoryScope, MemoryType, PersonaIndex, PersonaIndexEntry, SystemState


def _build_synthetic_v1_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    num_memories: int = 50,
    num_concepts: int = 10,
) -> tuple[Path, str]:
    """Create an isolated V1 storage bank with OKF memories and L2 concept files."""
    store_dir = tmp_path / 'store'
    store_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('TUR_HOME', str(store_dir))
    monkeypatch.setenv('TUR_PROJECT_DIR', str(tmp_path))
    MemoryManager.clear_cache()

    pid = str(uuid4())
    p_dir = store_dir / 'personas' / pid
    p_dir.mkdir(parents=True, exist_ok=True)
    (p_dir / 'CONSTITUTION.md').write_text(
        '---\nname: Synthetic\nversion: 1.0.0\naleph: Test\n---\n# Persona Constitution: Synthetic\n',
        encoding='utf-8',
    )

    idx = PersonaIndex(
        storage_schema_version=1,
        personas=[PersonaIndexEntry(id=pid, name='Synthetic', version='1.0.0')],  # type: ignore[arg-type]
    )
    (store_dir / 'personas.yaml').write_text(
        yaml.dump(idx.model_dump(mode='json'), sort_keys=False),
        encoding='utf-8',
    )
    state = SystemState(storage_schema_version=1, active_persona_id=pid)  # type: ignore[arg-type]
    (store_dir / 'state.yaml').write_text(
        yaml.dump(state.model_dump(mode='json'), sort_keys=False),
        encoding='utf-8',
    )

    mm = MemoryManager(base_dir=p_dir, local_base_dir=p_dir)
    base_ts = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(num_memories):
        mem = Memory(
            timestamp=base_ts + timedelta(seconds=i),
            type=MemoryType.FACT if i % 2 == 0 else MemoryType.INSIGHT,
            scope=MemoryScope.UNIVERSAL,
            tags=[f'tag-{i % 5}', 'synthetic'],
            content=f'Synthetic memory payload #{i} with invariant text.',
        )
        mm.save(mem)

    concepts_dir = p_dir / 'concepts' / 'active'
    concepts_dir.mkdir(parents=True, exist_ok=True)
    for j in range(num_concepts):
        frontmatter = {
            'schema_version': 1,
            'type': 'L2 Concept',
            'title': f'Concept {j}',
            'node_type': 'Concept',
            'status': 'active',
        }
        yaml_part = yaml.dump(frontmatter, sort_keys=False)
        (concepts_dir / f'concept-{j}.md').write_text(
            f'---\n{yaml_part}---\n\n# Details\n\nConcept body #{j}.\n',
            encoding='utf-8',
        )

    return store_dir, pid


class _BumpOkfSchemaMigration(Migration):
    """Valid deterministic migration bumping OKF frontmatter schema_version from src -> dst."""

    def __init__(self, source_version: int = 1, target_version: int = 2) -> None:
        self.source_version = source_version
        self.target_version = target_version
        self.name = f'okf_v{source_version}_to_v{target_version}'
        self.description = f'Upgrade OKF frontmatter schema_version from {source_version} to {target_version}.'

    def upgrade(self, staging_dir: Path) -> MigrationStepResult:
        scanned = 0
        modified = 0
        for md_file in sorted(staging_dir.rglob('*.md')):
            if md_file.name == 'CONSTITUTION.md':
                continue
            scanned += 1
            raw = md_file.read_text(encoding='utf-8')
            if not raw.startswith('---'):
                continue
            parts = raw.split('---', 2)
            if len(parts) < 3:
                continue
            data = yaml_safe_load(parts[1]) or {}
            if not isinstance(data, dict):
                continue
            data['schema_version'] = self.target_version
            new_yaml = yaml.dump(data, sort_keys=False, default_flow_style=False)
            md_file.write_text(f'---\n{new_yaml}---{parts[2]}', encoding='utf-8')
            modified += 1
        return MigrationStepResult(
            source_version=self.source_version,
            target_version=self.target_version,
            name=self.name,
            files_scanned=scanned,
            files_modified=modified,
            summary=f'Updated {modified} OKF document(s) to schema_version={self.target_version}.',
        )


class _CrashingMigration(Migration):
    source_version = 1
    target_version = 2
    name = 'crashing_v1_to_v2'
    description = 'Simulates a mid-migration crash halfway through Stage 3.'

    def upgrade(self, staging_dir: Path) -> MigrationStepResult:
        # Mutate one file inside staging before crashing
        for md_file in staging_dir.rglob('*.md'):
            md_file.write_text('PARTIAL WRITE BEFORE CRASH', encoding='utf-8')
            break
        raise RuntimeError('Simulated power loss during Stage 3 staging transformation')


class _CorruptingMigration(Migration):
    source_version = 1
    target_version = 2
    name = 'corrupting_v1_to_v2'
    description = 'Mutates memory body text silently without preserving content.'

    def upgrade(self, staging_dir: Path) -> MigrationStepResult:
        for md_file in sorted((staging_dir / 'personas').rglob('memories/active/*.md')):
            raw = md_file.read_text(encoding='utf-8')
            md_file.write_text(raw + '\nCORRUPTED LINE\n', encoding='utf-8')
            break
        return MigrationStepResult(
            source_version=1,
            target_version=2,
            name=self.name,
            files_scanned=1,
            files_modified=1,
        )


# -----------------------------------------------------------------------------
# EP-0125 TEST PLAN 1: SYNTHETIC SCHEMA UPGRADE (50 MEMORIES + 10 CONCEPTS)
# -----------------------------------------------------------------------------


def test_synthetic_schema_upgrade_v1_to_v2_preserves_content_and_merkle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=50, num_concepts=10)
    p_dir = store_dir / 'personas' / pid

    before_memories = MemoryManager(base_dir=p_dir, local_base_dir=p_dir).load_all()
    assert len(before_memories) == 50
    before_tuples = [(m.id, m.timestamp.isoformat(), m.content, sorted(m.tags)) for m in before_memories]

    registry = MigrationRegistry()
    registry.register(_BumpOkfSchemaMigration(1, 2))
    runner = MigrationRunner(store_dir, registry=registry)

    # Dry run first: zero disk mutations
    dry_result = runner.migrate(target_version=2, dry_run=True)
    assert dry_result.dry_run is True
    assert dry_result.snapshot_path is None
    assert detect_storage_schema_version(store_dir) == 1
    assert list_snapshots(store_dir / 'backups') == []

    # Real migration
    result = runner.migrate(target_version=2, dry_run=False)
    assert result.previous_version == 1
    assert result.new_version == 2
    assert result.verified_files == 60
    assert result.snapshot_path is not None
    assert result.snapshot_path.exists()
    assert not (result.snapshot_path.stat().st_mode & stat.S_IWUSR)

    # Verify version bumped and no transient staging directories remain
    assert detect_storage_schema_version(store_dir) == 2
    assert not list(store_dir.glob('.staging-*'))
    assert not list(store_dir.glob('.swap-prev-*'))

    # Verify 100% Merkle integrity and exact byte-for-byte content/timestamp preservation
    checked, errors = verify_store_integrity(store_dir)
    assert checked == 60
    assert errors == []

    after_memories = MemoryManager(base_dir=p_dir, local_base_dir=p_dir).load_all()
    assert len(after_memories) == 50
    assert all(m.schema_version == 2 for m in after_memories)
    after_tuples = [(m.id, m.timestamp.isoformat(), m.content, sorted(m.tags)) for m in after_memories]
    assert after_tuples == before_tuples

    for concept_file in (p_dir / 'concepts' / 'active').glob('*.md'):
        fm = yaml_safe_load(concept_file.read_text(encoding='utf-8').split('---', 2)[1])
        assert fm['schema_version'] == 2


# -----------------------------------------------------------------------------
# EP-0125 TEST PLAN 2: INTERRUPTED MIGRATION & STAGE 4 REJECTION
# -----------------------------------------------------------------------------


def test_interrupted_migration_leaves_active_store_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=5, num_concepts=2)

    registry = MigrationRegistry()
    registry.register(_CrashingMigration())
    runner = MigrationRunner(store_dir, registry=registry)

    with pytest.raises(RuntimeError, match='Simulated power loss'):
        runner.migrate(target_version=2)

    assert detect_storage_schema_version(store_dir) == 1
    assert not list(store_dir.glob('.staging-*'))
    assert not list(store_dir.glob('.swap-prev-*'))
    checked, errors = verify_store_integrity(store_dir)
    assert checked == 7
    assert errors == []


def test_stage4_rejects_corrupted_migration_and_preserves_active_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=5, num_concepts=2)

    registry = MigrationRegistry()
    registry.register(_CorruptingMigration())
    runner = MigrationRunner(store_dir, registry=registry)

    with pytest.raises(MigrationValidationError, match='Stage 4 verification failed'):
        runner.migrate(target_version=2)

    assert detect_storage_schema_version(store_dir) == 1
    assert not list(store_dir.glob('.staging-*'))
    checked, errors = verify_store_integrity(store_dir)
    assert checked == 7
    assert errors == []


def test_stage1_preflight_blocks_migration_on_tampered_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=3, num_concepts=1)
    mem_file = next((store_dir / 'personas' / pid / 'memories' / 'active').glob('*.md'))
    os.chmod(mem_file, stat.S_IRUSR | stat.S_IWUSR)
    mem_file.write_text(mem_file.read_text(encoding='utf-8') + '\nTAMPERED\n', encoding='utf-8')

    registry = MigrationRegistry()
    registry.register(_BumpOkfSchemaMigration(1, 2))
    runner = MigrationRunner(store_dir, registry=registry)

    with pytest.raises(MigrationValidationError, match='Stage 1 pre-flight audit failed'):
        runner.migrate(target_version=2)
    assert list_snapshots(store_dir / 'backups') == []


# -----------------------------------------------------------------------------
# EP-0125 TEST PLAN 3: SNAPSHOT RESTORE & ROLLBACK VERIFICATION
# -----------------------------------------------------------------------------


@pytest.mark.parametrize('compress', [False, True])
def test_snapshot_rollback_restores_exact_v1_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compress: bool):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=8, num_concepts=3)
    p_dir = store_dir / 'personas' / pid
    original_ids = [m.id for m in MemoryManager(base_dir=p_dir, local_base_dir=p_dir).load_all()]

    registry = MigrationRegistry()
    registry.register(_BumpOkfSchemaMigration(1, 2))
    runner = MigrationRunner(store_dir, registry=registry)

    mig_res = runner.migrate(target_version=2, compress_snapshot=compress)
    assert detect_storage_schema_version(store_dir) == 2
    assert mig_res.snapshot_path is not None
    assert mig_res.snapshot_path.name.endswith('.tar.gz' if compress else '.tar')

    rb_res = runner.rollback()
    assert rb_res.restored_version == 1
    assert rb_res.verified_files == 11
    assert detect_storage_schema_version(store_dir) == 1

    restored_mems = MemoryManager(base_dir=p_dir, local_base_dir=p_dir).load_all()
    assert [m.id for m in restored_mems] == original_ids
    assert all(m.schema_version == 1 for m in restored_mems)
    checked, errors = verify_store_integrity(store_dir)
    assert checked == 11
    assert errors == []


# -----------------------------------------------------------------------------
# CONTAINMENT & RUNTIME NON-MUTATION INVARIANTS
# -----------------------------------------------------------------------------


def test_safe_extract_tar_blocks_path_traversal_and_symlinks(tmp_path: Path):
    dest = tmp_path / 'extract'
    dest.mkdir()

    # Path traversal archive
    traversal_tar = tmp_path / 'evil_traversal.tar'
    with tarfile.open(traversal_tar, 'w') as tar:
        info = tarfile.TarInfo(name='../escaped.txt')
        payload = b'pwned'
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))

    with tarfile.open(traversal_tar, 'r') as tar, pytest.raises(PermissionError, match='path traversal'):
        safe_extract_tar(tar, dest)
    assert not (tmp_path / 'escaped.txt').exists()

    # Symlink archive
    symlink_tar = tmp_path / 'evil_symlink.tar'
    with tarfile.open(symlink_tar, 'w') as tar:
        info = tarfile.TarInfo(name='bad_link')
        info.type = tarfile.SYMTYPE
        info.linkname = '/etc/passwd'
        tar.addfile(info)

    with tarfile.open(symlink_tar, 'r') as tar, pytest.raises(PermissionError, match='disallowed entry'):
        safe_extract_tar(tar, dest)


def test_runtime_non_mutation_guard_raises_on_incompatible_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / 'workspace'
    tur_dir = ws / '.tur'
    tur_dir.mkdir(parents=True)
    global_dir = tmp_path / 'global_tur'
    global_dir.mkdir(parents=True)

    monkeypatch.setenv('TUR_HOME', str(global_dir))
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))

    # Legacy unstamped store defaults cleanly to v1 without mutating disk
    state_file = tur_dir / 'state.yaml'
    state_file.write_text('active_session_id: sess-legacy\n', encoding='utf-8')
    assert detect_storage_schema_version(tur_dir) == 1
    assert ensure_storage_compatible(tur_dir) == CURRENT_STORAGE_SCHEMA_VERSION
    assert 'storage_schema_version' not in state_file.read_text(encoding='utf-8')

    # Future incompatible schema raises StorageMigrationRequired in load_system_state
    state_file.write_text('storage_schema_version: 99\nactive_session_id: sess-future\n', encoding='utf-8')
    with pytest.raises(StorageMigrationRequired, match='schema version 99'):
        session.load_system_state(workspace_dir=ws)

    # Incompatible global personas.yaml raises StorageMigrationRequired in get_active_persona_id
    (global_dir / 'personas.yaml').write_text('storage_schema_version: 99\npersonas: []\n', encoding='utf-8')
    with pytest.raises(StorageMigrationRequired, match='schema version 99'):
        persona.get_active_persona_id()

    # Mismatched personas.yaml vs state.yaml raises StorageMigrationRequired
    (global_dir / 'personas.yaml').write_text('storage_schema_version: 1\npersonas: []\n', encoding='utf-8')
    (global_dir / 'state.yaml').write_text('storage_schema_version: 2\n', encoding='utf-8')
    with pytest.raises(StorageMigrationRequired, match='Inconsistent storage_schema_version'):
        detect_storage_schema_version(global_dir)


def test_registry_validation_and_snapshot_pruning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reg = MigrationRegistry()
    reg.register(_BumpOkfSchemaMigration(1, 2))
    reg.register(_BumpOkfSchemaMigration(2, 3))

    chain = reg.get_path(1, 3)
    assert [(m.source_version, m.target_version) for m in chain] == [(1, 2), (2, 3)]
    assert reg.latest_version() == 3

    with pytest.raises(ValueError, match='already registered'):
        reg.register(_BumpOkfSchemaMigration(1, 2))
    with pytest.raises(ValueError, match='increment version by 1'):
        reg.register(_BumpOkfSchemaMigration(1, 3))
    with pytest.raises(ValueError, match='Downgrade'):
        reg.get_path(3, 1)
    with pytest.raises(ValueError, match='No migration registered'):
        reg.get_path(1, 4)

    # Snapshot listing, resolution, and pruning (read-only tarballs on Windows & POSIX)
    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    b_dir = store_dir / 'backups'
    for _ in range(3):
        create_snapshot(store_dir, schema_version=1, backup_dir=b_dir)
        time.sleep(0.02)

    snaps = list_snapshots(b_dir)
    assert len(snaps) == 3
    assert resolve_snapshot(b_dir) == snaps[0].path
    assert resolve_snapshot(b_dir, snaps[1].snapshot_id) == snaps[1].path

    dry_prune = prune_snapshots(b_dir, keep=1, dry_run=True)
    assert len(dry_prune) == 2
    assert len(list_snapshots(b_dir)) == 3

    removed = prune_snapshots(b_dir, keep=1, dry_run=False)
    assert len(removed) == 2
    assert len(list_snapshots(b_dir)) == 1


# -----------------------------------------------------------------------------
# ADMIN CLI TESTS: tur-adm migrate / rollback / backups / clean
# -----------------------------------------------------------------------------


def _mock_tty(monkeypatch: pytest.MonkeyPatch, *, is_tty: bool) -> None:
    import sys

    real_stdout = sys.stdout

    class _StdoutProxy:
        def __getattr__(self, attr: str):
            if attr == 'isatty':
                return lambda: is_tty
            return getattr(real_stdout, attr)

    monkeypatch.setattr('tur.cli.common.sys.stdout', _StdoutProxy())


def test_admin_cli_migrate_rollback_backups_and_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner_cli = CliRunner()
    ws = tmp_path / 'project'
    local_tur = ws / '.tur'
    global_tur = tmp_path / 'global'
    local_tur.mkdir(parents=True)
    global_tur.mkdir(parents=True)

    monkeypatch.setenv('TUR_HOME', str(global_tur))
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))
    monkeypatch.chdir(ws)
    _mock_tty(monkeypatch, is_tty=True)
    MemoryManager.clear_cache()

    pid = str(uuid4())
    p_dir = local_tur / 'personas' / pid
    p_dir.mkdir(parents=True)
    idx = PersonaIndex(
        storage_schema_version=1,
        personas=[PersonaIndexEntry(id=pid, name='CliTest', version='1.0.0')],  # type: ignore[arg-type]
    )
    (local_tur / 'personas.yaml').write_text(yaml.dump(idx.model_dump(mode='json'), sort_keys=False), encoding='utf-8')
    (local_tur / 'state.yaml').write_text('storage_schema_version: 1\n', encoding='utf-8')

    mm = MemoryManager(base_dir=p_dir, local_base_dir=p_dir)
    mm.save(Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='CLI migration fact.'))

    # 1. Up-to-date migrate dry-run
    res_noop = runner_cli.invoke(admin_app, ['migrate', '--local', '--dry-run'])
    assert res_noop.exit_code == 0, res_noop.output
    assert 'already at the target schema version' in res_noop.output

    # 2. Register V1 -> V2 on a custom registry patched into default_registry
    custom_reg = MigrationRegistry()
    custom_reg.register(_BumpOkfSchemaMigration(1, 2))
    monkeypatch.setattr('tur.migrations.runner.default_registry', custom_reg)

    res_dry = runner_cli.invoke(admin_app, ['migrate', '--local', '--target', '2', '--dry-run'])
    assert res_dry.exit_code == 0, res_dry.output
    assert 'Dry run completed' in res_dry.output
    assert 'okf_v1_to_v2' in res_dry.output
    assert detect_storage_schema_version(local_tur) == 1

    res_mig = runner_cli.invoke(admin_app, ['migrate', '--local', '--target', '2', '--yes'])
    assert res_mig.exit_code == 0, res_mig.output
    assert 'Migrated v1 -> v2' in res_mig.output
    assert detect_storage_schema_version(local_tur) == 2

    # 3. backups list --json
    res_list = runner_cli.invoke(admin_app, ['backups', 'list', '--local', '--json'])
    assert res_list.exit_code == 0, res_list.output
    listed = json.loads(res_list.output)
    assert len(listed) == 1
    assert listed[0]['schema_version'] == 1

    # 4. rollback --local --yes
    res_rb = runner_cli.invoke(admin_app, ['rollback', '--local', '--yes'])
    assert res_rb.exit_code == 0, res_rb.output
    assert 'Restored storage bank to schema v1' in res_rb.output
    assert detect_storage_schema_version(local_tur) == 1

    # 5. Create extra snapshot + dangling staging dir and test clean --keep-snapshots + backups prune
    create_snapshot(local_tur, schema_version=1)
    dangling_stage = local_tur / '.staging-abandoned123'
    dangling_stage.mkdir()
    (dangling_stage / 'orphan.txt').write_text('leftover', encoding='utf-8')

    res_clean = runner_cli.invoke(admin_app, ['clean', '--local', '--keep-snapshots', '1', '--yes'])
    assert res_clean.exit_code == 0, res_clean.output
    assert not dangling_stage.exists()
    assert len(list_snapshots(local_tur / 'backups')) == 1

    res_prune = runner_cli.invoke(admin_app, ['backups', 'prune', '--local', '--keep', '0', '--yes'])
    assert res_prune.exit_code == 0, res_prune.output
    assert list_snapshots(local_tur / 'backups') == []


# -----------------------------------------------------------------------------
# COUNCIL OF GIANTS REGRESSION TESTS (REV-0009)
# -----------------------------------------------------------------------------


def test_multistep_migration_v1_to_v3_preserves_l1_metadata_l2_relations_and_seals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tur.memory.introspection import load_l2_graph_from_okf
    from tur.models import MemoryDecay, MemoryLink, MemoryProvenance

    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    p_dir = store_dir / 'personas' / pid

    # Add a rich L1 memory with links, provenance, decay, and pending_approval status
    mm = MemoryManager(base_dir=p_dir, local_base_dir=p_dir)
    rich_mem = Memory(
        timestamp=datetime(2026, 2, 1, 10, 0, 0),
        type=MemoryType.CORE,
        scope=MemoryScope.UNIVERSAL,
        tags=['core', 'covenant'],
        content='Preserve human ratification gate.',
        links=[MemoryLink(uri='session://sess-001', relation='consolidated_from')],
        source_session='sess-001',
        core_type='existential_alignment',
        status='pending_approval',
        confidence=0.85,
        provenance=MemoryProvenance(
            observed_at=datetime(2026, 2, 1, 10, 0, 0),
            git_sha='abc1234',
            source_agent='antigravity',
            source_harness='mcp',
            context_ref='EP-0125',
        ),
        decay=MemoryDecay(
            half_life_days=90.0,
            last_verified_at=datetime(2026, 2, 1, 10, 0, 0),
            staleness_status='fresh',
        ),
    )
    mm.save(rich_mem)

    # Add an L2 concept with relations and a session file
    c_path = p_dir / 'concepts' / 'active' / 'concept-0.md'
    os.chmod(c_path, stat.S_IRUSR | stat.S_IWUSR)
    c_fm = {
        'schema_version': 1,
        'type': 'L2 Concept',
        'title': 'Concept 0',
        'node_type': 'Concept',
        'confidence': 0.9,
        'pinned': True,
        'status': 'active',
        'relations': [{'target': '/concepts/active/concept-1.md', 'type': 'supports', 'confidence': 0.8}],
    }
    c_path.write_text(
        f'---\n{yaml.dump(c_fm, sort_keys=False)}---\n\n# Details\n\nConcept body #0.\n',
        encoding='utf-8',
    )
    (p_dir / 'sessions.yaml').write_text('sessions: []\n', encoding='utf-8')

    reg = MigrationRegistry()
    reg.register(_BumpOkfSchemaMigration(1, 2))
    reg.register(_BumpOkfSchemaMigration(2, 3))
    runner = MigrationRunner(store_dir, registry=reg)

    res = runner.migrate(target_version=3)
    assert res.previous_version == 1
    assert res.new_version == 3
    assert len(res.steps_executed) == 2
    assert detect_storage_schema_version(store_dir) == 3

    # Verify L2 concept file is re-sealed read-only and load_l2_graph_from_okf preserves schema_version=3
    assert not (c_path.stat().st_mode & stat.S_IWUSR)
    graph = load_l2_graph_from_okf(p_dir)
    assert graph is not None
    assert graph.nodes['concept-0']['schema_version'] == 3


def test_stage4_rejects_l2_relation_drop_constitution_loss_and_session_tamper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    p_dir = store_dir / 'personas' / pid
    (p_dir / 'sessions.yaml').write_text('sessions:\n  - id: sess-1\n    status: ended\n', encoding='utf-8')
    c_path = p_dir / 'concepts' / 'active' / 'concept-0.md'
    c_fm = {
        'schema_version': 1,
        'type': 'L2 Concept',
        'title': 'Concept 0',
        'node_type': 'Concept',
        'status': 'active',
        'relations': [{'target': '/concepts/active/other.md', 'type': 'supports', 'confidence': 0.9}],
    }
    c_path.write_text(
        f'---\n{yaml.dump(c_fm, sort_keys=False)}---\n\n# Details\n\nConcept body #0.\n',
        encoding='utf-8',
    )

    class _DropConceptRelationMigration(Migration):
        source_version = 1
        target_version = 2
        name = 'drop_concept_relation'

        def upgrade(self, staging_dir: Path) -> MigrationStepResult:
            cf = staging_dir / 'personas' / pid / 'concepts' / 'active' / 'concept-0.md'
            raw = cf.read_text(encoding='utf-8')
            parts = raw.split('---', 2)
            data = yaml_safe_load(parts[1])
            data.pop('relations', None)
            data['schema_version'] = 2
            cf.write_text(f'---\n{yaml.dump(data, sort_keys=False)}---{parts[2]}', encoding='utf-8')
            return MigrationStepResult(source_version=1, target_version=2, name=self.name)

    class _DeleteConstitutionMigration(Migration):
        source_version = 1
        target_version = 2
        name = 'delete_constitution'

        def upgrade(self, staging_dir: Path) -> MigrationStepResult:
            (staging_dir / 'personas' / pid / 'CONSTITUTION.md').unlink()
            return MigrationStepResult(source_version=1, target_version=2, name=self.name)

    class _WipeSessionIndexMigration(Migration):
        source_version = 1
        target_version = 2
        name = 'wipe_sessions'

        def upgrade(self, staging_dir: Path) -> MigrationStepResult:
            (staging_dir / 'personas' / pid / 'sessions.yaml').write_text('sessions: []\n', encoding='utf-8')
            return MigrationStepResult(source_version=1, target_version=2, name=self.name)

    for bad_mig, expected_msg in [
        (_DropConceptRelationMigration(), 'L2 concept content, metadata, or relations changed'),
        (_DeleteConstitutionMigration(), 'Persona constitution count mismatch'),
        (_WipeSessionIndexMigration(), 'Session manifest or session notes content changed'),
    ]:
        reg = MigrationRegistry()
        reg.register(bad_mig)
        runner = MigrationRunner(store_dir, registry=reg)
        with pytest.raises(MigrationValidationError, match=expected_msg):
            runner.migrate(target_version=2)
        assert detect_storage_schema_version(store_dir) == 1


def test_safe_extract_tar_blocks_hardlinks_absolute_and_backslash_traversal(tmp_path: Path):
    dest = tmp_path / 'extract'
    dest.mkdir()

    # Hardlink
    hardlink_tar = tmp_path / 'evil_hardlink.tar'
    with tarfile.open(hardlink_tar, 'w') as tar:
        info = tarfile.TarInfo(name='hardlink.txt')
        info.type = tarfile.LNKTYPE
        info.linkname = '/etc/passwd'
        tar.addfile(info)
    with tarfile.open(hardlink_tar, 'r') as tar, pytest.raises(PermissionError, match='disallowed entry'):
        safe_extract_tar(tar, dest)

    # Absolute path
    abs_tar = tmp_path / 'evil_abs.tar'
    with tarfile.open(abs_tar, 'w') as tar:
        info = tarfile.TarInfo(name='/etc/evil.txt')
        payload = b'bad'
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    with tarfile.open(abs_tar, 'r') as tar, pytest.raises(PermissionError, match='path traversal'):
        safe_extract_tar(tar, dest)

    # Windows backslash traversal
    bs_tar = tmp_path / 'evil_backslash.tar'
    with tarfile.open(bs_tar, 'w') as tar:
        info = tarfile.TarInfo(name=r'..\escaped_win.txt')
        payload = b'bad'
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    with tarfile.open(bs_tar, 'r') as tar, pytest.raises(PermissionError, match='path traversal'):
        safe_extract_tar(tar, dest)


def test_symlink_containment_blocks_preflight_snapshot_and_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from tur.migrations.runner import _copy_store_to_staging

    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=1, num_concepts=0)
    outside = tmp_path / 'secret.txt'
    outside.write_text('do not leak', encoding='utf-8')
    link_path = store_dir / 'leak_link.txt'
    try:
        os.symlink(outside, link_path)
    except (OSError, NotImplementedError):
        # Fallback for unprivileged Windows environments: simulate a symlink entry deterministically
        link_path.write_text('simulated symlink', encoding='utf-8')
        real_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            'is_symlink',
            lambda self: True if self.name == 'leak_link.txt' else real_is_symlink(self),
        )

    _checked, errors = verify_store_integrity(store_dir)
    assert any('disallowed symlink' in e for e in errors)

    with pytest.raises(PermissionError, match='symlinks'):
        create_snapshot(store_dir, schema_version=1)

    with pytest.raises(PermissionError, match='symlinks'):
        _copy_store_to_staging(store_dir, store_dir / '.staging-test')


def test_rollback_rejects_corrupted_snapshot_and_preserves_active_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    reg = MigrationRegistry()
    reg.register(_BumpOkfSchemaMigration(1, 2))
    runner = MigrationRunner(store_dir, registry=reg)
    runner.migrate(target_version=2)
    assert detect_storage_schema_version(store_dir) == 2

    # Craft a corrupted snapshot containing a tampered memory file
    bad_snap = store_dir / 'backups' / 'snapshot-v1-20261202_000001_deadbeef.tar'
    with tarfile.open(bad_snap, 'w') as tar:
        tampered_mem = (
            b'---\nschema_version: 1\nhash: deadbeef\ntimestamp: 2026-01-01T12:00:00\n'
            b'memory_type: fact\nscope: universal\n---\nCorrupted content.\n'
        )
        info = tarfile.TarInfo(name=f'personas/{pid}/memories/active/20260101_deadbeef.md')
        info.size = len(tampered_mem)
        tar.addfile(info, io.BytesIO(tampered_mem))

    with pytest.raises(MigrationValidationError, match='failed integrity verification'):
        runner.rollback(snapshot_ref=bad_snap.name)

    # Active store remains untouched at V2 with zero integrity errors
    assert detect_storage_schema_version(store_dir) == 2
    _checked, errors = verify_store_integrity(store_dir)
    assert errors == []


def test_atomic_swap_reverse_rollback_and_custom_in_store_backup_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tur.migrations.runner import _atomic_swap_store

    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    custom_backups = store_dir / 'custom_snaps'

    reg = MigrationRegistry()
    reg.register(_BumpOkfSchemaMigration(1, 2))
    runner = MigrationRunner(store_dir, registry=reg, backup_dir=custom_backups)
    res = runner.migrate(target_version=2)
    assert res.snapshot_path is not None
    assert res.snapshot_path.parent == custom_backups.resolve()
    assert detect_storage_schema_version(store_dir) == 2

    # Simulate mid-swap failure during _atomic_swap_store and verify active files are restored intact
    staging = store_dir / '.staging-failtest'
    staging.mkdir()
    (staging / 'state.yaml').write_text('storage_schema_version: 3\n', encoding='utf-8')

    real_replace = os.replace
    call_count = {'n': 0}

    def _flaky_replace(src, dst):
        call_count['n'] += 1
        # Succeed moving active entries into .swap-prev-, fail when moving staged state.yaml into store_dir
        if Path(src).parent == staging:
            raise OSError('Simulated disk I/O error mid-swap')
        return real_replace(src, dst)

    monkeypatch.setattr('tur.migrations.runner.os.replace', _flaky_replace)
    with pytest.raises(OSError, match='Simulated disk I/O error'):
        _atomic_swap_store(store_dir, staging, 'failtest', extra_excluded=frozenset({'custom_snaps'}))

    # Active store should be fully restored at V2 and custom_snaps untouched
    assert detect_storage_schema_version(store_dir) == 2
    assert custom_backups.exists()


def test_strict_schema_version_validation_and_runtime_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=1, num_concepts=1)
    p_dir = store_dir / 'personas' / pid

    # Boolean schema_version rejected in L1 memory and L2 concept
    mem_file = next((p_dir / 'memories' / 'active').glob('*.md'))
    os.chmod(mem_file, stat.S_IRUSR | stat.S_IWUSR)
    mem_file.write_text(
        mem_file.read_text(encoding='utf-8').replace('schema_version: 1', 'schema_version: true'),
        encoding='utf-8',
    )
    err = MemoryManager._verify_file_integrity(mem_file)
    assert err is not None
    assert 'Invalid schema_version' in err
    assert MemoryManager._load_file(mem_file) is None

    concept_file = p_dir / 'concepts' / 'active' / 'concept-0.md'
    os.chmod(concept_file, stat.S_IRUSR | stat.S_IWUSR)
    concept_file.write_text(
        concept_file.read_text(encoding='utf-8').replace('schema_version: 1', 'schema_version: 0'),
        encoding='utf-8',
    )
    _checked, errors = verify_store_integrity(store_dir)
    assert any('Invalid concept schema_version' in e for e in errors)

    # MigrationRegistry rejects bool versions and blank names
    reg = MigrationRegistry()

    class _BoolMig(Migration):
        source_version = True  # type: ignore[assignment]
        target_version = 2
        name = 'bad_bool'

        def upgrade(self, staging_dir: Path) -> MigrationStepResult:
            return MigrationStepResult(source_version=1, target_version=2, name=self.name)

    with pytest.raises(ValueError, match='source_version must be an int'):
        reg.register(_BoolMig())

    # Runtime guard catches incompatible local .tur even when explicit identifier is supplied
    ws = tmp_path / 'ws_guard'
    local_tur = ws / '.tur'
    local_tur.mkdir(parents=True)
    (local_tur / 'state.yaml').write_text('storage_schema_version: 99\n', encoding='utf-8')
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))
    with pytest.raises(StorageMigrationRequired, match='schema version 99'):
        persona.get_active_persona_id(identifier='Synthetic')
    with pytest.raises(StorageMigrationRequired, match='schema version 99'):
        persona.get_persona_path('Synthetic')


def test_admin_cli_rollback_disambiguation_and_headless_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner_cli = CliRunner()
    ws = tmp_path / 'proj'
    local_tur = ws / '.tur'
    global_tur = tmp_path / 'global_tur'
    local_tur.mkdir(parents=True)
    global_tur.mkdir(parents=True)

    (local_tur / 'state.yaml').write_text('storage_schema_version: 1\n', encoding='utf-8')
    (global_tur / 'state.yaml').write_text('storage_schema_version: 1\n', encoding='utf-8')

    monkeypatch.setenv('TUR_HOME', str(global_tur))
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))
    monkeypatch.chdir(ws)

    # Headless shell blocks backups list and migrate via @require_human
    _mock_tty(monkeypatch, is_tty=False)
    res_headless_list = runner_cli.invoke(admin_app, ['backups', 'list'])
    assert res_headless_list.exit_code == 1
    assert 'GOLEM PROTOCOL VIOLATION' in res_headless_list.output

    res_headless_mig = runner_cli.invoke(admin_app, ['migrate', '--dry-run'])
    assert res_headless_mig.exit_code == 1
    assert 'GOLEM PROTOCOL VIOLATION' in res_headless_mig.output

    # Interactive TTY tests
    _mock_tty(monkeypatch, is_tty=True)
    g_snap = create_snapshot(global_tur, schema_version=1)
    create_snapshot(local_tur, schema_version=1)

    # Ambiguous rollback without --global / --local refuses to guess
    res_ambig = runner_cli.invoke(admin_app, ['rollback', '--yes'])
    assert res_ambig.exit_code == 1
    assert 'specify --global or --local' in res_ambig.output

    # Explicit global snapshot ID resolves unambiguously to global store
    g_snap_id = g_snap.name.removesuffix('.tar.gz').removesuffix('.tar')
    res_specific = runner_cli.invoke(admin_app, ['rollback', '--snapshot', g_snap_id, '--yes'])
    assert res_specific.exit_code == 0, res_specific.output
    assert '[global] Restored storage bank to schema v1' in res_specific.output

    # Conflicting --global and --local fails cleanly on clean
    res_bad_scope = runner_cli.invoke(admin_app, ['clean', '--global', '--local', '--dry-run'])
    assert res_bad_scope.exit_code == 1
    assert 'Cannot specify both --global and --local' in res_bad_scope.output


# -----------------------------------------------------------------------------
# REV-0014 Wave 3 Regression Tests (P0-12, F-17, F-18)
# -----------------------------------------------------------------------------


def test_rollback_rejects_empty_and_non_tur_tarballs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P0-12: rollback() refuses empty or non-Tur tarballs without wiping active storage."""
    store_dir, _pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    runner = MigrationRunner(store_dir)
    backups_dir = store_dir / 'backups'
    backups_dir.mkdir(parents=True, exist_ok=True)

    # 1. Empty tarball
    empty_snap = backups_dir / 'snapshot-v1-20261215_000001_00000001.tar'
    with tarfile.open(empty_snap, mode='w'):
        pass
    with pytest.raises(MigrationValidationError, match='is empty'):
        runner.rollback(snapshot_ref=empty_snap.name)
    assert (store_dir / 'personas.yaml').exists()

    # 2. Non-Tur tarball containing only an unrelated file
    junk_src = tmp_path / 'readme.txt'
    junk_src.write_text('not a tur store', encoding='utf-8')
    junk_snap = backups_dir / 'snapshot-v1-20261215_000002_00000002.tar'
    with tarfile.open(junk_snap, mode='w') as tar:
        tar.add(junk_src, arcname='readme.txt')
    with pytest.raises(MigrationValidationError, match='recognizable Tur storage bank'):
        runner.rollback(snapshot_ref=junk_snap.name)
    assert (store_dir / 'personas.yaml').exists()


def test_clean_protects_swap_prev_recovery_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P0-12: tur-adm clean preserves .swap-prev-* recovery dirs unless --include-swap-recovery is passed."""
    ws = tmp_path / 'ws'
    local_tur = ws / '.tur'
    local_tur.mkdir(parents=True)
    monkeypatch.chdir(ws)
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))
    monkeypatch.setenv('TUR_HOME', str(tmp_path / 'global_tur'))
    _mock_tty(monkeypatch, is_tty=True)

    staging_dir = local_tur / '.staging-leftover1'
    staging_dir.mkdir()
    (staging_dir / 'tmp.txt').write_text('staging', encoding='utf-8')

    swap_prev_dir = local_tur / '.swap-prev-crash99'
    swap_prev_dir.mkdir()
    (swap_prev_dir / 'personas.yaml').write_text('precious recovery data', encoding='utf-8')

    runner_cli = CliRunner()
    res_default = runner_cli.invoke(admin_app, ['clean', '--local', '--yes'])
    assert res_default.exit_code == 0, res_default.output
    assert 'RECOVERY WARNING' in res_default.output
    assert not staging_dir.exists()
    assert swap_prev_dir.exists()

    res_explicit = runner_cli.invoke(admin_app, ['clean', '--local', '--include-swap-recovery', '--yes'])
    assert res_explicit.exit_code == 0, res_explicit.output
    assert not swap_prev_dir.exists()


def test_active_migration_lock_blocks_runtime_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P0-12: Holding migration.lock causes runtime save/session/introspect/clean to fail fast."""
    from filelock import FileLock, Timeout

    from tur import locking
    from tur.locking import LockTimeoutError
    from tur.memory.introspection import run_introspection

    ws = tmp_path / 'ws'
    local_tur = ws / '.tur'
    local_tur.mkdir(parents=True)
    pid = str(uuid4())
    persona_dir = local_tur / 'personas' / pid
    (persona_dir / 'memories').mkdir(parents=True)
    monkeypatch.chdir(ws)
    monkeypatch.setenv('TUR_PROJECT_DIR', str(ws))
    monkeypatch.setenv('TUR_HOME', str(local_tur))

    lock_path = local_tur / '.locks' / 'migration.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text('held', encoding='utf-8')

    orig_acquire = FileLock.acquire

    def always_timeout(self, timeout=-1, **kwargs):
        if Path(self.lock_file).resolve() == lock_path.resolve():
            raise Timeout(self.lock_file)
        return orig_acquire(self, timeout=timeout, **kwargs)

    monkeypatch.setattr(FileLock, 'acquire', always_timeout)

    mm = MemoryManager(base_dir=persona_dir, local_base_dir=persona_dir)
    with pytest.raises(LockTimeoutError):
        mm.save(Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='Blocked during migration'))

    with pytest.raises(LockTimeoutError):
        session.get_db_connection('sess-blocked')

    with pytest.raises(LockTimeoutError):
        run_introspection(persona_dir, test_mode=True)

    with pytest.raises(LockTimeoutError):
        locking.ensure_no_active_migration(local_tur)


def test_corrupt_metadata_yaml_raises_not_silent_v1(tmp_path: Path):
    """F-18: Corrupt personas.yaml/state.yaml raises StorageMigrationRequired instead of returning v1."""
    store_dir = tmp_path / '.tur'
    store_dir.mkdir()
    (store_dir / 'personas.yaml').write_text('personas: [unclosed', encoding='utf-8')

    with pytest.raises(StorageMigrationRequired, match='Corrupt or unreadable metadata'):
        detect_storage_schema_version(store_dir)


def test_strict_int_rejects_bool_schema_version():
    """F-18: StrictInt rejects boolean coercion (True -> 1) on schema_version and storage_schema_version."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Memory(type=MemoryType.FACT, content='bool schema', schema_version=True)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        SystemState(storage_schema_version=True)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        PersonaIndex(storage_schema_version=False)  # type: ignore[arg-type]


def test_stage4_fingerprint_detects_embedding_and_ancillary_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """F-17: Stage 4 semantic fingerprint detects dropped embeddings, EP-0138 fields, user.yaml, or SQLite rows."""
    import sqlite3

    from tur.migrations.runner import _collect_semantic_fingerprint, _compare_semantic_fingerprints

    store_dir, pid = _build_synthetic_v1_store(tmp_path, monkeypatch, num_memories=2, num_concepts=1)
    persona_dir = store_dir / 'personas' / pid
    mm = MemoryManager(base_dir=persona_dir, local_base_dir=persona_dir)
    emb_mem = Memory(
        type=MemoryType.FACT,
        scope=MemoryScope.UNIVERSAL,
        content='Memory with embedding',
        embedding_model='bge-small',
        embedding_vector=[0.1, 0.2, 0.3],
        elevation_level=2,
    )
    mm.save(emb_mem)
    (store_dir / 'user.yaml').write_text('name: Architect\n', encoding='utf-8')
    sess_db = store_dir / 'sessions' / 'sess-fp' / 'session.db'
    sess_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(sess_db)
    conn.execute('CREATE TABLE notes (id TEXT PRIMARY KEY, body TEXT)')
    conn.execute("INSERT INTO notes VALUES ('1', 'important')")
    conn.commit()
    conn.close()

    before = _collect_semantic_fingerprint(store_dir)
    assert _compare_semantic_fingerprints(before, _collect_semantic_fingerprint(store_dir)) == []

    # Mutate SQLite DB -> fingerprint must detect ancillary loss
    conn = sqlite3.connect(sess_db)
    conn.execute('DELETE FROM notes')
    conn.commit()
    conn.close()
    after = _collect_semantic_fingerprint(store_dir)
    diffs = _compare_semantic_fingerprints(before, after)
    assert any('Ancillary state' in d for d in diffs)


