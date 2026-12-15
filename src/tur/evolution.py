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

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tur.models import Memory, MemoryLink, MemoryScope, MemoryType, Principle

# Phase transition thresholds for the Falsification Resistance Score (Phi)
PHI_FACT_TO_INSIGHT = 5.0
PHI_INSIGHT_TO_AXIOM = 15.0
PHI_AXIOM_TO_CORE = 30.0
PHI_CORE_TO_PRINCIPLE = 50.0

# Alpha weight for degree centrality in the Phi computation
ALPHA_CENTRALITY = 0.5

# Mapping from elevation level to MemoryType
LEVEL_TO_TYPE: dict[int, MemoryType | None] = {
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

_CORROBORATION_RELATIONS = frozenset({'supports', 'corroborates', 'refines', 'confirms'})
_REFUTATION_RELATIONS = frozenset({'refutes', 'refuted_by', 'contradicts', 'supersedes'})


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
    corroboration_count: int = 0
    refutation_count: int = 0
    degree_centrality: float = 0.0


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


def _extract_l2_telemetry(
    memory_id: str,
    persona_dir: Path,
) -> tuple[int, int, float]:
    """Derive corroboration, refutation, and degree centrality from the L2 Cognitive Map."""
    import networkx as nx

    from tur.memory import load_cognitive_map

    graph = load_cognitive_map(persona_dir)
    if graph is None or graph.number_of_nodes() == 0:
        return 0, 0, 0.0

    centrality_map = nx.degree_centrality(graph) if graph.number_of_nodes() > 1 else {}
    l2_corroboration = 0
    l2_refutation = 0
    max_centrality = 0.0

    for node_id, data in graph.nodes(data=True):
        sources = data.get('sources') or []
        if not isinstance(sources, list):
            continue
        if memory_id not in sources and not any(str(s).startswith(memory_id) for s in sources):
            continue
        status = str(data.get('status', 'active'))
        if status in ('refuted', 'superseded'):
            l2_refutation += 1
        else:
            l2_corroboration += 1 + int(data.get('retrieval_count', 0) or 0)
        max_centrality = max(max_centrality, float(centrality_map.get(node_id, 0.0)))

    return l2_corroboration, l2_refutation, max_centrality


def compute_live_epistemic_telemetry(
    memory: Memory,
    persona_dir: Path,
    all_memories: list[Memory] | None = None,
) -> tuple[int, int, float]:
    """Derive live corroboration, refutation, and degree centrality from L1 links and L2 graph.

    Takes the maximum of stored memory counters and live repository observations so
    explicitly recorded values are never lost while newly accrued evidence is reflected.
    """
    corroboration = int(memory.corroboration_count or 0)
    refutation = int(memory.refutation_count or 0)
    centrality = float(memory.degree_centrality or 0.0)

    if not memory.id:
        return corroboration, refutation, centrality

    target_uri = f'tur://memory/{memory.id}'
    l1_corroboration = 0
    l1_refutation = 0
    if all_memories is not None:
        for other in all_memories:
            if other.id == memory.id:
                continue
            for link in other.links:
                if link.uri != target_uri and not link.uri.endswith(f'/{memory.id}'):
                    continue
                rel = (link.relation or '').strip().lower()
                if rel in _REFUTATION_RELATIONS:
                    l1_refutation += 1
                elif rel in _CORROBORATION_RELATIONS or not rel:
                    l1_corroboration += 1

    l2_corroboration = 0
    l2_refutation = 0
    l2_centrality = 0.0
    with contextlib.suppress(Exception):
        l2_corroboration, l2_refutation, l2_centrality = _extract_l2_telemetry(memory.id, persona_dir)

    return (
        max(corroboration, l1_corroboration + l2_corroboration),
        max(refutation, l1_refutation + l2_refutation),
        max(centrality, l2_centrality),
    )


def evaluate_elevation(
    memory: Memory,
    *,
    persona_dir: Path | None = None,
    all_memories: list[Memory] | None = None,
) -> ElevationResult:
    """
    Evaluate whether a memory is eligible for elevation to the next epistemological tier.

    When ``persona_dir`` is provided, enriches corroboration, refutation, and L2 degree
    centrality from live workspace state before computing Phi.

    Args:
        memory: The Memory to evaluate.
        persona_dir: Optional persona directory for live L1/L2 telemetry enrichment.
        all_memories: Optional preloaded list of L1 memories to avoid redundant disk reads.

    Returns:
        ElevationResult with promotion decision and reasoning.
    """
    current_level = max(int(memory.elevation_level or 0), type_to_level(memory.type))
    if persona_dir is not None:
        corroboration, refutation, centrality = compute_live_epistemic_telemetry(
            memory,
            persona_dir,
            all_memories=all_memories,
        )
    else:
        corroboration = memory.corroboration_count or 0
        refutation = memory.refutation_count or 0
        centrality = memory.degree_centrality or 0.0

    phi = compute_phi(corroboration, refutation, centrality)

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
        corroboration_count=corroboration,
        refutation_count=refutation,
        degree_centrality=centrality,
    )


def promote_memory(memory: Memory, target_level: int) -> Memory:
    """
    Promote a memory to the target epistemological tier without mutating the source hash.

    Returns a new Merkle-valid Memory object (with a freshly computed SHA-256 ``id``
    and a lineage link back to the original memory) whenever ``target_level`` advances
    the memory's tier. For Principle tier (level 4), the returned memory has
    ``status='pending_approval'`` awaiting sovereign human ratification.

    Args:
        memory: The source Memory to promote.
        target_level: The target epistemological tier (0-4).

    Returns:
        A promoted Memory object (or the original memory unchanged if no promotion occurs).
    """
    current_level = memory.elevation_level or 0

    if target_level <= current_level:
        return memory

    if target_level == 1:
        new_type = MemoryType.INSIGHT
        new_status = 'active'
    elif target_level == 2:
        new_type = MemoryType.AXIOM
        new_status = 'active'
    elif target_level in (3, 4):
        new_type = MemoryType.CORE
        new_status = 'pending_approval'
    else:
        return memory

    links = list(memory.links)
    if memory.id:
        lineage_uri = f'tur://memory/{memory.id}'
        if not any(lnk.uri == lineage_uri for lnk in links):
            links.append(MemoryLink(uri=lineage_uri, relation='elevated_from'))

    return Memory(
        id='',
        timestamp=memory.timestamp,
        type=new_type,
        scope=memory.scope,
        tags=list(memory.tags),
        content=memory.content,
        links=links,
        source_session=memory.source_session,
        core_type=memory.core_type,
        derived_principle=memory.derived_principle,
        ethical_covenant=memory.ethical_covenant,
        status=new_status,
        elevation_level=target_level,
        falsification_resistance_score=memory.falsification_resistance_score,
        corroboration_count=memory.corroboration_count,
        refutation_count=memory.refutation_count,
        degree_centrality=memory.degree_centrality,
        staged_principle=dict(memory.staged_principle) if memory.staged_principle else None,
        confidence=memory.confidence,
        provenance=memory.provenance,
        decay=memory.decay,
        schema_version=memory.schema_version,
    )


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
    constraints: list[str] = []
    if derived_principle and derived_principle.strip():
        constraints.append(derived_principle.strip())
    if justification and justification.strip() and justification.strip() not in constraints:
        constraints.append(justification.strip())

    return Principle(
        name=name,
        avatar=avatar,
        role='epistemic_elevation',
        constraints=constraints,
        weight=weight,
    )


def build_staged_principle_memory(
    source_memory: Memory,
    staged_principle: Principle,
    eval_result: ElevationResult,
    *,
    derived_principle: str | None = None,
    ethical_covenant: str | None = None,
) -> Memory:
    """Build a fresh, Merkle-valid Core Memory representing a staged Principle proposal."""
    links = [MemoryLink(uri=f'tur://memory/{source_memory.id}', relation='elevated_from')] if source_memory.id else []
    tags = list(dict.fromkeys([*source_memory.tags, 'evolution', 'staged_principle']))
    return Memory(
        id='',
        type=MemoryType.CORE,
        scope=MemoryScope.UNIVERSAL,
        tags=tags,
        content=source_memory.content,
        links=links,
        source_session=source_memory.source_session,
        core_type=source_memory.core_type or 'epistemic_elevation',
        derived_principle=derived_principle or staged_principle.name,
        ethical_covenant=ethical_covenant or (staged_principle.constraints[-1] if staged_principle.constraints else ''),
        status='pending_approval',
        elevation_level=4,
        falsification_resistance_score=eval_result.phi_score,
        corroboration_count=eval_result.corroboration_count,
        refutation_count=eval_result.refutation_count,
        degree_centrality=eval_result.degree_centrality,
        staged_principle=staged_principle.model_dump(),
        confidence=source_memory.confidence,
        provenance=source_memory.provenance,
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
