"""
EP-0138: Dynamic Epistemic Elevation and Principle Crystallization Lifecycle.

Implements the five-tier Epistemological Spectrum:

    Level 0: FACT / EVENT          - Terrain-bound empirical observation (t_1/2 = 14d)
    Level 1: INSIGHT               - Derived deduction & structural pattern (t_1/2 = 90d)
    Level 2: AXIOM                 - Durable architectural rule (t_1/2 = 365d)
    Level 3: CORE MEMORY           - Relational anchor & epoch milestone (t_1/2 = inf)
    Level 4: PRINCIPLE             - Constitutional invariant / guardrail (t_1/2 = inf)

Elevation is governed by the Falsification Resistance Score Phi (m):

    Phi(m) = sum_corroboration(m) - sum_refutation_penalty(m) + alpha * degree_centrality(m)

Phase transition thresholds:
    Phi >= 5.0:   Fact -> Insight (during session dreaming)
    Phi >= 15.0:  Insight -> Axiom
    Phi >= 30.0:  Axiom -> Core Memory (requires tur evolve --type core + tur-adm memory approve)
    Phi >= 50.0:  Core Memory -> Principle (requires tur evolve --type principle + tur-adm persona approve-principle)

All Principle elevations require sovereign human approval via `tur-adm persona approve-principle`
(the Golem Protocol boundary).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tur.models import Memory, MemoryType, Principle

# Phase transition thresholds for the Falsification Resistance Score (Phi)
PHI_FACT_TO_INSIGHT = 5.0
PHI_INSIGHT_TO_AXIOM = 15.0
PHI_AXIOM_TO_CORE = 30.0
PHI_CORE_TO_PRINCIPLE = 50.0

# Alpha weight for degree centrality in the Phi computation
ALPHA_CENTRALITY = 0.5

# Mapping from elevation level to MemoryType
LEVEL_TO_TYPE: dict[int, MemoryType] = {
    0: MemoryType.FACT,
    1: MemoryType.INSIGHT,
    2: MemoryType.AXIOM,
    3: MemoryType.CORE,
    4: None,  # Principle is stored in Persona.principles, not as a Memory
}

TYPE_TO_LEVEL: dict[MemoryType | str, int] = {
    MemoryType.FACT: 0,
    MemoryType.INSIGHT: 1,
    MemoryType.AXIOM: 2,
    MemoryType.CORE: 3,
    'fact': 0,
    'insight': 1,
    'axiom': 2,
    'core': 3,
}


@dataclass
class ElevationResult:
    """Result of an elevation evaluation."""

    memory_id: str
    current_level: int
    target_level: int
    phi_score: float
    promoted: bool
    reason: str
    requires_human_approval: bool = False


def compute_phi(
    corroboration_count: int,
    refutation_count: int,
    degree_centrality: float,
    alpha: float = ALPHA_CENTRALITY,
) -> float:
    """
    Compute the Falsification Resistance Score (Phi) for a memory.

    Phi(m) = sum_corroboration(m) - sum_refutation_penalty(m) + alpha * degree_centrality(m)

    Args:
        corroboration_count: Number of corroborating observations across sessions.
        refutation_count: Number of refutation events against this memory.
        degree_centrality: Graph centrality measure in the L2 Cognitive Map.
        alpha: Weighting factor for degree centrality (default 0.5).

    Returns:
        The computed Phi score.
    """
    corroboration = float(corroboration_count)
    refutation_penalty = float(refutation_count) * 2.0  # Refutations weigh more heavily
    centrality_bonus = alpha * degree_centrality

    return corroboration - refutation_penalty + centrality_bonus


def evaluate_elevation(memory: Memory) -> ElevationResult:
    """
    Evaluate whether a memory is eligible for elevation to the next epistemological tier.

    Args:
        memory: The Memory to evaluate.

    Returns:
        ElevationResult with promotion decision and reasoning.
    """
    current_level = memory.elevation_level or 0
    phi = compute_phi(
        memory.corroboration_count or 0,
        memory.refutation_count or 0,
        memory.degree_centrality or 0.0,
    )

    # Determine the target level based on Phi thresholds
    target_level = current_level
    reason = 'Below elevation threshold'

    if current_level == 0 and phi >= PHI_FACT_TO_INSIGHT:
        target_level = 1
        reason = f'Phi {phi:.2f} >= {PHI_FACT_TO_INSIGHT}: Fact -> Insight'
    elif current_level == 1 and phi >= PHI_INSIGHT_TO_AXIOM:
        target_level = 2
        reason = f'Phi {phi:.2f} >= {PHI_INSIGHT_TO_AXIOM}: Insight -> Axiom'
    elif current_level == 2 and phi >= PHI_AXIOM_TO_CORE:
        target_level = 3
        reason = f'Phi {phi:.2f} >= {PHI_AXIOM_TO_CORE}: Axiom -> Core Memory'
    elif current_level == 3 and phi >= PHI_CORE_TO_PRINCIPLE:
        target_level = 4
        reason = f'Phi {phi:.2f} >= {PHI_CORE_TO_PRINCIPLE}: Core Memory -> Principle'
    elif current_level == 4:
        reason = 'Already at Principle tier (maximum elevation)'

    requires_human_approval = target_level in (3, 4)  # Core Memory and Principle need human approval

    return ElevationResult(
        memory_id=memory.id or '',
        current_level=current_level,
        target_level=target_level,
        phi_score=phi,
        promoted=target_level > current_level,
        reason=reason,
        requires_human_approval=requires_human_approval,
    )


def promote_memory(memory: Memory, target_level: int) -> Memory:
    """
    Promote a memory to the target epistemological tier.

    Updates the memory's type, elevation_level, and status accordingly.
    For Principle tier (level 4), the memory is marked pending_approval
    awaiting sovereign human ratification.

    Args:
        memory: The Memory to promote.
        target_level: The target epistemological tier (0-4).

    Returns:
        The promoted Memory object.
    """
    current_level = memory.elevation_level or 0

    if target_level <= current_level:
        return memory

    memory.elevation_level = target_level

    if target_level == 1:
        memory.type = MemoryType.INSIGHT
        memory.status = 'active'
    elif target_level == 2:
        memory.type = MemoryType.AXIOM
        memory.status = 'active'
    elif target_level == 3:
        memory.type = MemoryType.CORE
        memory.status = 'pending_approval'  # Requires tur-adm memory approve
    elif target_level == 4:
        memory.type = MemoryType.CORE
        memory.status = 'pending_approval'  # Requires tur-adm persona approve-principle

    return memory


def stage_principle(
    memory_id: str,
    name: str,
    avatar: str | None,
    weight: float,
    justification: str,
    derived_principle: str | None = None,
) -> Principle:
    """
    Stage a Principle proposal for sovereign human ratification.

    The principle is NOT inserted into CONSTITUTION.md directly. It is returned
    as a Principle object that the admin CLI (`tur-adm persona approve-principle`)
    can ratify into the persona constitution.

    Args:
        memory_id: The source memory ID being elevated.
        name: The abstract principle name (e.g., 'Epistemic Provenance').
        avatar: The philosophical persona/avatar (e.g., 'Spinoza').
        weight: The importance weight (0.0 to 2.0).
        justification: Justification for elevation.
        derived_principle: The concrete behavioral instruction.

    Returns:
        A Principle object staged for ratification.
    """
    return Principle(
        name=name,
        avatar=avatar,
        role='epistemic_elevation',
        constraints=[justification] if justification else [],
        weight=weight,
    )


def level_name(level: int) -> str:
    """Return the human-readable name for an epistemological tier."""
    names = {
        0: 'Fact / Event',
        1: 'Insight',
        2: 'Axiom',
        3: 'Core Memory',
        4: 'Principle',
    }
    return names.get(level, f'Unknown ({level})')


def type_to_level(memory_type: str | MemoryType | None) -> int:
    """Convert a MemoryType to its epistemological level."""
    if memory_type is None:
        return 0
    if isinstance(memory_type, MemoryType):
        memory_type = memory_type.value
    return TYPE_TO_LEVEL.get(memory_type, 0)
