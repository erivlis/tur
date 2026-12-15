"""Comprehensive tests for EP-0122: Algebraic Meditation Consensus."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import networkx as nx
import pytest
import yaml
from typer.testing import CliRunner

from tur import mcp_server, session
from tur.cli.agent import app as cli_app
from tur.compiler import compile_persona
from tur.memory.consensus import (
    ProvenancePolynomial,
    apply_apophatic_refutation,
    apply_jtms_containment,
    build_manifestation_subgraph,
    compute_noisy_or_confidence,
    enforce_apophatic_boundaries,
    inspect_node_provenance,
    is_apophatic_node,
    run_meditation_sync,
    save_cognitive_map,
    semilattice_join,
)
from tur.memory.introspection import (
    HebbianGraphDecayer,
    TruthMaintenanceEngine,
    format_graph_as_mermaid,
    load_cognitive_map,
    load_l2_graph_from_okf,
)
from tur.models import EdgeType, NodeType, Persona, SessionState, UserProfile

runner = CliRunner()


@pytest.fixture
def consensus_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    """Create a fully isolated local .tur workspace for Meditation Sync tests."""
    dot_tur = tmp_path / '.tur'
    dot_tur.mkdir()
    personas_dir = dot_tur / 'personas'
    personas_dir.mkdir()

    persona_id = '7544202e-92f5-40ce-adfb-e4b0eae6c262'
    persona_dir = personas_dir / persona_id
    persona_dir.mkdir(parents=True)
    (persona_dir / 'memories' / 'archive').mkdir(parents=True)

    persona_yaml = {
        'name': 'Ariel',
        'version': '5.4.0',
        'model': 'gemini-3.1-pro-preview',
        'aleph': 'To safeguard empirical clarity.',
        'principles': [],
    }
    (persona_dir / 'persona.yaml').write_text(yaml.safe_dump(persona_yaml), encoding='utf-8')
    (dot_tur / 'personas.yaml').write_text(
        yaml.safe_dump({'personas': [{'id': persona_id, 'name': 'Ariel', 'version': '5.4.0'}]}),
        encoding='utf-8',
    )
    (dot_tur / 'state.yaml').write_text(yaml.safe_dump({'active_persona_id': persona_id}), encoding='utf-8')

    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('TUR_PROJECT_DIR', str(tmp_path))
    monkeypatch.delenv('TUR_AGENT_ID', raising=False)
    monkeypatch.setattr(Path, 'home', lambda: fake_home)
    monkeypatch.setattr(mcp_server, '_active_session_id', None)

    return tmp_path, persona_dir, persona_id


# ============================================================================
# 1. N[X] Provenance Semiring & Join Lattice Axioms
# ============================================================================


def test_provenance_polynomial_semiring_axioms():
    """Verify commutative semiring (N[X], +, *, 0, 1) laws."""
    zero = ProvenancePolynomial.zero()
    one = ProvenancePolynomial.one()
    a = ProvenancePolynomial.from_variable('agent_a')
    b = ProvenancePolynomial.from_variable('agent_b')
    c = ProvenancePolynomial.from_variable('agent_c')

    # Additive identity, commutativity, associativity
    assert a + zero == a
    assert zero + a == a
    assert a + b == b + a
    assert (a + b) + c == a + (b + c)

    # Multiplicative identity, commutativity, associativity
    assert a * one == a
    assert one * a == a
    assert a * b == b * a
    assert (a * b) * c == a * (b * c)

    # Absorbing zero (annihilator)
    assert zero * a == zero
    assert a * zero == zero
    assert (a + b).annihilate() == zero
    assert zero.is_zero()
    assert not a.is_zero()

    # Distributivity: a * (b + c) == a * b + a * c
    assert a * (b + c) == (a * b) + (a * c)
    assert (a + b) * c == (a * c) + (b * c)

    # Canonical string formatting & metadata properties
    ab_sum = a + b
    assert ab_sum.format() == 'agent_a ⊕ agent_b'
    assert ab_sum.variables == frozenset({'agent_a', 'agent_b'})
    assert ab_sum.degree == 1
    assert ab_sum.total_support == 2

    ab_prod = a * b
    assert ab_prod.format() == 'agent_a ⊗ agent_b'
    assert ab_prod.degree == 2

    assert (a + a).format() == '2·agent_a'
    assert zero.format() == '0 (Annihilated)'
    assert one.format() == '1'


def test_provenance_polynomial_crdt_join_and_serialization():
    """Verify join-semilattice axioms (idempotence, commutativity, associativity) and dict/string round-trip."""
    a = ProvenancePolynomial.from_variable('agent_a')
    b = ProvenancePolynomial.from_variable('agent_b')
    c = ProvenancePolynomial.from_variable('agent_c')

    # Disjoint join equals semiring addition
    assert a.join(b) == a + b

    # Idempotence, commutativity, associativity
    assert a.join(a) == a
    assert (a + b).join(a + b) == a + b
    assert a.join(b) == b.join(a)
    assert a.join(b).join(c) == a.join(b.join(c))

    # Serialization round-trip (dict, formatted string, ASCII string, int, None)
    poly = (a * b) + c + c
    serialized = poly.to_dict()
    restored = ProvenancePolynomial.from_dict(serialized)
    assert restored == poly
    assert ProvenancePolynomial.coerce(serialized) == poly
    assert ProvenancePolynomial.coerce(poly.format()) == poly
    assert ProvenancePolynomial.coerce('agent_a * agent_b + 2*agent_c') == poly
    assert ProvenancePolynomial.coerce(None) == ProvenancePolynomial.zero()
    assert ProvenancePolynomial.coerce(1) == ProvenancePolynomial.one()


# ============================================================================
# 2. CRDT Semilattice Join Axioms over nx.DiGraph
# ============================================================================


def _graph_signature(graph: nx.DiGraph) -> tuple[list[tuple[str, dict]], list[tuple[str, str, dict]]]:
    """Canonical structural signature for comparing two DiGraphs for exact equality."""
    nodes = [(n, dict(graph.nodes[n])) for n in sorted(graph.nodes)]
    edges = [(u, v, dict(graph.edges[u, v])) for u, v in sorted(graph.edges)]
    return nodes, edges


def _make_manifestation_graph(agent: str, nodes: list[dict], edges: list[dict] | None = None) -> nx.DiGraph:
    return build_manifestation_subgraph(agent, {'nodes': nodes, 'edges': edges or []})


def test_semilattice_join_commutativity_associativity_idempotence():
    """Verify A ⊔ B == B ⊔ A, (A ⊔ B) ⊔ C == A ⊔ (B ⊔ C), and A ⊔ A == A."""
    g_a = _make_manifestation_graph(
        'agent_a',
        nodes=[
            {'id': 'shared-db', 'type': 'Fact', 'content': 'Use SQLite WAL mode', 'confidence': 0.8},
            {'id': 'only-a', 'type': 'Insight', 'content': 'Minority insight A', 'confidence': 0.75},
            {'id': 'node-x', 'type': 'Concept', 'content': 'Service X', 'confidence': 0.9},
        ],
        edges=[
            {'source': 'node-x', 'target': 'shared-db', 'type': 'depends_on', 'confidence': 0.8},
        ],
    )
    g_b = _make_manifestation_graph(
        'agent_b',
        nodes=[
            {'id': 'shared-db', 'type': 'Fact', 'content': 'Use SQLite WAL mode', 'confidence': 0.7},
            {'id': 'only-b', 'type': 'Fact', 'content': 'Observation B', 'confidence': 0.85},
            {'id': 'node-x', 'type': 'Concept', 'content': 'Service X', 'confidence': 0.6},
        ],
        edges=[
            {'source': 'node-x', 'target': 'shared-db', 'type': 'refines', 'confidence': 0.75},
        ],
    )
    g_c = _make_manifestation_graph(
        'agent_c',
        nodes=[
            {'id': 'shared-db', 'type': 'Fact', 'content': 'Use SQLite WAL mode', 'confidence': 0.5},
            {'id': 'node-x', 'type': 'Concept', 'content': 'Service X', 'confidence': 0.7},
        ],
        edges=[
            {'source': 'node-x', 'target': 'shared-db', 'type': 'depends_on', 'confidence': 0.6},
        ],
    )

    # Commutativity: G_A ⊔ G_B == G_B ⊔ G_A
    ab = semilattice_join(g_a, g_b)
    ba = semilattice_join(g_b, g_a)
    assert _graph_signature(ab) == _graph_signature(ba)

    # Associativity: (G_A ⊔ G_B) ⊔ G_C == G_A ⊔ (G_B ⊔ G_C)
    ab_c = semilattice_join(ab, g_c)
    a_bc = semilattice_join(g_a, semilattice_join(g_b, g_c))
    assert _graph_signature(ab_c) == _graph_signature(a_bc)

    # Idempotence: G_A ⊔ G_A == G_A (normalized) and (G_A ⊔ G_B) ⊔ (G_A ⊔ G_B) == G_A ⊔ G_B
    aa = semilattice_join(g_a, g_a)
    aaa = semilattice_join(aa, g_a)
    assert _graph_signature(aa) == _graph_signature(aaa)
    assert _graph_signature(semilattice_join(ab, ab)) == _graph_signature(ab)

    # Verify noisy-OR confidence reinforcement on shared-db: 1 - (1 - 0.8)(1 - 0.7) = 0.94
    assert ab.nodes['shared-db']['confidence'] == pytest.approx(0.94, abs=1e-9)
    assert ProvenancePolynomial.coerce(ab.nodes['shared-db']['provenance']).format() == 'agent_a ⊕ agent_b'

    # Verify minority insight is preserved without attenuation
    assert 'only-a' in ab
    assert ab.nodes['only-a']['confidence'] == pytest.approx(0.75, abs=1e-9)

    # Verify conflicting edges on (node-x, shared-db) are preserved in jtms_branches, not clobbered
    edge_data = ab.edges['node-x', 'shared-db']
    assert edge_data['conflict'] is True
    branch_types = [b['type'] for b in edge_data['jtms_branches']]
    assert branch_types == ['depends_on', 'refines']


def test_noisy_or_confidence_formula():
    """Verify noisy-OR calculation across independent manifestations."""
    assert compute_noisy_or_confidence({}) == pytest.approx(1.0)
    assert compute_noisy_or_confidence({'a': 0.8}) == pytest.approx(0.8)
    assert compute_noisy_or_confidence({'a': 0.8, 'b': 0.7}) == pytest.approx(0.94)
    assert compute_noisy_or_confidence({'a': 1.0, 'b': 0.2}) == pytest.approx(1.0)


def test_single_agent_transparency():
    """Single manifestation merged against empty graph preserves graph identically."""
    g_a = _make_manifestation_graph(
        'solo_agent',
        nodes=[{'id': 'fact-1', 'type': 'Fact', 'content': 'Single agent fact', 'confidence': 0.9}],
    )
    joined = semilattice_join(nx.DiGraph(), g_a)
    assert set(joined.nodes) == {'fact-1'}
    assert joined.nodes['fact-1']['confidence'] == pytest.approx(0.9)
    assert ProvenancePolynomial.coerce(joined.nodes['fact-1']['provenance']).format() == 'solo_agent'


# ============================================================================
# 3. Doyle JTMS Non-Monotonic Dependency Containment
# ============================================================================


def test_jtms_containment_explicit_multi_manifestation_contradiction():
    """Explicit contradicts edge across distinct manifestations yields conditioned JTMS claims + OpenQuestion."""
    g_a = _make_manifestation_graph(
        'agent_a',
        nodes=[{'id': 'claim-a', 'type': 'Fact', 'content': 'Always use Redis for session cache', 'confidence': 0.85}],
    )
    g_b = _make_manifestation_graph(
        'agent_b',
        nodes=[{'id': 'claim-b', 'type': 'Fact', 'content': 'Never use Redis for session cache', 'confidence': 0.9}],
    )

    joined = semilattice_join(g_a, g_b)
    joined.add_edge('claim-b', 'claim-a', type=EdgeType.CONTRADICTS.value, confidence=1.0)
    contained, dilemmas, edge_conflicts = apply_jtms_containment(joined)

    assert len(dilemmas) == 1
    assert edge_conflicts == 0
    dilemma_id = dilemmas[0]
    assert dilemma_id in contained
    assert contained.nodes[dilemma_id]['type'] == NodeType.OPEN_QUESTION.value
    assert contained.nodes[dilemma_id]['jtms_dilemma'] is True
    assert 'Awaiting Empirical Resolution' in contained.nodes[dilemma_id]['content']

    # Neither claim is clobbered or archived; both become conditioned with symmetric (IN, OUT) lists
    assert contained.nodes['claim-a']['status'] == 'conditioned'
    assert contained.nodes['claim-b']['status'] == 'conditioned'
    j_a = contained.nodes['claim-a']['jtms_justifications']
    j_b = contained.nodes['claim-b']['jtms_justifications']
    assert any(j['assertion_id'] == 'claim-a' and 'agent_a' in j['in_list'] and 'agent_b' in j['out_list'] for j in j_a)
    assert any(j['assertion_id'] == 'claim-b' and 'agent_b' in j['in_list'] and 'agent_a' in j['out_list'] for j in j_b)


def test_jtms_containment_implicit_semantic_contradiction():
    """Semantic contradictions across distinct manifestations trigger JTMS containment even without explicit edges."""
    g_a = _make_manifestation_graph(
        'agent_a',
        nodes=[
            {'id': 'n-a', 'type': 'Fact', 'content': 'Always enable WAL mode for SQLite sessions', 'confidence': 0.8}
        ],
    )
    g_b = _make_manifestation_graph(
        'agent_b',
        nodes=[
            {'id': 'n-b', 'type': 'Fact', 'content': 'Never enable WAL mode for SQLite sessions', 'confidence': 0.8}
        ],
    )

    joined = semilattice_join(g_a, g_b)
    contained, dilemmas, _ = apply_jtms_containment(joined)

    assert len(dilemmas) == 1
    assert contained.nodes['n-a']['status'] == 'conditioned'
    assert contained.nodes['n-b']['status'] == 'conditioned'
    assert contained.has_edge('n-a', 'n-b')
    assert contained.edges['n-a', 'n-b']['type'] == EdgeType.COMPETES_WITH.value


def test_jtms_containment_conflicting_edges():
    """Conflicting relation types on the same (u, v) edge spawn a deterministic edge dilemma OpenQuestion."""
    g_a = _make_manifestation_graph(
        'agent_a',
        nodes=[
            {'id': 'svc-a', 'type': 'Concept', 'content': 'Auth service'},
            {'id': 'svc-b', 'type': 'Concept', 'content': 'Token store'},
        ],
        edges=[{'source': 'svc-a', 'target': 'svc-b', 'type': 'depends_on'}],
    )
    g_b = _make_manifestation_graph(
        'agent_b',
        nodes=[
            {'id': 'svc-a', 'type': 'Concept', 'content': 'Auth service'},
            {'id': 'svc-b', 'type': 'Concept', 'content': 'Token store'},
        ],
        edges=[{'source': 'svc-a', 'target': 'svc-b', 'type': 'contradicts'}],
    )

    joined = semilattice_join(g_a, g_b)
    contained, dilemmas, edge_conflicts = apply_jtms_containment(joined)

    assert edge_conflicts == 1
    assert len(dilemmas) == 1
    dilemma_node = contained.nodes[dilemmas[0]]
    assert dilemma_node['type'] == NodeType.OPEN_QUESTION.value
    assert dilemma_node['jtms_dilemma'] is True
    assert len(dilemma_node['jtms_justifications']) == 2


def test_tms_engine_preserves_multi_manifestation_contradictions_and_legacy_lww():
    """TruthMaintenanceEngine uses JTMS for multi-manifestation conflicts and LWW for legacy graphs."""
    # Multi-manifestation graph -> JTMS containment
    g_multi = semilattice_join(
        _make_manifestation_graph('alpha', [{'id': 'c1', 'type': 'Fact', 'content': 'Use gRPC'}]),
        _make_manifestation_graph('beta', [{'id': 'c2', 'type': 'Fact', 'content': 'Use REST'}]),
    )
    g_multi.add_edge('c2', 'c1', type=EdgeType.CONTRADICTS.value, confidence=1.0)
    res_multi, _ = TruthMaintenanceEngine().run(g_multi, {})
    assert res_multi.nodes['c1']['status'] == 'conditioned'
    assert res_multi.nodes['c2']['status'] == 'conditioned'
    assert any(res_multi.nodes[n].get('jtms_dilemma') for n in res_multi.nodes)

    # Legacy single-agent unprovenanced graph -> backwards-compatible timestamp LWW
    g_legacy = nx.DiGraph()
    g_legacy.add_node('old', type='Fact', content='Old fact', status='active', created_at='2025-01-01T00:00:00')
    g_legacy.add_node('new', type='Fact', content='New fact', status='active', created_at='2026-01-01T00:00:00')
    g_legacy.add_edge('new', 'old', type='contradicts')
    res_legacy, _ = TruthMaintenanceEngine().run(g_legacy, {})
    assert res_legacy.nodes['old']['status'] == 'superseded'
    assert res_legacy.nodes['new']['status'] == 'active'


# ============================================================================
# 4. Apophatic Boundary Preservation & Absorbing Zero Annihilator
# ============================================================================


def test_apophatic_refutation_absorbing_zero_cascade_and_historical_provenance():
    """0 ⊗ P = 0 collapses target and downstream depends_on/refines while preserving historical provenance."""
    g = semilattice_join(
        _make_manifestation_graph(
            'agent_a',
            nodes=[
                {'id': 'premise', 'type': 'Fact', 'content': 'OAuth token lasts 24h', 'confidence': 0.9},
                {'id': 'derived-1', 'type': 'Insight', 'content': 'Cache token for 12h', 'confidence': 0.85},
                {'id': 'derived-2', 'type': 'Concept', 'content': 'Skip refresh loop', 'confidence': 0.8},
                {
                    'id': 'pinned-invariant',
                    'type': 'Constraint',
                    'content': 'Never log raw tokens',
                    'pinned': True,
                    'confidence': 1.0,
                },
            ],
            edges=[
                {'source': 'derived-1', 'target': 'premise', 'type': 'depends_on'},
                {'source': 'derived-2', 'target': 'derived-1', 'type': 'refines'},
                {'source': 'pinned-invariant', 'target': 'premise', 'type': 'depends_on'},
            ],
        ),
        _make_manifestation_graph(
            'agent_b',
            nodes=[{'id': 'premise', 'type': 'Fact', 'content': 'OAuth token lasts 24h', 'confidence': 0.8}],
        ),
    )

    hull_id = apply_apophatic_refutation(g, 'premise', refuting_agent='agent_c', reason='Tokens expire in 15m')

    # Target annihilated to 0, historical provenance preserved
    assert ProvenancePolynomial.coerce(g.nodes['premise']['provenance']).is_zero()
    assert ProvenancePolynomial.coerce(g.nodes['premise']['historical_provenance']).format() == 'agent_a ⊕ agent_b'
    assert g.nodes['premise']['status'] == 'refuted'
    assert g.nodes['premise']['confidence'] == pytest.approx(0.0)
    assert g.nodes['premise']['annihilated'] is True

    # Downstream depends_on and refines cascaded to 0, historical provenance preserved
    for dep in ('derived-1', 'derived-2'):
        assert ProvenancePolynomial.coerce(g.nodes[dep]['provenance']).is_zero()
        assert ProvenancePolynomial.coerce(g.nodes[dep]['historical_provenance']).format() == 'agent_a'
        assert g.nodes[dep]['status'] == 'refuted'
        assert g.nodes[dep]['confidence'] == pytest.approx(0.0)

    # Pinned Constraint invariant is NOT annihilated
    assert g.nodes['pinned-invariant']['status'] == 'active'
    assert g.nodes['pinned-invariant']['confidence'] == pytest.approx(1.0)

    # Permanent ApophaticBoundary hull node anchored with decay_rate = 0.0
    assert hull_id in g
    assert g.nodes[hull_id]['type'] == NodeType.APOPHATIC_BOUNDARY.value
    assert g.nodes[hull_id]['decay_rate'] == pytest.approx(0.0)
    assert g.nodes[hull_id]['pinned'] is True
    assert is_apophatic_node(g, hull_id) is True
    assert g.edges[hull_id, 'premise']['type'] == EdgeType.REFUTES.value

    # Mermaid renders ApophaticBoundary with double-bracket stadium syntax
    mermaid = format_graph_as_mermaid(g)
    assert '[[' in mermaid


def test_hebbian_decayer_zero_decay_immunity_for_apophatic_boundaries():
    """HebbianGraphDecayer never decays or prunes Constraint, ApophaticBoundary, or refutes-origin nodes."""
    ancient = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    g = nx.DiGraph()
    g.add_node(
        'ephemeral',
        type='Fact',
        content='Old volatile fact',
        confidence=0.25,
        updated_at=ancient,
        retrieval_count=0,
        status='active',
    )
    g.add_node(
        'anchor',
        type='Concept',
        content='Connected anchor so ephemeral stays in graph for inspection',
        confidence=0.9,
        pinned=True,
        status='active',
    )
    g.add_edge('ephemeral', 'anchor', type='depends_on')
    g.add_node(
        'boundary-1',
        type=NodeType.APOPHATIC_BOUNDARY.value,
        content='Never mutate .tur directly',
        confidence=0.95,
        updated_at=ancient,
        retrieval_count=0,
        status='active',
    )
    g.add_node(
        'constraint-1',
        type=NodeType.CONSTRAINT.value,
        content='Do not expose secrets',
        confidence=0.9,
        updated_at=ancient,
        retrieval_count=0,
        status='active',
    )
    g.add_node(
        'refuter-1',
        type='Fact',
        content='Empirical counterexample',
        confidence=0.85,
        updated_at=ancient,
        retrieval_count=0,
        status='active',
    )
    g.add_node('bad-premise', type='Fact', content='Bad premise', confidence=0.0, status='refuted')
    g.add_edge('refuter-1', 'bad-premise', type=EdgeType.REFUTES.value)

    enforce_apophatic_boundaries(g)
    decayed, _ = HebbianGraphDecayer().run(g, {})

    # Ephemeral node decays and gets archived
    assert decayed.nodes['ephemeral']['status'] == 'archived'
    assert decayed.nodes['ephemeral']['confidence'] < 0.2

    # All apophatic boundaries retain exact confidence and decay_rate == 0.0
    for bid, expected_conf in (('boundary-1', 0.95), ('constraint-1', 0.9), ('refuter-1', 0.85)):
        assert decayed.nodes[bid]['status'] == 'active'
        assert decayed.nodes[bid]['confidence'] == pytest.approx(expected_conf)
        assert decayed.nodes[bid]['decay_rate'] == pytest.approx(0.0)


# ============================================================================
# 5. Atomic YAML & OKF Lossless Round-Trip
# ============================================================================


def test_save_and_load_cognitive_map_yaml_and_okf_roundtrip(consensus_workspace):
    """Verify knowledge_graph.yaml is yaml.safe_load compatible and OKF preserves all EP-0122 attributes."""
    _, persona_dir, _ = consensus_workspace

    g_a = _make_manifestation_graph(
        'agent_a',
        nodes=[
            {'id': 'shared-concept', 'type': 'Concept', 'content': 'Algebraic consensus', 'confidence': 0.8},
            {'id': 'claim-1', 'type': 'Fact', 'content': 'Always prefer WAL', 'confidence': 0.85},
            {'id': 'refute-me', 'type': 'Fact', 'content': 'Bad hypothesis', 'confidence': 0.9},
        ],
        edges=[{'source': 'shared-concept', 'target': 'claim-1', 'type': 'depends_on', 'confidence': 0.8}],
    )
    g_b = _make_manifestation_graph(
        'agent_b',
        nodes=[
            {'id': 'shared-concept', 'type': 'Concept', 'content': 'Algebraic consensus', 'confidence': 0.7},
            {'id': 'claim-2', 'type': 'Fact', 'content': 'Never prefer WAL', 'confidence': 0.85},
            {'id': 'claim-1', 'type': 'Fact', 'content': 'Always prefer WAL', 'confidence': 0.85},
        ],
        edges=[
            {'source': 'shared-concept', 'target': 'claim-1', 'type': 'refines', 'confidence': 0.75},
        ],
    )

    merged = semilattice_join(g_a, g_b)
    merged.add_edge('claim-2', 'claim-1', type=EdgeType.CONTRADICTS.value, confidence=1.0)
    merged, dilemmas, _ = apply_jtms_containment(merged)
    hull_id = apply_apophatic_refutation(merged, 'refute-me', refuting_agent='agent_b')
    save_cognitive_map(merged, persona_dir)

    # 1. Verify raw YAML has no unsafe Python tags
    kg_path = persona_dir / 'knowledge_graph.yaml'
    raw_yaml = kg_path.read_text(encoding='utf-8')
    assert '!!python' not in raw_yaml
    parsed = yaml.safe_load(raw_yaml)
    assert isinstance(parsed, dict)

    # 2. Verify load_cognitive_map and load_l2_graph_from_okf both preserve full metadata
    for restored in (load_cognitive_map(persona_dir), load_l2_graph_from_okf(persona_dir)):
        assert restored is not None
        assert ProvenancePolynomial.coerce(restored.nodes['shared-concept']['provenance']).format() == (
            'agent_a ⊕ agent_b'
        )
        assert restored.nodes['shared-concept']['confidence'] == pytest.approx(0.94, abs=1e-6)
        assert restored.nodes['claim-1']['status'] == 'conditioned'
        assert len(restored.nodes['claim-1']['jtms_justifications']) >= 1
        assert restored.nodes['refute-me']['status'] == 'refuted'
        assert ProvenancePolynomial.coerce(restored.nodes['refute-me']['historical_provenance']).format() == 'agent_a'
        assert restored.nodes[hull_id]['decay_rate'] == pytest.approx(0.0)
        for did in dilemmas:
            assert did in restored
            assert restored.nodes[did]['jtms_dilemma'] is True
        edge_data = restored.edges['shared-concept', 'claim-1']
        assert edge_data.get('conflict') is True
        assert len(edge_data.get('jtms_branches', [])) == 2


# ============================================================================
# 6. End-to-End Meditation Sync via session.tired_logic
# ============================================================================


def test_meditation_sync_e2e_via_tired_logic(consensus_workspace):
    """Multi-manifestation tired_logic stages payloads and runs Meditation Sync on consensus sleep."""
    _, persona_dir, _ = consensus_workspace
    session_id = 'sess_meditation_e2e'

    session.start_session_logic(session_id, agent_id='agent_alpha', harness_conversation_id='conv_a')
    session.register_agent_logic(session_id, harness='antigravity', agent_id='agent_beta')

    payload_alpha = json.dumps(
        {
            'nodes': [
                {'id': 'shared-rule', 'type': 'Fact', 'content': 'Use filelock for state writes', 'confidence': 0.8},
                {'id': 'minority-a', 'type': 'Insight', 'content': 'Prefetch index on wake', 'confidence': 0.7},
                {'id': 'cache-a', 'type': 'Fact', 'content': 'Always cache embeddings in RAM', 'confidence': 0.85},
            ],
            'edges': [],
        }
    )
    payload_beta = json.dumps(
        {
            'nodes': [
                {'id': 'shared-rule', 'type': 'Fact', 'content': 'Use filelock for state writes', 'confidence': 0.75},
                {
                    'id': 'bound-no-direct-write',
                    'type': 'ApophaticBoundary',
                    'content': 'Never edit .tur files directly',
                    'confidence': 1.0,
                },
                {'id': 'cache-b', 'type': 'Fact', 'content': 'Never cache embeddings in RAM', 'confidence': 0.85},
            ],
            'edges': [],
        }
    )

    # First agent becomes tired -> awaits sibling manifestation in standby mode
    res1 = session.tired_logic(session_id, 'agent_alpha', staged_payload=payload_alpha)
    assert 'Standby mode active' in res1

    # Second agent becomes tired -> consensus sleep reached, Meditation Sync executes
    res2 = session.tired_logic(session_id, 'agent_beta', staged_payload=payload_beta)
    assert 'Consensus sleep reached' in res2
    assert '1 JTMS dilemma(s) flagged for empirical resolution' in res2

    # Verify merged L2 Cognitive Map
    graph = load_cognitive_map(persona_dir)
    assert graph is not None
    assert 'shared-rule' in graph
    assert ProvenancePolynomial.coerce(graph.nodes['shared-rule']['provenance']).format() == (
        'agent_alpha ⊕ agent_beta'
    )
    # Noisy-OR: 1 - (1 - 0.8)(1 - 0.75) = 0.95
    assert graph.nodes['shared-rule']['confidence'] == pytest.approx(0.95, abs=1e-6)
    assert 'minority-a' in graph
    assert graph.nodes['bound-no-direct-write']['decay_rate'] == pytest.approx(0.0)
    assert graph.nodes['cache-a']['status'] == 'conditioned'
    assert graph.nodes['cache-b']['status'] == 'conditioned'
    assert any(graph.nodes[n].get('jtms_dilemma') for n in graph.nodes)

    # Verify staged_memories table was cleared after consolidation
    conn = session.get_db_connection(session_id)
    try:
        remaining = conn.execute('SELECT COUNT(*) FROM staged_memories').fetchone()[0]
        assert remaining == 0
    finally:
        conn.close()


def test_run_meditation_sync_with_memory_list_payloads(consensus_workspace):
    """Verify staged memory list payloads merge identical content under deterministic content-hash node IDs."""
    _, persona_dir, _ = consensus_workspace
    mem_a = json.dumps({'memories': [{'type': 'fact', 'content': 'Merkle seals protect L1 files', 'confidence': 0.8}]})
    mem_b = json.dumps({'memories': [{'type': 'fact', 'content': 'Merkle seals protect L1 files', 'confidence': 0.6}]})

    graph, report = run_meditation_sync(persona_dir, [('agent_1', mem_a), ('agent_2', mem_b)])
    assert report.manifestations == ['agent_1', 'agent_2']
    assert report.nodes_joined == 1
    node_id = next(iter(graph.nodes))
    assert ProvenancePolynomial.coerce(graph.nodes[node_id]['provenance']).format() == 'agent_1 ⊕ agent_2'
    assert graph.nodes[node_id]['confidence'] == pytest.approx(0.92, abs=1e-6)


# ============================================================================
# 7. Compiler Rendering of Provenance & JTMS Dilemmas
# ============================================================================


def test_compile_persona_renders_provenance_dilemmas_and_excludes_refuted():
    """Compiler surfaces provenance polynomials and JTMS dilemma directives while hiding refuted nodes."""
    persona = Persona(name='Ariel', aleph='Clarity', principles=[], protocols=[], speech_modulations=[])
    user = UserProfile(name='Eran', role='Architect', domain_expertise=[], core_values=[])

    kg_data = {
        'directed': True,
        'multigraph': False,
        'graph': {},
        'nodes': [
            {
                'id': 'verified-fact',
                'type': 'Fact',
                'content': 'WAL mode prevents lock timeouts.',
                'status': 'active',
                'confidence': 0.94,
                'provenance': ProvenancePolynomial.from_variable('alpha')
                .join(ProvenancePolynomial.from_variable('beta'))
                .to_dict(),
            },
            {
                'id': 'dilemma-cache',
                'type': 'OpenQuestion',
                'content': 'Contradiction between cache-a and cache-b (Awaiting Empirical Resolution)',
                'status': 'active',
                'confidence': 1.0,
                'jtms_dilemma': True,
                'jtms_justifications': [
                    {'assertion_id': 'cache-a', 'in_list': ['alpha'], 'out_list': ['beta'], 'status': 'CONDITIONED'},
                    {'assertion_id': 'cache-b', 'in_list': ['beta'], 'out_list': ['alpha'], 'status': 'CONDITIONED'},
                ],
            },
            {
                'id': 'cache-a',
                'type': 'Fact',
                'content': 'Always cache in RAM',
                'status': 'conditioned',
                'confidence': 0.8,
                'provenance': ProvenancePolynomial.from_variable('alpha').to_dict(),
            },
            {
                'id': 'refuted-myth',
                'type': 'Fact',
                'content': 'Tokens never expire.',
                'status': 'refuted',
                'confidence': 0.9,
            },
        ],
        'links': [],
    }
    state = SessionState(persona=persona, user=user, memories=[], knowledge_graph=kg_data)

    prompt = compile_persona(state)
    assert '[Provenance: alpha ⊕ beta]' in prompt
    assert '[CONDITIONED]' in prompt
    assert 'JTMS Dilemma (Awaiting Empirical Resolution)' in prompt
    assert 'Branch `cache-a`' in prompt
    assert 'refuted-myth' not in prompt

    # Budgeted wake also excludes refuted nodes and prioritizes dilemma nodes
    budgeted = compile_persona(state, token_budget=2000)
    assert 'dilemma-cache' in budgeted
    assert 'refuted-myth' not in budgeted


# ============================================================================
# 8. CLI & MCP Provenance Inspection and Tired Staging
# ============================================================================


def test_cli_and_mcp_inspect_provenance(consensus_workspace):
    """Verify tur inspect-provenance, tur memory provenance --json, and MCP inspect_provenance()."""
    _, persona_dir, _ = consensus_workspace

    g = semilattice_join(
        _make_manifestation_graph(
            'agent_a',
            nodes=[{'id': 'concept-42', 'type': 'Concept', 'content': 'Semiring join law', 'confidence': 0.8}],
        ),
        _make_manifestation_graph(
            'agent_b',
            nodes=[{'id': 'concept-42', 'type': 'Concept', 'content': 'Semiring join law', 'confidence': 0.5}],
        ),
    )
    save_cognitive_map(g, persona_dir)

    # Direct Python inspector
    info = inspect_node_provenance(persona_dir, 'concept-42')
    assert info['provenance'] == 'agent_a ⊕ agent_b'
    assert info['confidence'] == pytest.approx(0.9, abs=1e-6)
    assert info['manifestations'] == ['agent_a', 'agent_b']

    # CLI: tur inspect-provenance <id> (rich table)
    res_rich = runner.invoke(cli_app, ['inspect-provenance', 'concept-42'])
    assert res_rich.exit_code == 0, res_rich.output
    assert 'concept-42' in res_rich.output
    assert 'agent_a ⊕ agent_b' in res_rich.output

    # CLI: tur memory provenance <prefix> --json
    res_json = runner.invoke(cli_app, ['memory', 'provenance', 'concept-4', '--json'])
    assert res_json.exit_code == 0, res_json.output
    parsed = json.loads(res_json.output)
    assert parsed['node_id'] == 'concept-42'
    assert parsed['provenance'] == 'agent_a ⊕ agent_b'

    # MCP: inspect_provenance()
    mcp_res = mcp_server.inspect_provenance('concept-42')
    assert mcp_res['node_id'] == 'concept-42'
    assert mcp_res['provenance'] == 'agent_a ⊕ agent_b'
    assert mcp_res['confidence'] == pytest.approx(0.9, abs=1e-6)

    # MCP: missing node returns structured error dict
    mcp_err = mcp_server.inspect_provenance('nonexistent-node')
    assert 'error' in mcp_err


def test_cli_and_mcp_tired_with_staged_payload(consensus_workspace, monkeypatch: pytest.MonkeyPatch):
    """Verify CLI tur tired --staged-payload and MCP tired(staged_payload=...) trigger Meditation Sync."""
    _, _, _ = consensus_workspace
    session_id = 'sess_cli_mcp_tired'

    session.start_session_logic(session_id, agent_id='cli_agent', harness_conversation_id='c1')
    session.register_agent_logic(session_id, harness='mcp', agent_id='mcp_agent')

    cli_payload = json.dumps(
        {
            'nodes': [{'id': 'sync-node', 'type': 'Fact', 'content': 'Synced via CLI+MCP', 'confidence': 0.8}],
            'edges': [],
        }
    )
    mcp_payload = json.dumps(
        {
            'nodes': [{'id': 'sync-node', 'type': 'Fact', 'content': 'Synced via CLI+MCP', 'confidence': 0.5}],
            'edges': [],
        }
    )

    cli_res = runner.invoke(
        cli_app,
        ['tired', '--agent-id', 'cli_agent', '--session-id', session_id, '--staged-payload', cli_payload],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert 'Standby mode active' in cli_res.output

    # Simulate switching to a separate manifestation process
    monkeypatch.delenv('TUR_AGENT_ID', raising=False)
    mcp_server._active_session_id = session_id
    mcp_res = mcp_server.tired(agent_id='mcp_agent', staged_payload=mcp_payload)
    assert 'Consensus sleep reached' in mcp_res

    info = mcp_server.inspect_provenance('sync-node')
    assert info['provenance'] == 'cli_agent ⊕ mcp_agent'
    assert info['confidence'] == pytest.approx(0.9, abs=1e-6)


def test_semilattice_join_commutative_on_embeddings_and_justifications():
    """F-14: semilattice_join is commutative for equal embedding_model vectors and justification content."""
    g_a = nx.DiGraph()
    g_a.add_node(
        'concept-x',
        type='Fact',
        content='Shared concept',
        status='active',
        confidence=0.8,
        embedding_model='bge-small',
        embedding_vector=[0.9, 0.1],
        jtms_justifications=[
            {
                'assertion_id': 'concept-x',
                'context': 'agent_a',
                'in_list': ['p1'],
                'out_list': ['p2'],
                'status': 'CONDITIONED',
                'content': 'Branch text alpha',
            }
        ],
    )

    g_b = nx.DiGraph()
    g_b.add_node(
        'concept-x',
        type='Fact',
        content='Shared concept',
        status='active',
        confidence=0.8,
        embedding_model='bge-small',
        embedding_vector=[0.2, 0.8],
        jtms_justifications=[
            {
                'assertion_id': 'concept-x',
                'context': 'agent_a',
                'in_list': ['p1'],
                'out_list': ['p2'],
                'status': 'CONDITIONED',
                'content': 'Branch text beta',
            }
        ],
    )

    ab = semilattice_join(g_a, g_b)
    ba = semilattice_join(g_b, g_a)

    assert ab.nodes['concept-x']['embedding_vector'] == ba.nodes['concept-x']['embedding_vector']
    assert ab.nodes['concept-x']['embedding_vector'] == [0.2, 0.8]
    assert ab.nodes['concept-x']['jtms_justifications'] == ba.nodes['concept-x']['jtms_justifications']
    assert len(ab.nodes['concept-x']['jtms_justifications']) == 2


def test_enforce_apophatic_boundaries_order_independent():
    """F-14: Refutation chains produce identical annihilation regardless of node/edge naming order."""
    # Chain: root --refutes--> mid --refutes--> leaf (compare two relabelings that reverse sorted edge order)
    g1 = nx.DiGraph()
    g1.add_node('a-root', type='Fact', content='Root', status='active', confidence=1.0, provenance={'a': 1})
    g1.add_node('b-mid', type='Fact', content='Mid', status='active', confidence=1.0, provenance={'b': 1})
    g1.add_node('c-leaf', type='Fact', content='Leaf', status='active', confidence=1.0, provenance={'c': 1})
    g1.add_edge('a-root', 'b-mid', type='refutes')
    g1.add_edge('b-mid', 'c-leaf', type='refutes')

    g2 = nx.DiGraph()
    g2.add_node('z-root', type='Fact', content='Root', status='active', confidence=1.0, provenance={'a': 1})
    g2.add_node('b-mid', type='Fact', content='Mid', status='active', confidence=1.0, provenance={'b': 1})
    g2.add_node('a-leaf', type='Fact', content='Leaf', status='active', confidence=1.0, provenance={'c': 1})
    g2.add_edge('z-root', 'b-mid', type='refutes')
    g2.add_edge('b-mid', 'a-leaf', type='refutes')

    _, ann1 = enforce_apophatic_boundaries(g1)
    _, ann2 = enforce_apophatic_boundaries(g2)

    assert set(ann1) == {'b-mid', 'c-leaf'}
    assert set(ann2) == {'b-mid', 'a-leaf'}
    assert g1.nodes['c-leaf']['status'] == g2.nodes['a-leaf']['status'] == 'refuted'
