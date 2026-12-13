"""
EP-0139: Tensor-Algebraic Provenance and Simplicial Homology via AlgebraX.

This package provides:

* ``ProvenanceTensor`` (:mod:`tur.algebra.tensors`) -- a 3-dimensional sparse
  provenance tensor (SourceNode x RelationType x TargetNode -> ProvenancePolynomial)
  built on AlgebraX's ``AlgebraicTrie`` for multi-hop deductive derivation via
  tensor contraction over commutative provenance semirings (N[X]).

* ``CognitiveHomology`` (:mod:`tur.algebra.homology`) -- simplicial homology
  diagnostics over the L2 Cognitive Map, computing Betti numbers (β₀, β₁, β₂)
  to detect knowledge silos (β₀ > 1), circular reasoning loops (β₁ > 0), and
  epistemic voids (β₂ > 0).

Both modules are optional: they require the ``[algebra]`` installation extra
(``algebrax``, ``mappingtools``). The core Tur engine operates without them.
"""

from tur.algebra.homology import CognitiveHomology, betti_from_graph
from tur.algebra.tensors import ProvenanceTensor

__all__ = [
    'CognitiveHomology',
    'ProvenanceTensor',
    'betti_from_graph',
]
