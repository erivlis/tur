"""
EP-0139: Tensor-Algebraic Provenance via AlgebraicTrie.

Implements a 3-dimensional sparse provenance tensor (SourceNode x RelationType x
TargetNode -> ProvenancePolynomial) built on AlgebraX's ``AlgebraicTrie``.

Multi-hop deductive derivation is evaluated as an instantaneous tensor
contraction over the commutative provenance semiring (N[X], ⊕, ⊗):

    C_{i,k} = ⨁_{j ∈ V} (A_{i,r₁,j} ⊗ A_{j,r₂,k})

This is purely additive -- the core Tur engine operates without AlgebraX.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, TypeVar

from algebrax.semiring import ProvenanceSemiring
from algebrax.trie import AlgebraicTrie

K = TypeVar('K')
V = TypeVar('V')


class ProvenanceTensor:
    """
    A 3-dimensional sparse provenance tensor indexed by
    (source_node, relation_type, target_node) → provenance polynomial.

    The tensor lives in the semiring (N[X], ⊕, ⊗) where:

    * ``⊕`` (add) merges alternative derivations disjunctively.
    * ``⊗`` (mul) chains causal derivations conjunctively.

    Multi-hop derivation is computed via ``contract()`` which performs a
    semiring-weighted tensor contraction over an intermediate node dimension.
    """

    def __init__(
        self,
        semiring: ProvenanceSemiring | None = None,
    ) -> None:
        """
        Initialize an empty provenance tensor.

        Args:
            semiring: Optional ``ProvenanceSemiring`` instance. Defaults to a
                fresh ``ProvenanceSemiring()`` if omitted.
        """
        self._semiring = semiring or ProvenanceSemiring()
        self._trie: AlgebraicTrie[tuple[str, str, str], dict] = AlgebraicTrie(
            semiring=self._semiring,
        )

    @property
    def semiring(self) -> ProvenanceSemiring:
        """Return the provenance semiring used by this tensor."""
        return self._semiring

    def add(
        self,
        source: str,
        relation: str,
        target: str,
        provenance: dict,
    ) -> None:
        """
        Add (or merge) a provenance polynomial for the edge
        ``(source, relation, target)``.

        Multiple calls with the same key are accumulated via the semiring's
        ``add`` operation (disjunctive merge of alternative derivations).

        Args:
            source: Source node identifier.
            relation: Relation/edge type identifier.
            target: Target node identifier.
            provenance: Provenance polynomial as a dict mapping exponent
                tuples to coefficients (e.g. ``{('x',): 1}`` for the variable
                ``x``, ``{(): 1}`` for the constant 1).
        """
        self._trie.add((source, relation, target), provenance)

    def get(self, source: str, relation: str, target: str) -> dict | None:
        """
        Return the provenance polynomial for ``(source, relation, target)``,
        or ``None`` if no such edge exists.
        """
        return self._trie.get((source, relation, target))

    def has(self, source: str, relation: str, target: str) -> bool:
        """Return True if ``(source, relation, target)`` has a provenance entry."""
        return self.get(source, relation, target) is not None

    def contract(
        self,
        relation_1: str,
        relation_2: str,
        intermediate: str | None = None,
    ) -> dict[tuple[str, str], dict]:
        """
        Compute a 2-hop tensor contraction:

            C_{i,k} = ⨁_{j} (A_{i,r₁,j} ⊗ A_{j,r₂,k})

        For every pair of edges ``(i, r₁, j)`` and ``(j, r₂, k)`` in the tensor,
        multiply their provenance polynomials (conjunctive causal chain) and
        merge results for the same ``(i, k)`` pair (disjunctive alternative
        derivations).

        Args:
            relation_1: First relation type (r₁).
            relation_2: Second relation type (r₂).
            intermediate: If provided, restrict contraction to paths through
                this specific intermediate node ``j``.

        Returns:
            A dict mapping ``(source, target)`` → merged provenance polynomial
            for all 2-hop paths ``source →r₁→ ? →r₂→ target``.
        """
        result: dict[tuple[str, str], dict] = {}

        # Index outgoing edges by source for relation_1
        outgoing_r1: dict[str, list[tuple[str, dict]]] = {}
        # Index incoming edges by target for relation_2
        incoming_r2: dict[str, list[tuple[str, dict]]] = {}

        for (src, rel, tgt), prov in self._trie.items():
            if rel == relation_1:
                outgoing_r1.setdefault(src, []).append((tgt, prov))
            if rel == relation_2:
                incoming_r2.setdefault(tgt, []).append((src, prov))

        # Contract: for each intermediate j that appears in both indexes
        # r1_edges: j --r1--> x  (tuples: (x, prov))
        # r2_edges: y --r2--> j  (tuples: (y, prov))
        # Composed path: y --r2--> j --r1--> x, so key = (y, x)
        for j, r1_edges in outgoing_r1.items():
            if intermediate is not None and j != intermediate:
                continue
            r2_edges = incoming_r2.get(j, [])
            if not r2_edges:
                continue
            for x, prov_jx in r1_edges:
                for y, prov_yj in r2_edges:
                    # Conjunctive chain: ⊗ the two provenance polynomials
                    chained = self._semiring.mul(prov_yj, prov_jx)
                    key = (y, x)
                    if key in result:
                        # Disjunctive merge: ⊕ existing with new
                        result[key] = self._semiring.add(result[key], chained)
                    else:
                        result[key] = chained

        return result

    def items(
        self,
    ) -> Iterable[tuple[tuple[str, str, str], dict]]:
        """Yield ``((source, relation, target), provenance)`` pairs."""
        return self._trie.items()

    def keys(self) -> Iterable[tuple[str, str, str]]:
        """Yield ``(source, relation, target)`` keys."""
        return self._trie.keys()

    def values(self) -> Iterable[dict]:
        """Yield provenance polynomial values."""
        return self._trie.values()

    def __len__(self) -> int:
        return len(self._trie)

    def __contains__(self, key: tuple[str, str, str]) -> bool:
        return key in self._trie

    def clear(self) -> None:
        """Remove all entries from the tensor."""
        self._trie.clear()
