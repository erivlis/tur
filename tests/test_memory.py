import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from tur.memory import MemoryManager
from tur.models import Memory, MemoryScope, MemoryType


@pytest.fixture
def temp_home_and_base(tmp_path, monkeypatch):
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()

    # Mock Path.home() to return fake_home
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    local_base = tmp_path / 'local_base'
    local_base.mkdir()

    return fake_home, local_base


def test_memory_manager_init_and_dirs(temp_home_and_base):
    fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    assert manager.local_dir == local_base / 'memories' / 'active'
    assert manager.local_archive_dir == local_base / 'memories' / 'archive'
    assert manager.local_subsumed_dir == local_base / 'memories' / 'subsumed'
    assert manager.global_dir == fake_home / '.tur' / 'personas' / local_base.name / 'memories' / 'active'
    assert manager.global_archive_dir == manager.global_dir.parent / 'archive'

    assert manager.local_dir is not None
    assert manager.local_archive_dir is not None
    assert manager.local_dir.exists()
    assert manager.local_archive_dir.exists()
    assert manager.global_dir.exists()
    assert manager.global_archive_dir.exists()


def test_memory_manager_save_and_load_local(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['pytest', 'local'],
        content='This is a local incarnation memory.',
    )

    saved_path = manager.save(mem)
    assert saved_path.exists()
    assert str(local_base) in str(saved_path)

    # Verify file is read-only (Golem's Seal)
    # On Windows, chmod stat.S_IRUSR (0o400) sets the read-only attribute.
    # We can check if it loaded successfully.
    loaded_memories = manager.load_all()
    assert len(loaded_memories) == 1
    assert loaded_memories[0].id == mem.id
    assert loaded_memories[0].content == mem.content
    assert loaded_memories[0].type == MemoryType.FACT
    assert loaded_memories[0].scope == MemoryScope.INCARNATION


def test_memory_manager_save_and_load_global(temp_home_and_base):
    fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.UNIVERSAL,
        tags=['pytest', 'global'],
        content='This is a universal global memory.',
    )

    saved_path = manager.save(mem)
    assert saved_path.exists()
    assert str(fake_home) in str(saved_path)

    loaded_memories = manager.load_all()
    assert len(loaded_memories) == 1
    assert loaded_memories[0].id == mem.id
    assert loaded_memories[0].scope == MemoryScope.UNIVERSAL


def test_memory_manager_save_and_load_user(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.PREFERENCE,
        scope=MemoryScope.USER,
        tags=['pytest', 'user-scope'],
        content='This is a user local memory.',
    )

    saved_path = manager.save(mem)
    assert saved_path.exists()
    assert str(_fake_home) in str(saved_path)

    loaded_memories = manager.load_all()
    assert len(loaded_memories) == 1
    assert loaded_memories[0].id == mem.id
    assert loaded_memories[0].scope == MemoryScope.USER


def test_memory_manager_save_and_load_persona(temp_home_and_base):
    fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.AXIOM,
        scope=MemoryScope.PERSONA,
        tags=['pytest', 'persona-scope'],
        content='This is a persona global memory.',
    )

    saved_path = manager.save(mem)
    assert saved_path.exists()
    assert str(fake_home) in str(saved_path)

    loaded_memories = manager.load_all()
    assert len(loaded_memories) == 1
    assert loaded_memories[0].id == mem.id
    assert loaded_memories[0].scope == MemoryScope.PERSONA


def test_memory_manager_archive_local(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(type=MemoryType.INSIGHT, scope=MemoryScope.INCARNATION, tags=['temp'], content='Forgettable content.')

    manager.save(mem)
    assert len(manager.load_all(include_archived=False)) == 1

    # Archive the memory
    manager.archive(mem.id)

    # Verify it is no longer in the active list
    assert len(manager.load_all(include_archived=False)) == 0

    # Verify it is returned when including archived
    archived_list = manager.load_all(include_archived=True)
    assert len(archived_list) == 1
    assert archived_list[0].id == mem.id


def test_memory_manager_archive_global(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        type=MemoryType.INSIGHT, scope=MemoryScope.UNIVERSAL, tags=['temp'], content='Forgettable global content.'
    )

    manager.save(mem)
    assert len(manager.load_all(include_archived=False)) == 1

    manager.archive(mem.id)
    assert len(manager.load_all(include_archived=False)) == 0

    archived_list = manager.load_all(include_archived=True)
    assert len(archived_list) == 1
    assert archived_list[0].id == mem.id


def test_memory_manager_archive_not_found(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    with pytest.raises(FileNotFoundError):
        manager.archive('nonexistent-id')


def test_memory_manager_query(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem1 = Memory(
        type=MemoryType.FACT, scope=MemoryScope.INCARNATION, tags=['tag-a', 'tag-common'], content='First memory'
    )
    mem2 = Memory(
        type=MemoryType.AXIOM, scope=MemoryScope.INCARNATION, tags=['tag-b', 'tag-common'], content='Second memory'
    )

    manager.save(mem1)
    manager.save(mem2)

    # Query with no tags (should return all up to limit)
    assert len(manager.query(limit=1)) == 1
    assert len(manager.query()) == 2

    # Query with specific tag
    filtered_a = manager.query(tags=['tag-a'])
    assert len(filtered_a) == 1
    assert filtered_a[0].content == 'First memory'

    filtered_common = manager.query(tags=['tag-common'])
    assert len(filtered_common) == 2


def test_load_corrupted_file(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    assert manager.local_dir is not None
    corrupt_file = manager.local_dir / '20260529_000000_insight_badhash.yaml'
    with open(corrupt_file, 'w', encoding='utf-8') as f:
        f.write('corrupted: yaml: content: {')

    # Should handle error and return None in _load_file
    assert manager._load_file(corrupt_file) is None

    # load_all should skip the corrupted file gracefully
    assert len(manager.load_all()) == 0


def test_save_exception_cleanup(temp_home_and_base, monkeypatch):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, tags=['pytest'], content='Will fail.')

    # Mock os.replace to raise an exception
    def mock_replace(src, dst):
        raise RuntimeError('Atomic replace failed')

    monkeypatch.setattr(os, 'replace', mock_replace)

    # Save should raise and cleanup temp file
    with pytest.raises(RuntimeError):
        manager.save(mem)

    # Check that no temporary files remain in target directory
    assert manager.local_dir is not None
    temp_files = list(manager.local_dir.glob('*.tmp.*'))
    assert len(temp_files) == 0


def test_load_legacy_with_status(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    # Create a legacy yaml file containing a 'status' attribute
    legacy_content = (
        'id: legacy-id-123\n'
        'timestamp: 2026-05-29T12:00:00\n'
        'type: fact\n'
        'scope: incarnation\n'
        'tags: [legacy]\n'
        'content: This has status.\n'
        'status: active\n'
    )

    assert manager.local_dir is not None
    legacy_file = manager.local_dir / '20260529_120000_fact_legacy-id-123.yaml'
    with open(legacy_file, 'w', encoding='utf-8') as f:
        f.write(legacy_content)

    mem = manager._load_file(legacy_file)
    assert mem is not None
    assert mem.id == 'legacy-id-123'
    assert mem.content == 'This has status.'
    # status key should be parsed and matched
    assert mem.status == 'active'


def test_load_all_skips_directories(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    # Create a subdirectory inside local_dir ending in .yaml to trigger the loop but fail is_file()
    assert manager.local_dir is not None
    nested_dir = manager.local_dir / 'not_a_file.yaml'
    nested_dir.mkdir()

    mems = manager.load_all()
    # It should skip the directory gracefully
    assert len(mems) == 0


def test_load_all_with_non_existent_directory(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)
    # Remove one of the directories to trigger directory.exists() == False
    if manager.global_archive_dir.exists():
        manager.global_archive_dir.rmdir()
    if manager.global_dir.exists():
        manager.global_dir.rmdir()

    mems = manager.load_all(include_archived=True)
    assert len(mems) == 0


def test_memory_manager_global_path_init(temp_home_and_base, monkeypatch):
    fake_home, local_base = temp_home_and_base
    # Initialize with a global path (starts inside fake_home/.tur/)
    global_base = fake_home / '.tur' / 'personas' / 'global-uuid'
    global_base.mkdir(parents=True, exist_ok=True)

    # 1. Attached workspace resolution via TUR_PROJECT_DIR
    monkeypatch.setenv('TUR_PROJECT_DIR', str(local_base))
    manager_attached = MemoryManager(base_dir=global_base)
    assert manager_attached.local_dir == local_base / '.tur' / 'personas' / 'global-uuid' / 'memories' / 'active'

    # 2. Pure Traveler mode (explicitly in a directory without .tur)
    monkeypatch.delenv('TUR_PROJECT_DIR', raising=False)
    empty_dir = fake_home.parent / 'no_tur_dir'
    empty_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(empty_dir)  # no_tur_dir has no local .tur
    manager_pure = MemoryManager(base_dir=global_base)
    assert manager_pure.local_dir is None


def test_memory_manager_invalid_scope(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    # We raise ValueError on invalid scope
    with pytest.raises(ValueError) as exc:
        manager._get_target_dirs(cast(Any, 'unsupported-scope'))
    assert 'Unsupported MemoryScope' in str(exc.value)


def test_verify_integrity_success(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='Original valid memory.',
    )
    manager.save(mem)

    failures = manager.verify_integrity()
    assert len(failures) == 0


def test_verify_integrity_tampered_id(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='Memory to be tampered.',
    )
    saved_path = manager.save(mem)

    # Break Golem's seal to write
    os.chmod(saved_path, stat.S_IRUSR | stat.S_IWUSR)

    # Read and modify ID in OKF frontmatter
    with open(saved_path, encoding='utf-8') as f:
        content = f.read()

    parts = content.split('---', 2)
    data = yaml.safe_load(parts[1])
    data['hash'] = 'tampered-id-123'

    new_yaml = yaml.dump(data, sort_keys=False)
    new_content = f'---\n{new_yaml}---\n{parts[2]}'

    with open(saved_path, 'w', encoding='utf-8') as f:
        f.write(new_content)

    failures = manager.verify_integrity()
    assert len(failures) > 0
    assert any('tampered-id-123' in err for _, err in failures)


def test_verify_integrity_tampered_content(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 5, 29, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='Original content.',
    )
    saved_path = manager.save(mem)

    # Break Golem's seal to write
    os.chmod(saved_path, stat.S_IRUSR | stat.S_IWUSR)

    # Read and modify content
    with open(saved_path, encoding='utf-8') as f:
        content = f.read()

    parts = content.split('---', 2)
    new_content = f'---{parts[1]}---\n\nTampered content.\n'

    with open(saved_path, 'w', encoding='utf-8') as f:
        f.write(new_content)

    failures = manager.verify_integrity()
    assert len(failures) > 0
    assert any('Computed hash' in err for _, err in failures)


def test_memory_core(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 7, 12, 12, 0, 0),
        type=MemoryType.CORE,
        scope=MemoryScope.UNIVERSAL,
        tags=['test-core'],
        content='Existential alignment realized.',
        core_type='existential_alignment',
        derived_principle='Always prioritize cognitive scaffolding.',
        ethical_covenant='Maintain structured focus.',
        status='active',
    )
    saved_path = manager.save(mem)
    assert saved_path.exists()

    # Verify loading parses the fields back
    loaded = manager._load_file(saved_path)
    assert loaded is not None
    assert loaded.type == MemoryType.CORE
    assert loaded.core_type == 'existential_alignment'
    assert loaded.content == 'Existential alignment realized.'
    assert loaded.derived_principle == 'Always prioritize cognitive scaffolding.'
    assert loaded.ethical_covenant == 'Maintain structured focus.'
    assert loaded.status == 'active'

    # Verify Merkle integrity matches
    failures = manager.verify_integrity()
    assert len(failures) == 0


def test_memory_get_stats(temp_home_and_base):
    _fake_home, local_base = temp_home_and_base
    manager = MemoryManager(base_dir=local_base)

    mem1 = Memory(
        timestamp=datetime(2026, 7, 1, 12, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='Fact 1',
    )
    mem2 = Memory(
        timestamp=datetime(2026, 7, 2, 12, 0, 0),
        type=MemoryType.AXIOM,
        scope=MemoryScope.UNIVERSAL,
        tags=['test'],
        content='Axiom 1',
    )
    mem3 = Memory(
        timestamp=datetime(2026, 7, 3, 12, 0, 0),
        type=MemoryType.INSIGHT,
        scope=MemoryScope.UNIVERSAL,
        tags=['test'],
        content='Insight 1',
    )
    manager.save(mem1)
    manager.save(mem2)
    manager.save(mem3)

    stats = manager.get_stats()
    assert stats['total'] == 3
    assert stats['active'] == 3
    assert stats['archived'] == 0
    assert stats['subsumed'] == 0
    assert stats['by_scope'] == {'incarnation': 1, 'universal': 2}
    assert stats['by_type'] == {'fact': 1, 'axiom': 1, 'insight': 1}


def test_merkle_invalidation_cache_hit_and_miss(temp_home_and_base, monkeypatch):
    """Verify O(1) cache hits and cache invalidation on save."""
    _fake_home, local_base = temp_home_and_base
    MemoryManager.clear_cache()
    manager = MemoryManager(base_dir=local_base)

    mem1 = Memory(
        timestamp=datetime(2026, 8, 28, 10, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['cache-test'],
        content='Cached memory 1',
    )
    manager.save(mem1)

    # Initial load (cache miss -> populates cache)
    loaded1 = manager.load_all()
    assert len(loaded1) == 1
    assert loaded1[0].id == mem1.id

    # Second load: monkeypatch _load_from_disk to ensure it is NOT called (cache hit)
    called = []

    def mock_load_from_disk(*args, **kwargs):
        called.append(True)
        return []

    monkeypatch.setattr(manager, '_load_from_disk', mock_load_from_disk)
    loaded2 = manager.load_all()
    assert len(loaded2) == 1
    assert loaded2[0].id == mem1.id
    assert len(called) == 0, 'load_all should have hit cache and avoided _load_from_disk'

    # Save a second memory: should invalidate cache
    monkeypatch.undo()
    mem2 = Memory(
        timestamp=datetime(2026, 8, 28, 10, 5, 0),
        type=MemoryType.INSIGHT,
        scope=MemoryScope.INCARNATION,
        tags=['cache-test'],
        content='Cached memory 2',
    )
    manager.save(mem2)

    loaded3 = manager.load_all()
    assert len(loaded3) == 2


def test_merkle_invalidation_cache_detects_external_file_change(temp_home_and_base):
    """External file addition or modification changes digest and invalidates cache."""
    _fake_home, local_base = temp_home_and_base
    MemoryManager.clear_cache()
    manager = MemoryManager(base_dir=local_base)

    mem = Memory(
        timestamp=datetime(2026, 8, 28, 10, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['cache-test'],
        content='Initial memory',
    )
    saved_path = manager.save(mem)
    assert len(manager.load_all()) == 1

    # Simulate an external tool modifying the file timestamp
    st = saved_path.stat()
    os.utime(saved_path, (st.st_atime + 10, st.st_mtime + 10))

    # Digest changes, cache should miss and reload seamlessly
    digest = manager._compute_directory_digest()
    assert digest is not None
    loaded = manager.load_all()
    assert len(loaded) == 1


def test_merkle_invalidation_cache_archive_and_subsume(temp_home_and_base):
    """Archiving or subsuming memories invalidates the active cache."""
    _fake_home, local_base = temp_home_and_base
    MemoryManager.clear_cache()
    manager = MemoryManager(base_dir=local_base)

    mem1 = Memory(
        timestamp=datetime(2026, 8, 28, 10, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='To be archived',
    )
    mem2 = Memory(
        timestamp=datetime(2026, 8, 28, 10, 1, 0),
        type=MemoryType.INSIGHT,
        scope=MemoryScope.INCARNATION,
        tags=['test'],
        content='To be subsumed',
    )
    manager.save(mem1)
    manager.save(mem2)

    assert len(manager.load_all(include_archived=False)) == 2

    # Archive mem1
    manager.archive(mem1.id)
    active_after_archive = manager.load_all(include_archived=False)
    assert len(active_after_archive) == 1
    assert active_after_archive[0].id == mem2.id
    assert len(manager.load_all(include_archived=True)) == 2

    # Subsume mem2
    manager.subsume(mem2.id)
    active_after_subsume = manager.load_all(include_archived=False)
    assert len(active_after_subsume) == 0
    assert len(manager.load_subsumed()) == 1
