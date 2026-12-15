import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from tur import persona, session
from tur.models import Memory, MemoryScope, MemoryType, Note, SessionEntry, SessionIndex, SessionNotes, SystemState


@pytest.fixture
def mock_session_workspace(tmp_path, monkeypatch):
    dot_tur = tmp_path / '.tur'
    dot_tur.mkdir()
    personas_dir = dot_tur / 'personas'
    personas_dir.mkdir()

    persona_id = '7544202e-92f5-40ce-adfb-e4b0eae6c262'
    p_dir = personas_dir / persona_id
    p_dir.mkdir(parents=True)
    (p_dir / 'memories' / 'archive').mkdir(parents=True)

    persona_yaml = {
        'name': 'Ariel',
        'version': '5.4.0',
        'model': 'gemini-3.1-pro-preview',
        'aleph': 'To safeguard reality.',
        'principles': [],
    }
    with open(p_dir / 'persona.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(persona_yaml, f)

    index_data = {'personas': [{'id': persona_id, 'name': 'Ariel', 'version': '5.4.0'}]}
    with open(dot_tur / 'personas.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(index_data, f)

    state_data = {'active_persona_id': persona_id}
    with open(dot_tur / 'state.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(state_data, f)

    monkeypatch.chdir(tmp_path)
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    return tmp_path, persona_id


def test_get_local_persona_dir_global(mock_session_workspace, monkeypatch):
    _tmp_path, _persona_id = mock_session_workspace
    # Set home so a path inside fake_home/.tur is detected as global
    global_path = Path.home() / '.tur' / 'personas' / 'Ariel'

    local_path = session.get_local_persona_dir(global_path)
    assert local_path == Path.cwd() / '.tur' / 'personas' / 'Ariel'


def test_load_session_index_corrupt(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Write corrupted sessions.yaml
    sessions_yaml = session.get_local_persona_dir(p_dir) / 'sessions.yaml'
    sessions_yaml.parent.mkdir(parents=True, exist_ok=True)
    sessions_yaml.write_text('invalid: yaml: : content', encoding='utf-8')

    idx = session.load_session_index(p_dir)
    assert len(idx.sessions) == 0


def test_get_active_session_id_env(mock_session_workspace, monkeypatch):
    monkeypatch.setenv('TUR_ACTIVE_SESSION_ID', 'env-sess-id')
    assert session.get_active_session_id() == 'env-sess-id'


def test_compile_session_notes_corrupt(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Create corrupted session file
    session_file = session.get_session_file(p_dir, 'sess-corrupt')
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text('invalid: yaml: : content', encoding='utf-8')

    notes = session.compile_session_notes(p_dir, 'sess-corrupt')
    assert notes == 'Status: Conserved. Aleph: Restored. Carry on, Lion.'


def test_compile_session_notes_none(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    notes = session.compile_session_notes(p_dir, None)
    assert notes == 'Status: Conserved. Aleph: Restored. Carry on, Lion.'


def test_hydrate_session_state_fallback(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Setup some ended sessions in the index but no active session in state.yaml
    state_path = Path('.tur/state.yaml')
    with open(state_path, 'w', encoding='utf-8') as f:
        yaml.dump({'active_persona_id': persona_id, 'active_session_id': None}, f)

    index = SessionIndex()
    # Add an old and a newer ended session entry
    now = datetime.now()
    entry1 = SessionEntry(id='old-sess', status='ended', updated_at=now - timedelta(days=1))
    entry2 = SessionEntry(id='new-sess', status='ended', updated_at=now)
    index.sessions = [entry1, entry2]
    session.save_session_index(p_dir, index)

    # Write a note to new-sess so compile_session_notes reads it
    new_sess_file = session.get_session_file(p_dir, 'new-sess')
    new_sess_file.parent.mkdir(parents=True, exist_ok=True)
    notes = SessionNotes(notes=[Note(timestamp=now, content='Latest ended session note content.')])
    with open(new_sess_file, 'w', encoding='utf-8') as f:
        yaml.dump(notes.model_dump(mode='json'), f)

    state = session.hydrate_session_state(persona_id)
    assert state.epilogue == 'Latest ended session note content.'


def test_hydrate_session_state_with_kg(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Add knowledge graph yaml
    kg_path = p_dir / 'knowledge_graph.yaml'
    kg_path.write_text('nodes: [1, 2]\nedges: []\n', encoding='utf-8')

    state = session.hydrate_session_state(persona_id)
    assert state.knowledge_graph == {'nodes': [1, 2], 'edges': []}

    # Test corrupted knowledge graph yaml gracefully ignored
    kg_path.write_text('corrupt: yaml: : : 123', encoding='utf-8')
    state_corrupt = session.hydrate_session_state(persona_id)
    assert state_corrupt.knowledge_graph is None


def test_start_session_logic_previous_seed(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Create previous session with a note
    prev_sess_file = session.get_session_file(p_dir, 'prev-sess')
    prev_sess_file.parent.mkdir(parents=True, exist_ok=True)
    notes = SessionNotes(notes=[Note(timestamp=datetime.now(), content='Inherited note content')])
    with open(prev_sess_file, 'w', encoding='utf-8') as f:
        yaml.dump(notes.model_dump(mode='json'), f)

    session.start_session_logic('new-sess', identifier=persona_id, previous_session_id='prev-sess')

    new_sess_file = session.get_session_file(p_dir, 'new-sess')
    with open(new_sess_file, encoding='utf-8') as f:
        new_notes_data = yaml.safe_load(f)
    new_notes = SessionNotes(**new_notes_data)
    assert len(new_notes.notes) == 1
    assert new_notes.notes[0].content == 'Inherited note content'


def test_start_session_logic_invalid_agent_id(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    with pytest.raises(ValueError, match='Invalid agent_id format'):
        session.start_session_logic('s1', agent_id='bad space id!', identifier=persona_id)


def test_start_session_logic_existing_update(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Start it once
    session.start_session_logic('sess-id', identifier=persona_id)
    # Start it again to test updating the existing entry in the index
    session.start_session_logic('sess-id', identifier=persona_id)

    index = session.load_session_index(p_dir)
    assert len(index.sessions) == 1
    assert index.sessions[0].status == 'active'


def test_start_session_logic_no_state_yaml(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace

    # Delete state.yaml to trigger the create path
    state_path = Path('.tur/state.yaml')
    if state_path.exists():
        state_path.unlink()

    session.start_session_logic('sess-id', identifier=persona_id)
    assert state_path.exists()


def test_end_session_logic_not_found(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    with pytest.raises(FileNotFoundError):
        session.end_session_logic('non-existent', identifier=persona_id)


def test_end_session_logic_success(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    session.start_session_logic('sess-id', identifier=persona_id)
    res = session.end_session_logic('sess-id', identifier=persona_id)
    assert 'ended successfully' in res

    index = session.load_session_index(p_dir)
    assert index.sessions[0].status == 'ended'


def test_note_logic_corrupt(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    session.start_session_logic('sess-id', identifier=persona_id)

    # Corrupt the session file
    session_file = session.get_session_file(p_dir, 'sess-id')
    session_file.write_text('invalid: yaml: : content', encoding='utf-8')

    # note_logic should handle the parsing exception and still write the new note
    res = session.note_logic('New note after corrupt', session_id='sess-id', identifier=persona_id)
    assert 'saved' in res


def test_note_logic_fallback_and_error(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # No active session, no past sessions: should raise ValueError
    state_path = Path('.tur/state.yaml')
    with open(state_path, 'w', encoding='utf-8') as f:
        yaml.dump({'active_persona_id': persona_id, 'active_session_id': None}, f)

    with pytest.raises(ValueError) as exc:
        session.note_logic('Tether note', identifier=persona_id)
    assert 'No active session' in str(exc.value)

    # Now create a past ended session in index
    now = datetime.now()
    index = SessionIndex(sessions=[SessionEntry(id='ended-sess', status='ended', updated_at=now)])
    session.save_session_index(p_dir, index)

    # Also create the session file for ended-sess so note_logic can append to it
    sess_file = session.get_session_file(p_dir, 'ended-sess')
    sess_file.parent.mkdir(parents=True, exist_ok=True)
    with open(sess_file, 'w', encoding='utf-8') as f:
        yaml.dump(SessionNotes(notes=[]).model_dump(mode='json'), f)

    # Calling note_logic with no active session should fall back to ended-sess
    res = session.note_logic('Fallback Tether note', identifier=persona_id)
    assert 'ended-sess' in res


def test_hydrate_session_state_with_cores(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)
    from tur.memory import MemoryManager

    manager = MemoryManager(base_dir=p_dir)

    # 1. Create a regular memory and a core memory
    mem_reg = Memory(
        timestamp=datetime(2026, 7, 12, 10, 0, 0),
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        content='Regular project memory.',
    )
    mem_core = Memory(
        timestamp=datetime(2026, 7, 12, 11, 0, 0),
        type=MemoryType.CORE,
        scope=MemoryScope.UNIVERSAL,
        content='ADHD cognitive scaffolding.',
        core_type='existential_alignment',
        derived_principle='Keep tasks highly visual and immediate.',
        ethical_covenant='Always present a structured visual plan.',
        status='active',
    )
    manager.save(mem_reg)
    manager.save(mem_core)

    # 2. Hydrate session state
    state = session.hydrate_session_state(persona_id)
    assert len(state.cores) == 1
    assert state.cores[0].derived_principle == 'Keep tasks highly visual and immediate.'
    assert len(state.memories) == 1
    assert state.memories[0].content == 'Regular project memory.'

    # 3. Compile prompt and check rendering
    from tur.compiler import compile_persona

    prompt = compile_persona(state)
    assert '## CORE AXIOMS & COVENANTS' in prompt
    assert 'Keep tasks highly visual and immediate.' in prompt
    assert 'Always present a structured visual plan.' in prompt


def test_db_retry_locked_and_timeout():
    attempts = 0

    @session.db_retry(max_retries=3, initial_delay=0.01, backoff_factor=1.5)
    def flaky_func():
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise sqlite3.OperationalError('database is locked')
        return 'success'

    assert flaky_func() == 'success'
    assert attempts == 2

    # Timeout failure
    @session.db_retry(max_retries=2, initial_delay=0.01, backoff_factor=1.0)
    def always_locked():
        raise sqlite3.OperationalError('database is locked')

    with pytest.raises(sqlite3.OperationalError):
        always_locked()


def test_signal_logic_invalid_ids_and_ratelimit(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    session.start_session_logic('sess-sig', identifier=persona_id)

    # Invalid sender
    with pytest.raises(ValueError, match='Invalid sender ID'):
        session.signal_logic('sess-sig', sender='invalid space sender', recipient='agent_1', content='test')

    # Invalid recipient
    with pytest.raises(ValueError, match='Invalid recipient ID'):
        session.signal_logic('sess-sig', sender='agent_1', recipient='invalid space recip', content='test')

    # Ratelimit: send 10 messages, 11th should raise
    for i in range(10):
        session.signal_logic('sess-sig', sender='agent_1', recipient='agent_2', content=f'msg {i}')

    with pytest.raises(ValueError, match='RateLimitError'):
        session.signal_logic('sess-sig', sender='agent_1', recipient='agent_2', content='msg 11')


def test_tired_logic_staged_dreaming_consensus(mock_session_workspace, monkeypatch):
    _tmp_path, persona_id = mock_session_workspace
    session.start_session_logic('sess-tired', agent_id='agent_1', identifier=persona_id)
    session.start_session_logic('sess-tired', agent_id='agent_2', identifier=persona_id)

    # Agent 1 calls tired with staged memories -> should be in standby since agent_2 is active
    staged_payload = json.dumps(
        [{'type': 'fact', 'scope': 'incarnation', 'tags': ['test'], 'content': 'Staged fact 1'}]
    )
    monkeypatch.setattr('tur.memory.dreaming.stage_sleep_dreaming', lambda *args, **kwargs: staged_payload)

    res1 = session.tired_logic('sess-tired', agent_id='agent_1', transcript='agent 1 log')
    assert 'Standby mode active' in res1

    # Agent 2 calls tired with dream error simulation
    def raise_dream_error(*args, **kwargs):
        raise RuntimeError('Dream stage error')

    monkeypatch.setattr('tur.memory.dreaming.stage_sleep_dreaming', raise_dream_error)

    # Agent 2 calls tired -> now consensus reached and session ends
    res2 = session.tired_logic('sess-tired', agent_id='agent_2', transcript='agent 2 log')
    assert 'Consensus sleep reached' in res2
    assert 'Consolidated 1 memories' in res2


def test_session_lineage_dag_and_auto_parent(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # 1. Start initial root session
    session.start_session_logic('sess-root', identifier=persona_id)
    session.note_logic('Root milestone completed.', session_id='sess-root', identifier=persona_id)

    # 2. Start child session without passing previous_session_id (should auto-resolve sess-root)
    session.start_session_logic('sess-child', identifier=persona_id)
    parent_id = session.get_parent_session_id('sess-child', p_dir)
    assert parent_id == 'sess-root'

    # Check that seed note contains predecessor spark
    child_notes = session.read_notes_logic('sess-child', persona_dir=p_dir)
    assert len(child_notes) >= 1
    assert 'Root milestone completed.' in child_notes[0]['content']

    # 3. Start grandchild session
    session.note_logic('Child progress snapshot.', session_id='sess-child', identifier=persona_id)
    session.start_session_logic('sess-grandchild', identifier=persona_id)
    assert session.get_parent_session_id('sess-grandchild', p_dir) == 'sess-child'

    # 4. Check DAG lineage traversal
    lineage = session.get_session_lineage('sess-grandchild', p_dir)
    assert lineage == ['sess-grandchild', 'sess-child', 'sess-root']


def test_session_lineage_spark_clamping_and_staleness(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Long note > 256 chars
    long_content = 'A' * 300
    session.start_session_logic('sess-long', identifier=persona_id)
    session.note_logic(long_content, session_id='sess-long', identifier=persona_id)

    session.start_session_logic('sess-next', identifier=persona_id)
    notes = session.read_notes_logic('sess-next', persona_dir=p_dir)
    # Check clamping to 256 characters
    assert len(notes[0]['content']) <= 256

    # Test staleness TTL: simulate prior sessions updated 50 hours ago
    index = session.load_session_index(p_dir)
    for s in index.sessions:
        s.updated_at = datetime.now() - timedelta(hours=50)
    session.save_session_index(p_dir, index)

    # Start new session after stale parent
    session.start_session_logic('sess-after-stale', identifier=persona_id)
    stale_seeded_notes = session.read_notes_logic('sess-after-stale', persona_dir=p_dir)
    # Stale parent should not auto-seed prompt spark, falls back to "Session started."
    assert stale_seeded_notes[0]['content'] == 'Session started.'


def test_read_notes_dual_backend_fallback(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Create a session YAML directly (predates SQLite or DB table missing)
    session_file = session.get_session_file(p_dir, 'sess-yaml-only')
    session_file.parent.mkdir(parents=True, exist_ok=True)
    notes_obj = SessionNotes(
        session_id='sess-yaml-only',
        notes=[
            Note(timestamp=datetime.now(), content='Note 1 from flat YAML'),
            Note(timestamp=datetime.now(), content='Note 2 from flat YAML'),
        ],
    )
    session.atomic_yaml_write(session_file, notes_obj.model_dump(mode='json'))

    # read_notes_logic should fall back to YAML without throwing SQLite exceptions
    notes = session.read_notes_logic('sess-yaml-only', persona_dir=p_dir)
    assert len(notes) == 2
    assert notes[0]['content'] == 'Note 1 from flat YAML'
    assert notes[1]['content'] == 'Note 2 from flat YAML'


def test_read_notes_include_previous_and_previous_keyword(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    session.start_session_logic('sess-p1', identifier=persona_id)
    session.note_logic('P1 Note', session_id='sess-p1', identifier=persona_id)

    session.start_session_logic('sess-p2', previous_session_id='sess-p1', identifier=persona_id)
    session.note_logic('P2 Note', session_id='sess-p2', identifier=persona_id)

    # Read previous session using 'previous' keyword
    prev_notes = session.read_notes_logic('previous', persona_dir=p_dir)
    assert len(prev_notes) >= 1
    assert any('P1 Note' in n['content'] for n in prev_notes)

    # Read continuous trail across lineage using include_previous=True
    combined_notes = session.read_notes_logic('sess-p2', include_previous=True, persona_dir=p_dir)
    contents = [n['content'] for n in combined_notes]
    assert any('P1 Note' in c for c in contents)
    assert any('P2 Note' in c for c in contents)


def test_note_logic_preserves_consolidation_metadata(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    session.start_session_logic('sess-preserve-cons', identifier=persona_id)
    session.mark_session_consolidated(
        p_dir,
        'sess-preserve-cons',
        derived_memory_ids=['mem-1'],
        model='gemini-3.1-pro-preview',
        note_count=1,
    )

    session.note_logic('Late trailing note.', session_id='sess-preserve-cons', identifier=persona_id)
    info = session.get_session_consolidation_info(p_dir, 'sess-preserve-cons')
    assert info.consolidated is True
    assert info.derived_memory_ids == ['mem-1']


def test_rotate_session_archive_bounded_horizon(mock_session_workspace):
    tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Create 22 consolidated, ended sessions with SQLite DBs + 1 unconsolidated + 1 active
    base_ts = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(22):
        sid = f'sess-rot-{i:02d}'
        session.start_session_logic(sid, identifier=persona_id)
        session.note_logic(f'Note {i}', session_id=sid, identifier=persona_id)
        session.end_session_logic(sid, identifier=persona_id)
        session.mark_session_consolidated(p_dir, sid, derived_memory_ids=[f'mem-{i}'])
        # Deterministic ordering via consolidated_at
        notes_file = session.get_session_file(p_dir, sid)
        with open(notes_file, encoding='utf-8') as f:
            raw = yaml.safe_load(f)
        raw['consolidation']['consolidated_at'] = (base_ts + timedelta(minutes=i)).isoformat()
        session.atomic_yaml_write(notes_file, raw)
        assert (tmp_path / '.tur' / 'sessions' / sid / 'session.db').exists()

    session.start_session_logic('sess-uncons', identifier=persona_id)
    session.note_logic('Keep unconsolidated in primary.', session_id='sess-uncons', identifier=persona_id)
    session.end_session_logic('sess-uncons', identifier=persona_id)

    session.start_session_logic('sess-active-keep', identifier=persona_id)

    rotated = session.rotate_session_archive(p_dir, retention_horizon=20, workspace_dir=tmp_path)
    assert set(rotated) == {'sess-rot-00', 'sess-rot-01'}

    for old_sid in rotated:
        assert not session.get_session_file(p_dir, old_sid).exists()
        assert session.get_archived_session_file(p_dir, old_sid).exists()
        assert not (tmp_path / '.tur' / 'sessions' / old_sid / 'session.db').exists()

        # Reading archived notes must succeed AND must NOT recreate session.db
        notes = session.read_notes_logic(old_sid, persona_dir=p_dir)
        assert any('Note' in n['content'] for n in notes)
        assert not (tmp_path / '.tur' / 'sessions' / old_sid / 'session.db').exists()

    index = session.load_session_index(p_dir)
    statuses = {s.id: s.status for s in index.sessions}
    assert statuses['sess-rot-00'] == 'archived'
    assert statuses['sess-rot-01'] == 'archived'
    assert statuses['sess-uncons'] == 'ended'
    assert statuses['sess-active-keep'] == 'active'
    assert session.get_session_file(p_dir, 'sess-uncons').exists()


def test_prune_sessions_logic_keep_age_vacuum_delete(mock_session_workspace):
    tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    for i in range(5):
        sid = f'sess-prune-{i:02d}'
        session.start_session_logic(sid, identifier=persona_id)
        session.note_logic(f'Prune note {i}', session_id=sid, identifier=persona_id)
        session.end_session_logic(sid, identifier=persona_id)
        session.mark_session_consolidated(p_dir, sid, derived_memory_ids=[f'm-{i}'])
        notes_file = session.get_session_file(p_dir, sid)
        with open(notes_file, encoding='utf-8') as f:
            raw = yaml.safe_load(f)
        raw['consolidation']['consolidated_at'] = (datetime.now() - timedelta(days=9 - i)).isoformat()
        session.atomic_yaml_write(notes_file, raw)

    # Dry run keep=3 should report 2 candidates without mutating
    dry_res = session.prune_sessions_logic(identifier=persona_id, keep=3, dry_run=True, workspace_dir=tmp_path)
    assert set(dry_res['archived']) == {'sess-prune-00', 'sess-prune-01'}
    assert session.get_session_file(p_dir, 'sess-prune-00').exists()

    # Actual prune keep=3 -> archives 00 & 01, unlinks their DBs
    res = session.prune_sessions_logic(identifier=persona_id, keep=3, vacuum=True, workspace_dir=tmp_path)
    assert set(res['archived']) == {'sess-prune-00', 'sess-prune-01'}
    assert set(res['dbs_unlinked']) == {'sess-prune-00', 'sess-prune-01'}
    assert len(res['dbs_vacuumed']) >= 3
    assert session.get_archived_session_file(p_dir, 'sess-prune-00').exists()

    # Prune with max_age_days=7 & delete=True permanently removes >=7-day old sessions (00, 01, 02)
    del_res = session.prune_sessions_logic(
        identifier=persona_id,
        max_age_days=7,
        delete=True,
        workspace_dir=tmp_path,
    )
    assert set(del_res['deleted']) == {'sess-prune-00', 'sess-prune-01', 'sess-prune-02'}
    assert not session.get_archived_session_file(p_dir, 'sess-prune-00').exists()
    assert not session.get_session_file(p_dir, 'sess-prune-02').exists()


def test_yaml_sqlite_merge_preserves_yaml_notes_and_filters_iasp(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    # Seed legacy YAML-only session with 2 prior notes
    sess_file = session.get_session_file(p_dir, 'sess-merge-test')
    sess_file.parent.mkdir(parents=True, exist_ok=True)
    legacy = SessionNotes(
        session_id='sess-merge-test',
        notes=[
            Note(timestamp=datetime.now(), content='Legacy YAML note 1'),
            Note(timestamp=datetime.now(), content='Legacy YAML note 2'),
        ],
    )
    session.atomic_yaml_write(sess_file, legacy.model_dump(mode='json'))

    # Initialize SQLite session DB and append 12 new notes (exceeding 10/min rate limit)
    # plus a SQLite-only inform broadcast and a non-inform warn signal
    conn = session.get_db_connection('sess-merge-test')
    try:
        session.init_db(conn)
    finally:
        conn.close()
    for i in range(12):
        session.note_logic(f'New note {i}', session_id='sess-merge-test', identifier=persona_id)
    session.message_logic(
        session_id='sess-merge-test',
        sender='peer_agent',
        recipient='*',
        content='Peer inform broadcast',
        type_='inform',
    )
    session.message_logic(
        session_id='sess-merge-test',
        sender='watchdog',
        recipient='*',
        content='Rate limit warning signal',
        type_='warn',
    )

    notes = session.read_notes_logic('sess-merge-test', limit=50, persona_dir=p_dir)
    contents = [n['content'] for n in notes]
    assert 'Legacy YAML note 1' in contents
    assert 'Legacy YAML note 2' in contents
    assert 'New note 11' in contents
    assert 'Peer inform broadcast' in contents
    assert 'Rate limit warning signal' not in contents


def test_archive_read_write_conservation_across_helpers(mock_session_workspace):
    tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    session.start_session_logic('sess-arch-parent', identifier=persona_id)
    session.note_logic('Parent archived note.', session_id='sess-arch-parent', identifier=persona_id)
    session.end_session_logic('sess-arch-parent', identifier=persona_id)
    session.mark_session_consolidated(p_dir, 'sess-arch-parent', derived_memory_ids=['m-1'])

    session.start_session_logic('sess-arch-child', previous_session_id='sess-arch-parent', identifier=persona_id)
    session.note_logic('Child archived note.', session_id='sess-arch-child', identifier=persona_id)
    session.end_session_logic('sess-arch-child', identifier=persona_id)
    session.mark_session_consolidated(p_dir, 'sess-arch-child', derived_memory_ids=['m-2'])

    session.rotate_session_archive(p_dir, retention_horizon=0, workspace_dir=tmp_path)
    assert session.get_archived_session_file(p_dir, 'sess-arch-child').exists()
    assert not (tmp_path / '.tur' / 'sessions' / 'sess-arch-child' / 'session.db').exists()

    # Read helpers must resolve archived files seamlessly
    assert session.get_parent_session_id('sess-arch-child', p_dir) == 'sess-arch-parent'
    assert 'Child archived note.' in session.compile_session_notes(p_dir, 'sess-arch-child')

    # Appending note to archived session must update archive YAML and NOT resurrect session.db
    session.note_logic('Post-archive addendum.', session_id='sess-arch-child', identifier=persona_id)
    assert not (tmp_path / '.tur' / 'sessions' / 'sess-arch-child' / 'session.db').exists()
    assert not session.get_session_file(p_dir, 'sess-arch-child').exists()

    # Ending an archived session must preserve status='archived'
    session.end_session_logic('sess-arch-child', identifier=persona_id)
    index = session.load_session_index(p_dir)
    entry = next(s for s in index.sessions if s.id == 'sess-arch-child')
    assert entry.status == 'archived'


def test_path_traversal_and_negative_bounds_rejected(mock_session_workspace):
    tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    with pytest.raises(ValueError):
        session.get_session_db('../escape')
    with pytest.raises(ValueError):
        session.ensure_session_not_consolidated(p_dir, '../escape', force=True)
    with pytest.raises(ValueError):
        session.prune_sessions_logic(identifier=persona_id, keep=-1, workspace_dir=tmp_path)
    with pytest.raises(ValueError):
        session.prune_sessions_logic(identifier=persona_id, max_age_days=-5, workspace_dir=tmp_path)


def test_legacy_pre_ep0152_yaml_backwards_compat(mock_session_workspace):
    _tmp_path, persona_id = mock_session_workspace
    p_dir = persona.get_persona_path(persona_id)

    sess_file = session.get_session_file(p_dir, 'sess-pre-ep0152')
    sess_file.parent.mkdir(parents=True, exist_ok=True)
    sess_file.write_text(
        'session_id: sess-pre-ep0152\n'
        'notes:\n'
        '  - timestamp: "2026-01-01T10:00:00"\n'
        '    content: "Legacy note without is_seed or consolidation"\n',
        encoding='utf-8',
    )
    info = session.get_session_consolidation_info(p_dir, 'sess-pre-ep0152')
    assert info.consolidated is False
    notes = session.read_notes_logic('sess-pre-ep0152', persona_dir=p_dir)
    assert len(notes) == 1
    assert notes[0]['is_seed'] is False


def test_tired_logic_preserves_sibling_vector_clocks_and_no_stdout(mock_session_workspace, monkeypatch, capsys):
    """P0-13a: Consensus sleep preserves sibling vector clocks and never prints to stdout."""
    _tmp_path, persona_id = mock_session_workspace
    session.start_session_logic('sess-vc', agent_id='agent_1', identifier=persona_id)
    session.start_session_logic('sess-vc', agent_id='agent_2', identifier=persona_id)

    # Advance agent_1's vector clock via a signal so it diverges from agent_2
    session.signal_logic('sess-vc', sender='agent_1', recipient='agent_2', content='hello')
    conn = session.get_db_connection('sess-vc')
    try:
        clock_before = conn.execute("SELECT vector_clock FROM agents WHERE id = 'agent_1'").fetchone()['vector_clock']
    finally:
        conn.close()

    res1 = session.tired_logic('sess-vc', agent_id='agent_1')
    assert 'Standby mode active' in res1

    def raise_stage_err(*args, **kwargs):
        raise RuntimeError('Simulated dreaming error')

    monkeypatch.setattr('tur.memory.dreaming.stage_sleep_dreaming', raise_stage_err)
    res2 = session.tired_logic('sess-vc', agent_id='agent_2', transcript='agent 2 log')
    assert 'Consensus sleep reached' in res2

    # Must never write to stdout (would corrupt MCP stdio JSON-RPC framing)
    captured = capsys.readouterr()
    assert captured.out == ''

    # agent_1's vector_clock must NOT have been overwritten with agent_2's clock
    conn = session.get_db_connection('sess-vc')
    try:
        row1 = conn.execute("SELECT status, vector_clock FROM agents WHERE id = 'agent_1'").fetchone()
        row2 = conn.execute("SELECT status, vector_clock FROM agents WHERE id = 'agent_2'").fetchone()
    finally:
        conn.close()

    assert row1['status'] == 'sleeping'
    assert row2['status'] == 'sleeping'
    assert row1['vector_clock'] == clock_before
    assert row1['vector_clock'] != row2['vector_clock']


def test_tired_logic_concurrent_consensus_single_consolidation(mock_session_workspace):
    """P0-13a: Concurrent tired_logic calls race safely and only consolidate once."""
    from concurrent.futures import ThreadPoolExecutor

    _tmp_path, persona_id = mock_session_workspace
    session.start_session_logic('sess-race', agent_id='agent_1', identifier=persona_id)
    session.start_session_logic('sess-race', agent_id='agent_2', identifier=persona_id)

    payload_1 = json.dumps([{'type': 'fact', 'scope': 'incarnation', 'content': 'Concurrent fact A'}])
    payload_2 = json.dumps([{'type': 'fact', 'scope': 'incarnation', 'content': 'Concurrent fact B'}])

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(session.tired_logic, 'sess-race', 'agent_1', None, payload_1)
        f2 = pool.submit(session.tired_logic, 'sess-race', 'agent_2', None, payload_2)
        results = [f1.result(), f2.result()]

    consensus_hits = [r for r in results if 'Consensus sleep reached' in r]
    assert len(consensus_hits) == 1


def test_tired_logic_preserves_staged_memories_on_consolidation_failure(mock_session_workspace, monkeypatch):
    """P0-13a: If consolidation fails, staged_memories are preserved and claim is rolled back."""
    _tmp_path, persona_id = mock_session_workspace
    session.start_session_logic('sess-fail', agent_id='agent_1', identifier=persona_id)
    payload = json.dumps([{'type': 'fact', 'scope': 'incarnation', 'content': 'Must survive failure'}])

    def boom(*args, **kwargs):
        raise RuntimeError('Disk failure during meditation sync')

    monkeypatch.setattr('tur.memory.run_meditation_sync', boom)
    with pytest.raises(RuntimeError, match='Disk failure during meditation sync'):
        session.tired_logic('sess-fail', agent_id='agent_1', staged_payload=payload)

    conn = session.get_db_connection('sess-fail')
    try:
        staged_count = conn.execute('SELECT COUNT(*) FROM staged_memories').fetchone()[0]
        sleep_events = conn.execute("SELECT COUNT(*) FROM signals WHERE type = 'sleep_event'").fetchone()[0]
    finally:
        conn.close()

    assert staged_count == 1
    assert sleep_events == 0



