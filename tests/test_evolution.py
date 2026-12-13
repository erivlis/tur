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
