"""
EP-0139: Simplicial Homology & Betti Number Diagnostics.

Computes simplicial homology over the L2 Cognitive Map clique complex to detect:

* ``β₀`` -- connected components (knowledge silos when β₀ > 1)
* ``β₁`` -- 1-dimensional cycles (circular reasoning loops A → B → C → A)
* ``β₂`` -- 2-dimensional voids (hollow shells of related facts lacking a core axiom)

Built on AlgebraX's ``SimplicialComplex`` for sparse, dependency-light homology.
"""

from __future__ import annotations

from typing import Any

import networkx as nx
from algebrax.topology import SimplicialComplex


def _is_filled_clique(graph: nx.Graph, clique: list[Any]) -> bool:
    """Return True if a clique of size >= 3 should be filled as a higher-dimensional simplex.

    For undirected graphs, every clique is filled (standard clique/flag complex).
    For directed graphs, a clique is filled when it is either fully bidirected or
    forms a transitive acyclic subgraph (directed flag simplex); directed cycles
    such as ``A -> B -> C -> A`` remain unfilled so circular reasoning loops survive
    in β₁.
    """
    if len(clique) <= 2 or not graph.is_directed():
        return True
    sub = graph.subgraph(clique)
    if nx.is_directed_acyclic_graph(sub):
        return True
    # Bidirected (symmetric) cliques represent undirected simplicial faces (e.g. octahedral shells).
    return all(graph.has_edge(u, v) and graph.has_edge(v, u) for i, u in enumerate(clique) for v in clique[i + 1 :])


def betti_from_graph(graph: nx.Graph, max_k: int = 2) -> dict[int, int]:
    """
    Compute Betti numbers from a NetworkX graph (directed or undirected).

    Builds the clique complex up to dimension ``max_k + 1`` (cliques of size up to
    ``max_k + 2``) so that β₀, β₁, ..., β_{max_k} are all faithfully computed:

    * Self-loops ``(u, u)`` are excluded from simplices to avoid degenerate simplices.
    * For undirected graphs, every clique of size ``k + 1`` becomes a ``k``-simplex.
    * For directed graphs, transitive acyclic cliques and fully bidirected cliques
      are filled as higher-dimensional simplices, while non-transitive directed cycles
      (e.g., ``A -> B -> C -> A``) remain unfilled in β₁.

    Args:
        graph: NetworkX graph or DiGraph (L2 Cognitive Map).
        max_k: Maximum homology dimension to compute (default 2).

    Returns:
        Dict mapping dimension k → Betti number βₖ for k in ``0..max_k``.
    """
    if max_k < 0:
        return {}
    if graph.number_of_nodes() == 0:
        return dict.fromkeys(range(max_k + 1), 0)

    node_list = list(graph.nodes())
    node_index = {node: i for i, node in enumerate(node_list)}

    # Build a simple undirected skeleton without self-loops
    simple = nx.Graph()
    simple.add_nodes_from(node_list)
    for u, v in graph.edges():
        if u != v:
            simple.add_edge(u, v)

    max_clique_size = max_k + 2
    simplices: set[tuple[int, ...]] = set()
    for clique in nx.enumerate_all_cliques(simple):
        if len(clique) > max_clique_size:
            break
        if _is_filled_clique(graph, clique):
            simplices.add(tuple(sorted(node_index[v] for v in clique)))

    sc = SimplicialComplex(simplices)
    raw_betti = sc.betti_numbers(max_k=max_k)
    return {k: int(raw_betti.get(k, 0)) for k in range(max_k + 1)}


class CognitiveHomology:
    """
    Computes simplicial homology diagnostics for a Tur cognitive graph.

    Wraps :func:`betti_from_graph` and provides cognitive interpretations of
    the Betti numbers for use in metrics, dreaming, and introspection.
    """

    def __init__(self, graph: nx.Graph | None = None) -> None:
        """
        Initialize with an optional NetworkX graph.

        Args:
            graph: L2 Cognitive Map as a NetworkX DiGraph (or Graph). If None,
                an empty DiGraph is used.
        """
        self._graph: nx.Graph = graph if graph is not None else nx.DiGraph()
        self._betti_cache: dict[int, dict[int, int]] = {}

    @property
    def graph(self) -> nx.Graph:
        """Return the underlying cognitive graph."""
        return self._graph

    @graph.setter
    def graph(self, value: nx.Graph) -> None:
        self._graph = value
        self._betti_cache.clear()

    def compute_betti_numbers(self, max_k: int = 2, force: bool = False) -> dict[int, int]:
        """
        Compute Betti numbers β₀..βₖ for the cognitive graph.

        Results are cached per ``max_k``; pass ``force=True`` to recompute after
        graph mutations.

        Args:
            max_k: Maximum homology dimension (default 2).
            force: Recompute even if cached.

        Returns:
            Dict mapping dimension → Betti number.
        """
        if force:
            self._betti_cache.clear()
        if max_k not in self._betti_cache:
            self._betti_cache[max_k] = betti_from_graph(self._graph, max_k=max_k)
        return dict(self._betti_cache[max_k])

    @property
    def beta_0(self) -> int:
        """Number of connected components (knowledge silos when > 1)."""
        return self.compute_betti_numbers().get(0, 0)

    @property
    def beta_1(self) -> int:
        """Number of 1D cycles in the clique complex."""
        return self.compute_betti_numbers().get(1, 0)

    @property
    def beta_2(self) -> int:
        """Number of 2D voids (epistemic knowledge voids when > 0)."""
        return self.compute_betti_numbers().get(2, 0)

    def has_directed_cycles(self) -> bool:
        """Return True if a directed graph contains any directed cycle (including self-loops)."""
        if self._graph.is_directed():
            return not nx.is_directed_acyclic_graph(self._graph)
        return self.beta_1 > 0

    def diagnostic_summary(self) -> dict[str, Any]:
        """
        Return a human-readable diagnostic summary of the cognitive topology.

        Distinguishes true directed circular reasoning cycles from undirected
        1-cycles in acyclic DAGs (such as diamond dependency structures).

        Returns:
            Dict with Betti numbers and interpretation strings.
        """
        betti = self.compute_betti_numbers()
        b0 = betti.get(0, 0)
        b1 = betti.get(1, 0)
        b2 = betti.get(2, 0)
        circular_reasoning = self.has_directed_cycles()

        diagnostics: list[str] = []
        if b0 > 1:
            diagnostics.append(f'Knowledge silos detected ({b0} disconnected components)')
        if circular_reasoning:
            cycle_label = f'{b1} cycle(s)' if b1 > 0 else 'directed cycle/self-loop'
            diagnostics.append(f'Circular reasoning loops detected ({cycle_label})')
        if b2 > 0:
            diagnostics.append(f'Epistemic voids detected ({b2} hollow shell(s))')
        if not diagnostics:
            diagnostics.append('Cognitive topology is coherent')

        return {
            'betti_0': b0,
            'betti_1': b1,
            'betti_2': b2,
            'knowledge_silos': b0 > 1,
            'circular_reasoning': circular_reasoning,
            'epistemic_voids': b2 > 0,
            'diagnostics': diagnostics,
        }
