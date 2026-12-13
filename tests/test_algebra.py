"""Tests for EP-0139: Tensor-Algebraic Provenance and Simplicial Homology via AlgebraX."""

import networkx as nx
import pytest

from tur.algebra.homology import CognitiveHomology, betti_from_graph
from tur.algebra.tensors import ProvenanceTensor

# ---------------------------------------------------------------------------
# ProvenanceTensor tests
# ---------------------------------------------------------------------------

def test_provenance_tensor_add_and_get():
    tensor = ProvenanceTensor()
    tensor.add('alice', 'knows', 'bob', {('x',): 1})
    assert tensor.has('alice', 'knows', 'bob')
    assert tensor.get('alice', 'knows', 'bob') == {('x',): 1}
    assert not tensor.has('alice', 'knows', 'carol')
    assert tensor.get('alice', 'knows', 'carol') is None


def test_provenance_tensor_accumulate_same_key():
    tensor = ProvenanceTensor()
    tensor.add('alice', 'knows', 'bob', {('x',): 1})
    tensor.add('alice', 'knows', 'bob', {('y',): 1})
    # Both x and y should be present (disjunctive merge via semiring add)
    val = tensor.get('alice', 'knows', 'bob')
    assert val == {('x',): 1, ('y',): 1}


def test_provenance_tensor_contract():
    tensor = ProvenanceTensor()
    # A --knows--> B --knows--> C  (2-hop path)
    tensor.add('A', 'knows', 'B', {('p1',): 1})
    tensor.add('B', 'knows', 'C', {('p2',): 1})
    # A --knows--> D --knows--> C  (another 2-hop path)
    tensor.add('A', 'knows', 'D', {('p3',): 1})
    tensor.add('D', 'knows', 'C', {('p4',): 1})

    result = tensor.contract('knows', 'knows')
    # Should have (A, C) with merged provenance from both paths
    assert ('A', 'C') in result
    merged = result[('A', 'C')]
    # Both paths contribute to the merged provenance
    assert len(merged) == 2


def test_provenance_tensor_contract_with_intermediate():
    tensor = ProvenanceTensor()
    tensor.add('A', 'knows', 'B', {('p1',): 1})
    tensor.add('B', 'knows', 'C', {('p2',): 1})
    tensor.add('A', 'knows', 'D', {('p3',): 1})
    tensor.add('D', 'knows', 'C', {('p4',): 1})

    # Only contract through B: A->B->C
    result = tensor.contract('knows', 'knows', intermediate='B')
    assert ('A', 'C') in result

    # Only contract through D: A->D->C
    result_d = tensor.contract('knows', 'knows', intermediate='D')
    assert ('A', 'C') in result_d


def test_provenance_tensor_empty_contract():
    tensor = ProvenanceTensor()
    result = tensor.contract('knows', 'knows')
    assert result == {}


def test_provenance_tensor_len_and_iter():
    tensor = ProvenanceTensor()
    assert len(tensor) == 0

    tensor.add('a', 'r', 'b', {('x',): 1})
    tensor.add('c', 'r', 'd', {('y',): 1})
    assert len(tensor) == 2

    keys = list(tensor.keys())
    assert ('a', 'r', 'b') in keys
    assert ('c', 'r', 'd') in keys

    values = list(tensor.values())
    assert {('x',): 1} in values
    assert {('y',): 1} in values


def test_provenance_tensor_clear():
    tensor = ProvenanceTensor()
    tensor.add('a', 'r', 'b', {('x',): 1})
    assert len(tensor) == 1
    tensor.clear()
    assert len(tensor) == 0
    assert not tensor.has('a', 'r', 'b')


# ---------------------------------------------------------------------------
# CognitiveHomology / betti_from_graph tests
# ---------------------------------------------------------------------------

def test_betti_from_graph_empty():
    g = nx.DiGraph()
    betti = betti_from_graph(g)
    assert betti == {0: 0, 1: 0, 2: 0}


def test_betti_from_graph_single_node():
    g = nx.DiGraph()
    g.add_node('A')
    betti = betti_from_graph(g)
    assert betti[0] == 1  # one component
    assert betti[1] == 0  # no cycles
    assert betti[2] == 0  # no voids


def test_betti_from_graph_cycle():
    """A -> B -> C -> A forms a 1-cycle, so beta1 = 1."""
    g = nx.DiGraph()
    g.add_edges_from([('A', 'B'), ('B', 'C'), ('C', 'A')])
    betti = betti_from_graph(g)
    assert betti[0] == 1  # one connected component
    assert betti[1] == 1  # one cycle
    assert betti[2] == 0


def test_betti_from_graph_disconnected():
    """Two disconnected components => beta0 = 2."""
    g = nx.DiGraph()
    g.add_edge('A', 'B')
    g.add_edge('C', 'D')
    betti = betti_from_graph(g)
    assert betti[0] == 2
    assert betti[1] == 0


def test_betti_from_graph_triangle_edges():
    """Three nodes with all edges but not filled as 2-simplex => beta1 = 1."""
    g = nx.DiGraph()
    g.add_edges_from([('A', 'B'), ('B', 'C'), ('C', 'A')])
    betti = betti_from_graph(g)
    assert betti[0] == 1  # one connected component
    assert betti[1] == 1  # the cycle A->B->C->A survives (no 2-simplex fills it)
    assert betti[2] == 0


def test_cognitive_homology_properties():
    g = nx.DiGraph()
    g.add_edges_from([('A', 'B'), ('B', 'C'), ('C', 'A')])
    ch = CognitiveHomology(g)
    assert ch.beta_0 == 1
    assert ch.beta_1 == 1
    assert ch.beta_2 == 0


def test_cognitive_homology_diagnostic_summary():
    # Coherent graph (single component, no cycles)
    g = nx.DiGraph()
    g.add_edge('A', 'B')
    ch = CognitiveHomology(g)
    summary = ch.diagnostic_summary()
    assert 'diagnostics' in summary
    assert summary['betti_0'] == 1
    assert summary['betti_1'] == 0
    assert summary['betti_2'] == 0
    assert not summary['knowledge_silos']
    assert not summary['circular_reasoning']
    assert not summary['epistemic_voids']

    # Cyclic graph
    g2 = nx.DiGraph()
    g2.add_edges_from([('A', 'B'), ('B', 'C'), ('C', 'A')])
    ch2 = CognitiveHomology(g2)
    summary2 = ch2.diagnostic_summary()
    assert summary2['circular_reasoning']
    assert 'Circular reasoning loops' in ' '.join(summary2['diagnostics'])


def test_cognitive_homology_force_recompute():
    g = nx.DiGraph()
    g.add_edge('A', 'B')
    ch = CognitiveHomology(g)
    first = ch.compute_betti_numbers()
    g.add_edges_from([('B', 'C'), ('C', 'A')])  # now a cycle A->B->C->A
    # Without force, should return cached result
    assert ch.compute_betti_numbers() == first
    # With force, should recompute
    assert ch.compute_betti_numbers(force=True)[1] == 1


# ---------------------------------------------------------------------------
# Integration: metrics with Betti numbers
# ---------------------------------------------------------------------------

def test_metrics_report_has_betti_fields():
    from tur.metrics import MetricsReport

    report = MetricsReport(
        persona_id='p-1',
        persona_name='Test',
        num_principles=1,
        constraint_dimensionality=1.0,
        rating_class='Human (Manageable)',
        static_token_cost=100,
        char_count=400,
        information_density=0.5,
    )
    assert report.betti_0 == 0
    assert report.betti_1 == 0
    assert report.betti_2 == 0
    d = report.to_dict()
    assert d['betti_0'] == 0
    assert d['betti_1'] == 0
    assert d['betti_2'] == 0
    assert 'class' in d  # backwards compat
