from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from tur import persona, session
from tur.memory import dreaming


@pytest.fixture
def mock_workspace(tmp_path, monkeypatch):
    # Setup directories
    dot_tur = tmp_path / '.tur'
    dot_tur.mkdir()
    personas_dir = dot_tur / 'personas'
    personas_dir.mkdir()

    # Fake persona index
    persona_id_1 = '7544202e-92f5-40ce-adfb-e4b0eae6c262'
    index_data = {'personas': [{'id': persona_id_1, 'name': 'Ariel', 'version': '5.4.0'}]}
    with open(dot_tur / 'personas.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(index_data, f)

    (personas_dir / persona_id_1 / 'memories' / 'archive').mkdir(parents=True)

    persona_1_yaml = {
        'name': 'Ariel',
        'version': '5.4.0',
        'model': 'gemini-3.1-pro-preview',
        'aleph': 'To safeguard reality.',
        'principles': [],
    }
    with open(personas_dir / persona_id_1 / 'persona.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(persona_1_yaml, f)

    monkeypatch.chdir(tmp_path)
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    return tmp_path, persona_id_1


def test_perform_sleep_dreaming(mock_workspace, monkeypatch):
    # Set fake Gemini API Key
    monkeypatch.setenv('GEMINI_API_KEY', 'fake-key')

    # Mock google-genai Client
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = (
        '{"memories": [{"type": "fact", "content": "Pytest is fast", "scope": "incarnation", "tags": ["test"]}]}'
    )
    mock_client.models.generate_content.return_value = mock_response

    # Monkeypatch the Client to return our mocked client
    from google import genai

    monkeypatch.setattr(genai, 'Client', lambda api_key: mock_client)

    count = dreaming.perform_sleep_dreaming(log_content='User: hello', active_id='7544202e-92f5-40ce-adfb-e4b0eae6c262')
    assert count == 1

    # Verify the memory was saved in the state
    state = session.hydrate_session_state('7544202e-92f5-40ce-adfb-e4b0eae6c262')
    assert len(state.memories) == 1
    assert state.memories[0].content == 'Pytest is fast'


def test_perform_sleep_dreaming_missing_api_key(mock_workspace, monkeypatch):
    from tur.models import HarnessDelegationError

    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.delenv('TUR_LLM_API_KEY', raising=False)
    with pytest.raises(HarnessDelegationError) as exc:
        dreaming.perform_sleep_dreaming(log_content='User: hello', active_id='7544202e-92f5-40ce-adfb-e4b0eae6c262')
    assert '# TUR DELEGATION: Session Epilogue & Memory Extraction Request' in exc.value.prompt
    assert 'Boundary Invariant' in exc.value.prompt
    assert 'tur sleep --commit' in exc.value.prompt
    assert 'Memory Extraction Principles & Scoping Rules' in exc.value.prompt
    assert 'Subagent Execution (Recommended)' in exc.value.prompt


def test_build_note_dreaming_prompt():
    notes = [
        {'timestamp': '2026-05-01T10:00:00', 'sender': 'system', 'content': 'Session started.'},
        {'timestamp': '2026-05-01T10:05:00', 'sender': 'agent-alpha', 'content': 'Verified atomic index lock.'},
    ]
    prompt = dreaming.build_note_dreaming_prompt('sess-prompt-1', notes)
    assert "session 'sess-prompt-1'" in prompt
    assert 'Session Notes Timeline:' in prompt
    assert '- [2026-05-01 10:05:00] (agent-alpha): Verified atomic index lock.' in prompt
    assert 'Atemporal Concept Crystallization' in prompt
    assert 'Salient Temporal Events' in prompt
    assert 'Causal Chain Synthesis' in prompt


def test_perform_sleep_dreaming_from_notes_default(mock_workspace, monkeypatch):
    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-notes-default', identifier=persona_id)
    session.note_logic(
        'Switched default sleep dreaming to sovereign notes timeline.',
        session_id='sess-notes-default',
        identifier=persona_id,
    )

    monkeypatch.setenv('GEMINI_API_KEY', 'fake-key')
    captured_prompts: list[str] = []
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = (
        '{"memories": [{"type": "axiom", "content": "Note timelines drive dreaming.", '
        '"scope": "persona", "tags": ["dreaming"]}]}'
    )

    def fake_generate_content(**kwargs):
        captured_prompts.append(kwargs.get('contents', ''))
        return mock_response

    mock_client.models.generate_content.side_effect = fake_generate_content
    from google import genai

    monkeypatch.setattr(genai, 'Client', lambda api_key: mock_client)

    count = dreaming.perform_sleep_dreaming(
        log_content=None,
        active_id=persona_id,
        session_id='sess-notes-default',
    )
    assert count == 1
    assert captured_prompts
    assert 'Switched default sleep dreaming' in captured_prompts[0]

    state = session.hydrate_session_state(persona_id)
    assert len(state.memories) == 1
    mem = state.memories[0]
    assert mem.source_session == 'sess-notes-default'
    assert any(
        link.uri == 'tur://session/sess-notes-default' and link.relation == 'consolidated_from' for link in mem.links
    )

    persona_dir = persona.get_persona_path(persona_id)
    cons_info = session.get_session_consolidation_info(persona_dir, 'sess-notes-default')
    assert cons_info.consolidated is True
    assert mem.id in cons_info.derived_memory_ids
    assert cons_info.note_count_at_consolidation >= 1


def test_perform_sleep_dreaming_double_dream_rejected_and_force(mock_workspace, monkeypatch):
    from tur.models import SessionAlreadyConsolidatedError

    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-idempotent', identifier=persona_id)
    session.note_logic('Recorded durable architecture note.', session_id='sess-idempotent', identifier=persona_id)

    monkeypatch.setenv('GEMINI_API_KEY', 'fake-key')
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = (
        '{"memories": [{"type": "fact", "content": "Idempotent guard active.", "scope": "incarnation", "tags": []}]}'
    )
    mock_client.models.generate_content.return_value = mock_response
    from google import genai

    monkeypatch.setattr(genai, 'Client', lambda api_key: mock_client)

    assert dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-idempotent') == 1

    with pytest.raises(SessionAlreadyConsolidatedError, match='already consolidated'):
        dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-idempotent')

    # With force=True it succeeds again
    assert dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-idempotent', force=True) == 1


def test_perform_sleep_dreaming_zero_meaningful_notes_raises(mock_workspace, monkeypatch):
    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-empty-notes', identifier=persona_id)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.delenv('TUR_LLM_API_KEY', raising=False)

    with pytest.raises(ValueError, match='zero meaningful notes'):
        dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-empty-notes')


def test_perform_sleep_dreaming_from_notes_delegation_prompt(mock_workspace, monkeypatch):
    from tur.models import HarnessDelegationError

    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-delegated-notes', identifier=persona_id)
    session.note_logic(
        'Important empirical insight discovered.',
        session_id='sess-delegated-notes',
        identifier=persona_id,
    )
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.delenv('TUR_LLM_API_KEY', raising=False)

    with pytest.raises(HarnessDelegationError) as exc:
        dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-delegated-notes')

    assert 'Session Notes Timeline' in exc.value.prompt
    assert 'Important empirical insight discovered.' in exc.value.prompt
    assert '--session-id sess-delegated-notes --commit' in exc.value.prompt


def test_perform_sleep_dreaming_commit_marks_consolidated_and_provenance(mock_workspace):
    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-commit-prov', identifier=persona_id)
    session.note_logic('Verified commit provenance.', session_id='sess-commit-prov', identifier=persona_id)

    payload = (
        '{"epilogue": "Done", "added_memories": [{"type": "fact", "scope": "incarnation", '
        '"content": "Committed memory with provenance."}]}'
    )
    count = dreaming.perform_sleep_dreaming(
        active_id=persona_id,
        session_id='sess-commit-prov',
        commit_payload=payload,
    )
    assert count == 1

    state = session.hydrate_session_state(persona_id)
    assert len(state.memories) == 1
    mem = state.memories[0]
    assert any(
        link.uri == 'tur://session/sess-commit-prov' and link.relation == 'consolidated_from' for link in mem.links
    )

    persona_dir = persona.get_persona_path(persona_id)
    info = session.get_session_consolidation_info(persona_dir, 'sess-commit-prov')
    assert info.consolidated is True
    assert mem.id in info.derived_memory_ids
    assert info.consolidation_model == 'commit'


def test_seed_spark_excluded_from_child_session_dreaming(mock_workspace, monkeypatch):
    _tmp_path, persona_id = mock_workspace
    session.start_session_logic('sess-parent-spark', identifier=persona_id)
    session.note_logic(
        'Parent milestone should not be re-dreamed.',
        session_id='sess-parent-spark',
        identifier=persona_id,
    )

    # Child session auto-seeds parent's last note with is_seed=True
    session.start_session_logic('sess-child-spark', identifier=persona_id)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.delenv('TUR_LLM_API_KEY', raising=False)

    with pytest.raises(ValueError, match='zero meaningful notes'):
        dreaming.perform_sleep_dreaming(active_id=persona_id, session_id='sess-child-spark')


def test_force_redream_preserves_prior_derived_memory_ids(mock_workspace):
    _tmp_path, persona_id = mock_workspace
    persona_dir = persona.get_persona_path(persona_id)
    session.start_session_logic('sess-force-union', identifier=persona_id)
    session.note_logic('First milestone.', session_id='sess-force-union', identifier=persona_id)

    payload1 = '{"added_memories": [{"type": "fact", "scope": "incarnation", "content": "Memory one."}]}'
    payload2 = '{"added_memories": [{"type": "fact", "scope": "incarnation", "content": "Memory two."}]}'

    first_count = dreaming.perform_sleep_dreaming(
        active_id=persona_id,
        session_id='sess-force-union',
        commit_payload=payload1,
    )
    assert first_count == 1
    info1 = session.get_session_consolidation_info(persona_dir, 'sess-force-union')
    assert len(info1.derived_memory_ids) == 1

    assert (
        dreaming.perform_sleep_dreaming(
            active_id=persona_id,
            session_id='sess-force-union',
            commit_payload=payload2,
            force=True,
        )
        == 1
    )
    info2 = session.get_session_consolidation_info(persona_dir, 'sess-force-union')
    assert len(info2.derived_memory_ids) == 2
    assert info1.derived_memory_ids[0] in info2.derived_memory_ids


def test_commit_unrecognized_payload_rejected_and_staged_core_pending_approval(mock_workspace):
    from tur.memory import MemoryManager

    _tmp_path, persona_id = mock_workspace
    persona_dir = persona.get_persona_path(persona_id)
    session.start_session_logic('sess-staged-core', identifier=persona_id)
    session.note_logic('Core boundary insight.', session_id='sess-staged-core', identifier=persona_id)

    # Unrecognized payload must fail and MUST NOT mark session consolidated
    with pytest.raises(ValueError, match='Unrecognized'):
        dreaming.perform_sleep_dreaming(
            active_id=persona_id,
            session_id='sess-staged-core',
            commit_payload='{"foo": "bar"}',
        )
    assert session.get_session_consolidation_info(persona_dir, 'sess-staged-core').consolidated is False

    # Staged core memory must have status='pending_approval' and be counted; tags deduplicated on added_memories
    core_payload = (
        '{"epilogue": "Done", '
        '"added_memories": [{"type": "fact", "scope": "incarnation", '
        '"content": "Tag dedup check.", "tags": ["dreaming", "ep0152", "dreaming"]}], '
        '"staged_core_memories": [{'
        '"core_type": "covenant", "derived_principle": "Preserve boundaries", '
        '"ethical_covenant": "Never bypass human approval", "content": "Staged core rule."}]}'
    )
    count = dreaming.perform_sleep_dreaming(
        active_id=persona_id,
        session_id='sess-staged-core',
        commit_payload=core_payload,
    )
    assert count == 2
    all_mems = MemoryManager(base_dir=persona_dir).load_all()
    core_mems = [m for m in all_mems if m.type.value == 'core']
    fact_mems = [m for m in all_mems if m.type.value == 'fact']
    assert len(core_mems) == 1
    assert core_mems[0].status == 'pending_approval'
    assert 'staged_core' in core_mems[0].tags
    assert len(fact_mems) == 1
    assert fact_mems[0].tags.count('dreaming') == 1


def test_prompt_embeds_valid_json_schema(mock_workspace):
    import json

    prompt = dreaming.build_note_dreaming_prompt(
        'sess-schema',
        [{'timestamp': '2026-12-01T12:00:00', 'sender': 'agent', 'content': 'Milestone A.'}],
    )
    schema_marker = 'Your Output MUST be a raw JSON object matching this schema:\n'
    schema_line = prompt.split(schema_marker, 1)[1].splitlines()[0]
    parsed = json.loads(schema_line)
    assert 'properties' in parsed
    assert 'memories' in parsed['properties']



