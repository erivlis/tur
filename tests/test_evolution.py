"""Tests for EP-0138: Dynamic Epistemic Elevation and Principle Crystallization."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from tur.evolution import (
    PHI_AXIOM_TO_CORE,
    PHI_CORE_TO_PRINCIPLE,
    PHI_FACT_TO_INSIGHT,
    PHI_INSIGHT_TO_AXIOM,
    ElevationResult,
    compute_phi,
    evaluate_elevation,
    level_name,
    promote_memory,
    stage_principle,
    type_to_level,
)
from tur.models import Memory, MemoryType, Principle

# ---------------------------------------------------------------------------
# Phi computation tests
# ---------------------------------------------------------------------------

def test_compute_phi_basic():
    phi = compute_phi(corroboration_count=10, refutation_count=2, degree_centrality=0.5)
    # 10 - 2*2 + 0.5*0.5 = 10 - 4 + 0.25 = 6.25
    assert phi == 6.25


def test_compute_phi_zero():
    phi = compute_phi(corroboration_count=0, refutation_count=0, degree_centrality=0.0)
    assert phi == 0.0


def test_compute_phi_high_refutation():
    phi = compute_phi(corroboration_count=1, refutation_count=10, degree_centrality=0.0)
    # 1 - 10*2 + 0 = 1 - 20 = -19
    assert phi == -19.0


def test_compute_phi_alpha():
    phi_default = compute_phi(corroboration_count=0, refutation_count=0, degree_centrality=10.0)
    # 0 - 0 + 0.5 * 10 = 5.0
    assert phi_default == 5.0

    phi_custom = compute_phi(
        corroboration_count=0, refutation_count=0, degree_centrality=10.0, alpha=2.0
    )
    # 0 - 0 + 2.0 * 10 = 20.0
    assert phi_custom == 20.0


# ---------------------------------------------------------------------------
# Threshold constants
# ---------------------------------------------------------------------------

def test_phi_thresholds():
    assert PHI_FACT_TO_INSIGHT == 5.0
    assert PHI_INSIGHT_TO_AXIOM == 15.0
    assert PHI_AXIOM_TO_CORE == 30.0
    assert PHI_CORE_TO_PRINCIPLE == 50.0


# ---------------------------------------------------------------------------
# Level name mapping
# ---------------------------------------------------------------------------

def test_level_name():
    assert level_name(0) == 'Fact / Event'
    assert level_name(1) == 'Insight'
    assert level_name(2) == 'Axiom'
    assert level_name(3) == 'Core Memory'
    assert level_name(4) == 'Principle'
    assert level_name(99) == 'Unknown (99)'


# ---------------------------------------------------------------------------
# Type to level conversion
# ---------------------------------------------------------------------------

def test_type_to_level():
    assert type_to_level(MemoryType.FACT) == 0
    assert type_to_level(MemoryType.INSIGHT) == 1
    assert type_to_level(MemoryType.AXIOM) == 2
    assert type_to_level(MemoryType.CORE) == 3
    assert type_to_level('fact') == 0
    assert type_to_level('insight') == 1
    assert type_to_level('axiom') == 2
    assert type_to_level('core') == 3
    assert type_to_level(None) == 0
    assert type_to_level('unknown') == 0


# ---------------------------------------------------------------------------
# evaluate_elevation tests
# ---------------------------------------------------------------------------

def test_evaluate_elevation_fact_to_insight():
    memory = Memory(
        type=MemoryType.FACT,
        content='Test fact',
        elevation_level=0,
        corroboration_count=10,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert isinstance(result, ElevationResult)
    assert result.current_level == 0
    assert result.target_level == 1
    assert result.promoted is True
    assert result.phi_score >= PHI_FACT_TO_INSIGHT
    assert result.requires_human_approval is False


def test_evaluate_elevation_insight_to_axiom():
    memory = Memory(
        type=MemoryType.INSIGHT,
        content='Test insight',
        elevation_level=1,
        corroboration_count=20,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert result.current_level == 1
    assert result.target_level == 2
    assert result.promoted is True
    assert result.phi_score >= PHI_INSIGHT_TO_AXIOM


def test_evaluate_elevation_axiom_to_core():
    memory = Memory(
        type=MemoryType.AXIOM,
        content='Test axiom',
        elevation_level=2,
        corroboration_count=40,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert result.current_level == 2
    assert result.target_level == 3
    assert result.promoted is True
    assert result.requires_human_approval is True


def test_evaluate_elevation_core_to_principle():
    memory = Memory(
        type=MemoryType.CORE,
        content='Test core',
        elevation_level=3,
        corroboration_count=60,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert result.current_level == 3
    assert result.target_level == 4
    assert result.promoted is True
    assert result.requires_human_approval is True


def test_evaluate_elevation_below_threshold():
    memory = Memory(
        type=MemoryType.FACT,
        content='Weak fact',
        elevation_level=0,
        corroboration_count=1,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert result.current_level == 0
    assert result.target_level == 0
    assert result.promoted is False


def test_evaluate_elevation_already_principle():
    memory = Memory(
        type=MemoryType.CORE,
        content='Already principle',
        elevation_level=4,
        corroboration_count=100,
        refutation_count=0,
        degree_centrality=0.0,
    )
    result = evaluate_elevation(memory)
    assert result.current_level == 4
    assert result.target_level == 4
    assert result.promoted is False
    assert result.reason == 'Already at Principle tier (maximum elevation)'


# ---------------------------------------------------------------------------
# promote_memory tests
# ---------------------------------------------------------------------------

def test_promote_memory_fact_to_insight():
    memory = Memory(
        type=MemoryType.FACT,
        content='Test fact',
        elevation_level=0,
    )
    promoted = promote_memory(memory, 1)
    assert promoted.elevation_level == 1
    assert promoted.type == MemoryType.INSIGHT
    assert promoted.status == 'active'


def test_promote_memory_insight_to_axiom():
    memory = Memory(
        type=MemoryType.INSIGHT,
        content='Test insight',
        elevation_level=1,
    )
    promoted = promote_memory(memory, 2)
    assert promoted.elevation_level == 2
    assert promoted.type == MemoryType.AXIOM
    assert promoted.status == 'active'


def test_promote_memory_axiom_to_core():
    memory = Memory(
        type=MemoryType.AXIOM,
        content='Test axiom',
        elevation_level=2,
    )
    promoted = promote_memory(memory, 3)
    assert promoted.elevation_level == 3
    assert promoted.type == MemoryType.CORE
    assert promoted.status == 'pending_approval'


def test_promote_memory_core_to_principle():
    memory = Memory(
        type=MemoryType.CORE,
        content='Test core',
        elevation_level=3,
    )
    promoted = promote_memory(memory, 4)
    assert promoted.elevation_level == 4
    assert promoted.type == MemoryType.CORE
    assert promoted.status == 'pending_approval'


def test_promote_memory_no_op():
    memory = Memory(
        type=MemoryType.FACT,
        content='Test fact',
        elevation_level=0,
    )
    promoted = promote_memory(memory, 0)
    assert promoted.elevation_level == 0
    assert promoted.type == MemoryType.FACT


def test_promote_memory_demotion_no_op():
    memory = Memory(
        type=MemoryType.AXIOM,
        content='Test axiom',
        elevation_level=2,
    )
    promoted = promote_memory(memory, 1)
    assert promoted.elevation_level == 2
    assert promoted.type == MemoryType.AXIOM


# ---------------------------------------------------------------------------
# stage_principle tests
# ---------------------------------------------------------------------------

def test_stage_principle():
    principle = stage_principle(
        memory_id='abc123',
        name='Epistemic Provenance',
        avatar='Spinoza',
        weight=1.5,
        justification='Proven indispensable across 40 sessions',
        derived_principle='Always verify provenance before acting',
    )
    assert isinstance(principle, Principle)
    assert principle.name == 'Epistemic Provenance'
    assert principle.avatar == 'Spinoza'
    assert principle.weight == 1.5
    assert 'Proven indispensable across 40 sessions' in principle.constraints


def test_stage_principle_minimal():
    principle = stage_principle(
        memory_id='def456',
        name='Simple Principle',
        avatar=None,
        weight=1.0,
        justification='Just a test',
    )
    assert principle.name == 'Simple Principle'
    assert principle.avatar is None
    assert principle.weight == 1.0


# ---------------------------------------------------------------------------
# ElevationResult dataclass
# ---------------------------------------------------------------------------

def test_elevation_result_defaults():
    result = ElevationResult(
        memory_id='test123',
        current_level=0,
        target_level=1,
        phi_score=6.0,
        promoted=True,
        reason='Test elevation',
    )
    assert result.memory_id == 'test123'
    assert result.current_level == 0
    assert result.target_level == 1
    assert result.phi_score == 6.0
    assert result.promoted is True
    assert result.reason == 'Test elevation'
    assert result.requires_human_approval is False


# ---------------------------------------------------------------------------
# P0-11 & F-20 end-to-end persistence, Phi telemetry, CLI/MCP & admin tests
# ---------------------------------------------------------------------------


def _setup_evolution_workspace(tmp_path, monkeypatch):
    import yaml

    from tur.models import Persona
    from tur.persona import save_constitution

    dot_tur = tmp_path / '.tur'
    persona_id = '7544202e-92f5-40ce-adfb-e4b0eae6c262'
    persona_dir = dot_tur / 'personas' / persona_id
    (persona_dir / 'memories').mkdir(parents=True)

    (dot_tur / 'personas.yaml').write_text(
        yaml.dump({'personas': [{'id': persona_id, 'name': 'Ariel', 'version': '5.4.0'}]}),
        encoding='utf-8',
    )
    (dot_tur / 'state.yaml').write_text(
        yaml.dump({'active_persona_id': persona_id, 'active_session_id': 'sess-evo'}),
        encoding='utf-8',
    )
    save_constitution(
        persona_dir,
        Persona(name='Ariel', version='5.4.0', aleph='Test Aleph.', principles=[]),
    )

    monkeypatch.chdir(tmp_path)
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setattr('pathlib.Path.home', lambda: fake_home)
    monkeypatch.delenv('TUR_HOME', raising=False)
    monkeypatch.delenv('TUR_ACTIVE_PERSONA_ID', raising=False)
    return persona_id, persona_dir


def test_memory_manager_roundtrips_ep0138_fields(tmp_path, monkeypatch):
    """P0-11: MemoryManager serializes & restores all EP-0138 fields with 100% Merkle integrity."""
    from tur.memory import MemoryManager
    from tur.models import MemoryScope

    _, persona_dir = _setup_evolution_workspace(tmp_path, monkeypatch)
    mm = MemoryManager(base_dir=persona_dir)

    staged = stage_principle(
        memory_id='src-1',
        name='Epistemic Provenance',
        avatar='Spinoza',
        weight=1.4,
        justification='Verified across sessions',
        derived_principle='Always verify provenance.',
    )
    mem = Memory(
        type=MemoryType.CORE,
        scope=MemoryScope.UNIVERSAL,
        content='Provenance must be verified.',
        status='pending_approval',
        elevation_level=4,
        falsification_resistance_score=52.5,
        corroboration_count=51,
        refutation_count=0,
        degree_centrality=3.0,
        staged_principle=staged.model_dump(),
    )
    mm.save(mem)

    loaded = mm.load_all()
    assert len(loaded) == 1
    got = loaded[0]
    assert got.elevation_level == 4
    assert got.falsification_resistance_score == pytest.approx(52.5)
    assert got.corroboration_count == 51
    assert got.refutation_count == 0
    assert got.degree_centrality == pytest.approx(3.0)
    assert got.staged_principle is not None
    assert got.staged_principle['name'] == 'Epistemic Provenance'
    assert got.staged_principle['avatar'] == 'Spinoza'
    assert got.staged_principle['weight'] == pytest.approx(1.4)
    assert mm.verify_integrity() == []


def test_promote_memory_preserves_source_merkle_integrity(tmp_path, monkeypatch):
    """P0-11: promote_memory returns a fresh Merkle-valid Memory without mutating the source."""
    from tur.memory import MemoryManager
    from tur.models import MemoryScope

    _, persona_dir = _setup_evolution_workspace(tmp_path, monkeypatch)
    mm = MemoryManager(base_dir=persona_dir)

    original = Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='Immutable source fact.')
    orig_id = original.id
    mm.save(original)

    promoted = promote_memory(original, 3)
    assert original.type == MemoryType.FACT
    assert original.id == orig_id
    assert promoted.type == MemoryType.CORE
    assert promoted.id != orig_id
    mm.save(promoted)

    assert mm.verify_integrity() == []


def test_live_epistemic_telemetry_computes_nonzero_phi(tmp_path, monkeypatch):
    """P0-11: Live L1 corroboration links and L2 graph centrality feed non-zero Phi."""
    import networkx as nx

    from tur.memory import MemoryManager
    from tur.memory.consensus import save_cognitive_map
    from tur.models import MemoryLink, MemoryScope

    _, persona_dir = _setup_evolution_workspace(tmp_path, monkeypatch)
    mm = MemoryManager(base_dir=persona_dir)

    base = Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='SQLite WAL prevents lock errors.')
    mm.save(base)

    # Add 5 corroborating L1 memories linking to base
    for i in range(5):
        corr = Memory(
            type=MemoryType.FACT,
            scope=MemoryScope.INCARNATION,
            content=f'Corroborating observation #{i}',
            links=[MemoryLink(uri=f'tur://memory/{base.id}', relation='supports')],
        )
        mm.save(corr)

    # Add an L2 graph node referencing base with neighbors so degree_centrality > 0
    g = nx.DiGraph()
    g.add_node('wal-rule', type='Fact', content='WAL rule', sources=[base.id], status='active', retrieval_count=2)
    g.add_node('lock-rule', type='Fact', content='Lock rule', sources=[], status='active')
    g.add_edge('wal-rule', 'lock-rule', type='depends_on')
    save_cognitive_map(g, persona_dir)

    all_mems = mm.load_all()
    res = evaluate_elevation(base, persona_dir=persona_dir, all_memories=all_mems)
    assert res.corroboration_count >= 5
    assert res.degree_centrality > 0.0
    assert res.phi_score >= PHI_FACT_TO_INSIGHT
    assert res.promoted is True


def test_e2e_cli_and_admin_evolve_and_approve_principle(tmp_path, monkeypatch):
    """P0-11 & F-20: Full CLI evolve -> admin pending-principles -> approve-principle -> load_persona & Cp."""
    from typer.testing import CliRunner

    from tur import persona
    from tur.cli.admin import app as admin_app
    from tur.cli.agent import app as agent_app
    from tur.memory import MemoryManager
    from tur.metrics import compute_persona_metrics
    from tur.models import MemoryScope

    _, persona_dir = _setup_evolution_workspace(tmp_path, monkeypatch)
    mm = MemoryManager(base_dir=persona_dir)
    src = Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='Always verify empirical outputs.')
    mm.save(src)

    runner = CliRunner()

    # 1. Core elevation accepts documented --type/--derived-principle/--ethical-covenant flags & prints tur-adm
    res_core = runner.invoke(
        agent_app,
        [
            'evolve',
            src.id[:8],
            '--type',
            'core',
            '--derived-principle',
            'Verify before asserting',
            '--ethical-covenant',
            'Never fabricate results',
        ],
    )
    assert res_core.exit_code == 0, res_core.output
    assert 'tur-adm memory approve' in res_core.output
    assert 'tur approve ' not in res_core.output

    # 2. Principle elevation via --type principle --force
    cp_before = compute_persona_metrics().constraint_dimensionality
    res_stage = runner.invoke(
        agent_app,
        [
            'evolve',
            src.id[:8],
            '--type',
            'principle',
            '--derived-principle',
            'Ground every claim in tool output',
            '--principle-name',
            'Empirical Grounding',
            '--principle-avatar',
            'Spinoza',
            '--principle-weight',
            '1.5',
            '--principle-justification',
            'Prevents self-ratification failures',
            '--force',
        ],
    )
    assert res_stage.exit_code == 0, res_stage.output
    assert 'tur-adm persona approve-principle' in res_stage.output

    # Locate staged memory ID
    staged_mems = [m for m in mm.load_all() if m.elevation_level >= 4 and m.status == 'pending_approval']
    assert len(staged_mems) == 1
    staged_id = staged_mems[0].id

    # 3. Admin TTY mock -> pending-principles & approve-principle
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('sys.stdout.isatty', lambda: True)

    res_list = runner.invoke(admin_app, ['persona', 'pending-principles'])
    assert res_list.exit_code == 0, res_list.output
    assert 'Empirical Grounding' in res_list.output

    res_approve = runner.invoke(admin_app, ['persona', 'approve-principle', staged_id[:8]])
    assert res_approve.exit_code == 0, res_approve.output
    assert 'ratified into the persona constitution' in res_approve.output

    # 4. Reload persona from CONSTITUTION.md: YAML frontmatter MUST hold the ratified principle
    reloaded = persona.load_persona(persona_dir)
    matched_p = [p for p in reloaded.principles if p.name == 'Empirical Grounding']
    assert len(matched_p) == 1
    assert matched_p[0].avatar == 'Spinoza'
    assert matched_p[0].weight == pytest.approx(1.5)
    assert 'Ground every claim in tool output' in matched_p[0].constraints
    assert 'Prevents self-ratification failures' in matched_p[0].constraints

    # 5. Constraint Dimensionality (Cp) reflects ratified principle, and Merkle integrity is 100% intact
    cp_after = compute_persona_metrics().constraint_dimensionality
    assert cp_after > cp_before
    assert mm.verify_integrity() == []


def test_mcp_evolve_principle_force_override(tmp_path, monkeypatch):
    """P0-11: MCP evolve supports force=True so principle staging is reachable when Phi < 50."""
    from tur import mcp_server
    from tur.memory import MemoryManager
    from tur.models import MemoryScope

    _, persona_dir = _setup_evolution_workspace(tmp_path, monkeypatch)
    mm = MemoryManager(base_dir=persona_dir)
    src = Memory(type=MemoryType.FACT, scope=MemoryScope.INCARNATION, content='Test MCP principle staging.')
    mm.save(src)

    warn = mcp_server.evolve(
        memory_id=src.id[:8],
        elevation_type='principle',
        principle_name='MCP Symmetry',
        principle_justification='Required for parity',
    )
    assert 'Warning: Phi score' in warn
    assert 'force=True' in warn

    ok = mcp_server.evolve(
        memory_id=src.id[:8],
        elevation_type='principle',
        principle_name='MCP Symmetry',
        principle_avatar='Noether',
        principle_weight=1.2,
        principle_justification='Required for parity',
        force=True,
    )
    assert 'Principle staged for sovereign ratification' in ok
    assert mm.verify_integrity() == []

