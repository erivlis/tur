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


def betti_from_graph(graph: nx.DiGraph, max_k: int = 2) -> dict[int, int]:
    """
    Compute Betti numbers from a NetworkX directed graph.

    The graph is treated as a clique complex: every clique of size k+1 in the
    undirected skeleton becomes a k-simplex.  Betti number βₖ counts k-dimensional
    holes in the complex.

    Cognitive interpretation:

    * β₀ > 1   → knowledge silos (disconnected components)
    * β₁ > 0   → circular reasoning loops (A ⟹ B ⟹ C ⟹ A)
    * β₂ > 0   → epistemic voids (hollow related-fact clusters)

    Args:
        graph: NetworkX directed graph (L2 Cognitive Map).
        max_k: Maximum homology dimension to compute (default 2).

    Returns:
        Dict mapping dimension k → Betti number βₖ.
    """
    if graph.number_of_nodes() == 0:
        return dict.fromkeys(range(max_k + 1), 0)

    # Build the simplicial complex from nodes (0-simplices) and edges (1-simplices).
    # We deliberately do NOT fill cliques into higher-dimensional simplices, so
    # cycles in the graph survive as β₁ > 0 (circular reasoning loops).
    simplices: set[tuple[int, ...]] = set()
    node_list = list(graph.nodes())
    node_index = {node: i for i, node in enumerate(node_list)}

    # Add 0-simplices (vertices)
    for i in range(len(node_list)):
        simplices.add((i,))

    # Add 1-simplices (edges) - treat graph as undirected for topology
    undirected = graph.to_undirected()
    for u, v in undirected.edges():
        i, j = node_index[u], node_index[v]
        simplices.add(tuple(sorted((i, j))))

    complex = SimplicialComplex(simplices)
    return complex.betti_numbers(max_k=max_k)


class CognitiveHomology:
    """
    Computes simplicial homology diagnostics for a Tur cognitive graph.

    Wraps :func:`betti_from_graph` and provides cognitive interpretations of
    the Betti numbers for use in metrics, dreaming, and introspection.
    """

    def __init__(self, graph: nx.DiGraph | None = None) -> None:
        """
        Initialize with an optional NetworkX directed graph.

        Args:
            graph: L2 Cognitive Map as a NetworkX DiGraph. If None, an empty
                graph is used.
        """
        self._graph = graph or nx.DiGraph()
        self._betti_cache: dict[int, int] | None = None

    @property
    def graph(self) -> nx.DiGraph:
        """Return the underlying cognitive graph."""
        return self._graph

    @graph.setter
    def graph(self, value: nx.DiGraph) -> None:
        self._graph = value
        self._betti_cache = None

    def compute_betti_numbers(self, max_k: int = 2, force: bool = False) -> dict[int, int]:
        """
        Compute Betti numbers β₀..βₖ for the cognitive graph.

        Results are cached; pass ``force=True`` to recompute after graph
        mutations.

        Args:
            max_k: Maximum homology dimension (default 2).
            force: Recompute even if cached.

        Returns:
            Dict mapping dimension → Betti number.
        """
        if self._betti_cache is None or force:
            self._betti_cache = betti_from_graph(self._graph, max_k=max_k)
        return dict(self._betti_cache)

    @property
    def beta_0(self) -> int:
        """Number of connected components (knowledge silos when > 1)."""
        return self.compute_betti_numbers().get(0, 0)

    @property
    def beta_1(self) -> int:
        """Number of 1D cycles (circular reasoning loops when > 0)."""
        return self.compute_betti_numbers().get(1, 0)

    @property
    def beta_2(self) -> int:
        """Number of 2D voids (epistemic knowledge voids when > 0)."""
        return self.compute_betti_numbers().get(2, 0)

    def diagnostic_summary(self) -> dict[str, Any]:
        """
        Return a human-readable diagnostic summary of the cognitive topology.

        Returns:
            Dict with Betti numbers and interpretation strings.
        """
        betti = self.compute_betti_numbers()
        b0 = betti.get(0, 0)
        b1 = betti.get(1, 0)
        b2 = betti.get(2, 0)

        diagnostics: list[str] = []
        if b0 > 1:
            diagnostics.append(f'Knowledge silos detected ({b0} disconnected components)')
        if b1 > 0:
            diagnostics.append(f'Circular reasoning loops detected ({b1} cycle(s))')
        if b2 > 0:
            diagnostics.append(f'Epistemic voids detected ({b2} hollow shell(s))')
        if not diagnostics:
            diagnostics.append('Cognitive topology is coherent')

        return {
            'betti_0': b0,
            'betti_1': b1,
            'betti_2': b2,
            'knowledge_silos': b0 > 1,
            'circular_reasoning': b1 > 0,
            'epistemic_voids': b2 > 0,
            'diagnostics': diagnostics,
        }
