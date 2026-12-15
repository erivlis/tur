"""Algebraic Meditation Consensus engine for multi-manifestation memory synthesis (EP-0122).

Implements:
- N[X] Provenance Semirings (disjunction ⊕, conjunction ⊗, absorbing zero 0, lattice join ⊔)
- Bounded Belief Revision CRDT Join Semilattices (associative, commutative, idempotent)
- Doyle Justification-based Truth Maintenance System (JTMS) non-monotonic branch containment
- Apophatic boundary preservation (zero-decay hull vertices and absorbing zero refutation cascade)
- Deterministic Meditation Sync orchestration and provenance inspection
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import stat
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import networkx as nx
import yaml
from pydantic import BaseModel, Field

from tur.locking import HEAVY_LOCK_TIMEOUT_SECONDS, state_lock
from tur.memory.tms import ContradictionInterceptor
from tur.models import EdgeType, Memory, MemoryScope, MemoryType, NodeType

APOPHATIC_NODE_TYPES: frozenset[str] = frozenset(
    {
        NodeType.CONSTRAINT.value,
        NodeType.APOPHATIC_BOUNDARY.value,
        NodeType.BOUNDARY_NODE.value,
    }
)

POSITIVE_EDGE_TYPES: frozenset[str] = frozenset(
    {
        EdgeType.REFINES.value,
        EdgeType.PRECEDES.value,
        EdgeType.DEPENDS_ON.value,
        EdgeType.ANALOGY_OF.value,
        EdgeType.METAPHOR_FOR.value,
        'implements',
        'supports',
        'enables',
    }
)

NEGATIVE_EDGE_TYPES: frozenset[str] = frozenset(
    {
        EdgeType.CONTRADICTS.value,
        EdgeType.COMPETES_WITH.value,
        EdgeType.SUPERSEDED_BY.value,
        EdgeType.REFUTED_BY.value,
        EdgeType.REFUTES.value,
    }
)

_NODE_TYPE_PRECEDENCE: dict[str, int] = {
    NodeType.APOPHATIC_BOUNDARY.value: 0,
    NodeType.BOUNDARY_NODE.value: 1,
    NodeType.CONSTRAINT.value: 2,
    NodeType.OPEN_QUESTION.value: 3,
    NodeType.DECISION.value: 4,
    NodeType.FACT.value: 5,
    NodeType.INSIGHT.value: 6,
    NodeType.HYPOTHESIS.value: 7,
    NodeType.DEPENDENCY.value: 8,
    NodeType.CONCEPT.value: 9,
}

_STATUS_PRECEDENCE: dict[str, int] = {
    'refuted': 0,
    'conditioned': 1,
    'active': 2,
    'superseded': 3,
    'archived': 4,
}


class ProvenancePolynomial:
    """Element of the commutative provenance semiring N[X].

    Maps each monomial (frozenset of manifestation/step indeterminates) to a positive
    integer coefficient. An empty term map denotes the absorbing zero (0), and a single
    empty frozenset with coefficient 1 denotes the multiplicative identity (1).
    """

    __slots__ = ('_terms',)

    def __init__(self, terms: dict[frozenset[str], int] | None = None) -> None:
        cleaned: dict[frozenset[str], int] = {}
        if terms:
            for monomial, coeff in terms.items():
                if not isinstance(coeff, int) or isinstance(coeff, bool):
                    raise TypeError(f'Provenance coefficient must be int, got {type(coeff).__name__}')
                if coeff < 0:
                    raise ValueError(f'Provenance coefficient in N[X] must be non-negative, got {coeff}')
                if coeff > 0:
                    norm_mono = frozenset(str(v).strip() for v in monomial if str(v).strip())
                    cleaned[norm_mono] = cleaned.get(norm_mono, 0) + coeff
        self._terms: dict[frozenset[str], int] = cleaned

    @property
    def terms(self) -> dict[frozenset[str], int]:
        """Return a shallow copy of the monomial-to-coefficient mapping."""
        return dict(self._terms)

    @classmethod
    def zero(cls) -> ProvenancePolynomial:
        """Return the additive identity and multiplicative absorbing zero (0)."""
        return cls({})

    @classmethod
    def one(cls) -> ProvenancePolynomial:
        """Return the multiplicative identity (1)."""
        return cls({frozenset(): 1})

    @classmethod
    def from_variable(cls, var_name: str, coeff: int = 1) -> ProvenancePolynomial:
        """Construct a single-variable monomial polynomial."""
        cleaned = var_name.strip()
        if not cleaned:
            return cls.zero()
        return cls({frozenset((cleaned,)): coeff})

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProvenancePolynomial:
        """Deserialize a ProvenancePolynomial from a YAML/JSON-safe dictionary."""
        raw_terms = data.get('terms')
        if isinstance(raw_terms, list):
            parsed: dict[frozenset[str], int] = {}
            for entry in raw_terms:
                if not isinstance(entry, dict):
                    continue
                raw_vars = entry.get('vars', [])
                coeff = int(entry.get('coeff', 1))
                if coeff > 0:
                    mono = frozenset(str(v).strip() for v in raw_vars if str(v).strip())
                    parsed[mono] = parsed.get(mono, 0) + coeff
            return cls(parsed)
        if isinstance(raw_terms, dict):
            parsed = {}
            for key, coeff in raw_terms.items():
                c_int = int(coeff)
                if c_int <= 0:
                    continue
                if key == '1' or not str(key).strip():
                    mono = frozenset()
                else:
                    parts = [p.strip() for p in str(key).replace('⊗', '*').split('*') if p.strip()]
                    mono = frozenset(parts)
                parsed[mono] = parsed.get(mono, 0) + c_int
            return cls(parsed)
        return cls.zero()

    @classmethod
    def _parse_string(cls, text: str) -> ProvenancePolynomial:
        stripped = text.strip()
        if not stripped or stripped == '0' or stripped.startswith('0 ('):
            return cls.zero()
        if stripped == '1':
            return cls.one()

        has_sum = '⊕' in stripped or '+' in stripped
        has_prod = '⊗' in stripped or '*' in stripped or '·' in stripped
        if not has_sum and not has_prod:
            return cls.from_variable(stripped)

        result: dict[frozenset[str], int] = {}
        raw_terms = [t.strip() for t in stripped.replace('⊕', '+').split('+') if t.strip()]
        for raw_term in raw_terms:
            coeff = 1
            body = raw_term
            # Check leading integer coefficient like "2·a", "2·(a ⊗ b)", or "2*a"
            if '·' in body:
                left, right = body.split('·', 1)
                if left.strip().isdigit():
                    coeff = int(left.strip())
                    body = right.strip()
            elif '*' in body:
                left, right = body.split('*', 1)
                if left.strip().isdigit():
                    coeff = int(left.strip())
                    body = right.strip()
            body = body.strip()
            if body.startswith('(') and body.endswith(')'):
                body = body[1:-1].strip()
            if body.isdigit():
                val = int(body)
                if val > 0:
                    result[frozenset()] = result.get(frozenset(), 0) + coeff * val
                continue
            factors = [f.strip() for f in body.replace('⊗', '*').split('*') if f.strip()]
            mono = frozenset(factors)
            if coeff > 0:
                result[mono] = result.get(mono, 0) + coeff
        return cls(result)

    @classmethod
    def coerce(cls, value: Any) -> ProvenancePolynomial:
        """Convert a ProvenancePolynomial, serialized dict, int, formatted string, or None."""
        if value is None:
            return cls.zero()
        if isinstance(value, cls):
            return value
        if isinstance(value, bool):
            return cls.one() if value else cls.zero()
        if isinstance(value, int):
            return cls({frozenset(): value}) if value > 0 else cls.zero()
        if isinstance(value, dict):
            return cls.from_dict(value)
        if isinstance(value, str):
            return cls._parse_string(value)
        if isinstance(value, Iterable):
            acc = cls.zero()
            for item in value:
                acc = acc.join(cls.coerce(item))
            return acc
        return cls.zero()

    def is_zero(self) -> bool:
        """Return True if this polynomial is the absorbing zero (0)."""
        return len(self._terms) == 0

    def is_one(self) -> bool:
        """Return True if this polynomial is the multiplicative identity (1)."""
        return len(self._terms) == 1 and self._terms.get(frozenset()) == 1

    @property
    def variables(self) -> frozenset[str]:
        """Return the set of all distinct manifestation indeterminates in this polynomial."""
        result: set[str] = set()
        for mono in self._terms:
            result.update(mono)
        return frozenset(result)

    @property
    def degree(self) -> int:
        """Return the maximum causal monomial degree (0 for zero/constant polynomials)."""
        if not self._terms:
            return 0
        return max(len(m) for m in self._terms)

    @property
    def total_support(self) -> int:
        """Return the sum of all monomial coefficients."""
        return sum(self._terms.values())

    def __add__(self, other: ProvenancePolynomial) -> ProvenancePolynomial:
        """Semiring disjunction (⊕): combines independent derivations by summing coefficients."""
        if not isinstance(other, ProvenancePolynomial):
            return NotImplemented
        result = dict(self._terms)
        for mono, coeff in other._terms.items():
            result[mono] = result.get(mono, 0) + coeff
        return ProvenancePolynomial(result)

    def __mul__(self, other: ProvenancePolynomial) -> ProvenancePolynomial:
        """Semiring conjunction (⊗): computes causal dependency products across monomials."""
        if not isinstance(other, ProvenancePolynomial):
            return NotImplemented
        if self.is_zero() or other.is_zero():
            return ProvenancePolynomial.zero()
        result: dict[frozenset[str], int] = {}
        for m1, c1 in self._terms.items():
            for m2, c2 in other._terms.items():
                combined = m1 | m2
                result[combined] = result.get(combined, 0) + (c1 * c2)
        return ProvenancePolynomial(result)

    def join(self, other: ProvenancePolynomial) -> ProvenancePolynomial:
        """CRDT lattice join (⊔): component-wise max of coefficients.

        Satisfies associativity, commutativity, and idempotence (A ⊔ A = A).
        For disjoint manifestation monomials, A ⊔ B == A ⊕ B.
        """
        if not isinstance(other, ProvenancePolynomial):
            raise TypeError(f'Cannot join ProvenancePolynomial with {type(other).__name__}')
        result = dict(self._terms)
        for mono, coeff in other._terms.items():
            prev = result.get(mono, 0)
            if coeff > prev:
                result[mono] = coeff
        return ProvenancePolynomial(result)

    def annihilate(self) -> ProvenancePolynomial:
        """Apply the tropical absorbing zero annihilator (0 ⊗ P = 0)."""
        return self * ProvenancePolynomial.zero()

    def to_dict(self) -> dict[str, Any]:
        """Serialize deterministically into a YAML/JSON-safe dictionary."""
        sorted_items = sorted(
            ((sorted(mono), coeff) for mono, coeff in self._terms.items()),
            key=lambda item: (len(item[0]), item[0]),
        )
        return {
            'terms': [{'vars': vars_list, 'coeff': coeff} for vars_list, coeff in sorted_items],
        }

    def format(self) -> str:
        """Render the polynomial in canonical mathematical notation (⊕, ⊗)."""
        if self.is_zero():
            return '0 (Annihilated)'
        sorted_items = sorted(
            ((sorted(mono), coeff) for mono, coeff in self._terms.items()),
            key=lambda item: (len(item[0]), item[0]),
        )
        rendered: list[str] = []
        for vars_list, coeff in sorted_items:
            mono_str = '1' if not vars_list else ' ⊗ '.join(vars_list)
            if coeff > 1:
                rendered.append(f'{coeff}·({mono_str})' if len(vars_list) > 1 else f'{coeff}·{mono_str}')
            else:
                rendered.append(mono_str)
        return ' ⊕ '.join(rendered)

    def __str__(self) -> str:
        return self.format()

    def __repr__(self) -> str:
        return f'ProvenancePolynomial({self._terms!r})'

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ProvenancePolynomial):
            return NotImplemented
        return self._terms == other._terms

    def __hash__(self) -> int:
        return hash(frozenset(self._terms.items()))


class JustifiedAssertion(BaseModel):
    """Doyle JTMS non-monotonic justification record conditioned on (IN, OUT) sets."""

    assertion_id: str = Field(..., description='Target node or edge identifier justified by this record.')
    context: str = Field(..., description='Manifestation or derivation context label.')
    in_list: list[str] = Field(default_factory=list, description='Premises required to be IN.')
    out_list: list[str] = Field(default_factory=list, description='Premises required to be OUT.')
    status: Literal['IN', 'OUT', 'CONDITIONED'] = Field(default='IN', description='Current JTMS label.')
    content: str | None = Field(default=None, description='Optional assertion text snapshot.')
    edge_type: str | None = Field(default=None, description='Optional edge relation label for edge conflicts.')

    def is_valid(self, active_premises: set[str]) -> bool:
        """Return True iff every IN premise is active and no OUT premise is active."""
        return all(p in active_premises for p in self.in_list) and all(p not in active_premises for p in self.out_list)

    def canonical_key(self) -> tuple[str, str, tuple[str, ...], tuple[str, ...], str, str, str]:
        """Return a deterministic sort and deduplication key."""
        return (
            self.assertion_id,
            self.context,
            tuple(sorted(self.in_list)),
            tuple(sorted(self.out_list)),
            self.status,
            self.content or '',
            self.edge_type or '',
        )


class ConsensusReport(BaseModel):
    """Summary telemetry produced by a Meditation Sync consensus pass."""

    manifestations: list[str] = Field(default_factory=list)
    nodes_joined: int = 0
    edges_joined: int = 0
    dilemmas_created: list[str] = Field(default_factory=list)
    edge_conflicts_contained: int = 0
    apophatic_boundaries_preserved: list[str] = Field(default_factory=list)
    apophatic_refutations_applied: list[str] = Field(default_factory=list)


def _clamp_confidence(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def compute_noisy_or_confidence(source_confidences: dict[str, float]) -> float:
    """Compute commutative, associative noisy-OR confidence 1 - prod(1 - c_i)."""
    if not source_confidences:
        return 1.0
    complement = 1.0
    for key in sorted(source_confidences):
        c = _clamp_confidence(source_confidences[key])
        complement *= 1.0 - c
    return _clamp_confidence(1.0 - complement)


def _extract_source_confidences(data: dict[str, Any], provenance: ProvenancePolynomial) -> dict[str, float]:
    raw_map = data.get('source_confidences')
    if isinstance(raw_map, dict) and raw_map:
        return {str(k): _clamp_confidence(float(v)) for k, v in raw_map.items()}
    conf = _clamp_confidence(float(data.get('confidence', 1.0)))
    vars_sorted = sorted(provenance.variables)
    if vars_sorted:
        return dict.fromkeys(vars_sorted, conf)
    return {'__base__': conf}


def _merge_source_confidences(map_a: dict[str, float], map_b: dict[str, float]) -> dict[str, float]:
    merged: dict[str, float] = dict(map_a)
    for key, val in map_b.items():
        clamped = _clamp_confidence(val)
        prev = merged.get(key)
        if prev is None or clamped > prev:
            merged[key] = clamped
    return {k: merged[k] for k in sorted(merged)}


def _merge_content_idempotent(content_a: str, content_b: str) -> str:
    """Commutative, associative, idempotent merge of node content strings."""
    parts_a = [seg.strip() for seg in content_a.split(' | ') if seg.strip()] if content_a else []
    parts_b = [seg.strip() for seg in content_b.split(' | ') if seg.strip()] if content_b else []
    unique_parts = sorted(set(parts_a) | set(parts_b))
    return ' | '.join(unique_parts)


def _merge_justifications(
    list_a: Sequence[dict[str, Any] | JustifiedAssertion] | None,
    list_b: Sequence[dict[str, Any] | JustifiedAssertion] | None,
) -> list[dict[str, Any]]:
    by_key: dict[tuple[Any, ...], JustifiedAssertion] = {}
    for raw in (*(list_a or ()), *(list_b or ())):
        item = raw if isinstance(raw, JustifiedAssertion) else JustifiedAssertion.model_validate(raw)
        by_key[item.canonical_key()] = item
    return [by_key[k].model_dump(mode='json', exclude_none=True) for k in sorted(by_key)]


def _merge_node_type(type_a: str, type_b: str) -> str:
    if type_a == type_b:
        return type_a
    rank_a = _NODE_TYPE_PRECEDENCE.get(type_a, 99)
    rank_b = _NODE_TYPE_PRECEDENCE.get(type_b, 99)
    if rank_a != rank_b:
        return type_a if rank_a < rank_b else type_b
    return min(type_a, type_b)


def _merge_status(status_a: str, status_b: str) -> str:
    if status_a == status_b:
        return status_a
    rank_a = _STATUS_PRECEDENCE.get(status_a, 99)
    rank_b = _STATUS_PRECEDENCE.get(status_b, 99)
    if rank_a != rank_b:
        return status_a if rank_a < rank_b else status_b
    return min(status_a, status_b)


def _is_annihilated_node(data: dict[str, Any], prov: ProvenancePolynomial) -> bool:
    if data.get('annihilated'):
        return True
    return bool(data.get('status') == 'refuted' and prov.is_zero())


def _normalize_node_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """Return a clean, YAML-safe copy of node attributes with canonical provenance metadata."""
    out = dict(data)
    prov = ProvenancePolynomial.coerce(out.get('provenance'))
    out['provenance'] = prov.to_dict()
    if 'historical_provenance' in out and out['historical_provenance'] is not None:
        out['historical_provenance'] = ProvenancePolynomial.coerce(out['historical_provenance']).to_dict()
    source_confs = _extract_source_confidences(out, prov)
    out['source_confidences'] = {k: source_confs[k] for k in sorted(source_confs)}
    if _is_annihilated_node(out, prov):
        out['annihilated'] = True
        out['confidence'] = 0.0
        out['status'] = 'refuted'
    else:
        out['confidence'] = compute_noisy_or_confidence(out['source_confidences'])
    out['pinned'] = bool(out.get('pinned', False))
    out['sources'] = sorted(set(out.get('sources', [])))
    if 'tags' in out:
        out['tags'] = sorted(set(out.get('tags', [])))
    if out.get('jtms_justifications'):
        out['jtms_justifications'] = _merge_justifications(out['jtms_justifications'], [])
    if out.get('type') in APOPHATIC_NODE_TYPES:
        out['decay_rate'] = 0.0
    elif 'decay_rate' in out and out['decay_rate'] is not None:
        out['decay_rate'] = float(out['decay_rate'])
    return out


def _normalize_edge_branch(edge_data: dict[str, Any]) -> dict[str, Any]:
    prov = ProvenancePolynomial.coerce(edge_data.get('provenance'))
    source_confs = _extract_source_confidences(edge_data, prov)
    branch: dict[str, Any] = {
        'type': str(edge_data.get('type', 'links')),
        'provenance': prov.to_dict(),
        'source_confidences': {k: source_confs[k] for k in sorted(source_confs)},
        'confidence': compute_noisy_or_confidence(source_confs),
    }
    if edge_data.get('created_at'):
        branch['created_at'] = str(edge_data['created_at'])
    if edge_data.get('in_list'):
        branch['in_list'] = sorted(set(edge_data['in_list']))
    if edge_data.get('out_list'):
        branch['out_list'] = sorted(set(edge_data['out_list']))
    return branch


def _extract_edge_branches(edge_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw_branches = edge_data.get('jtms_branches')
    branches: dict[str, dict[str, Any]] = {}
    if isinstance(raw_branches, list) and raw_branches:
        for b in raw_branches:
            if isinstance(b, dict):
                norm = _normalize_edge_branch(b)
                branches[norm['type']] = norm
        return branches
    norm = _normalize_edge_branch(edge_data)
    branches[norm['type']] = norm
    return branches


def _merge_edge_attrs(data_a: dict[str, Any], data_b: dict[str, Any]) -> dict[str, Any]:
    """Commutative, associative, idempotent edge merge preserving conflicting relations."""
    branches_a = _extract_edge_branches(data_a)
    branches_b = _extract_edge_branches(data_b)

    merged_branches: dict[str, dict[str, Any]] = {}
    for etype in sorted(set(branches_a) | set(branches_b)):
        if etype in branches_a and etype in branches_b:
            ba = branches_a[etype]
            bb = branches_b[etype]
            prov = ProvenancePolynomial.coerce(ba['provenance']).join(ProvenancePolynomial.coerce(bb['provenance']))
            s_confs = _merge_source_confidences(ba['source_confidences'], bb['source_confidences'])
            merged_entry: dict[str, Any] = {
                'type': etype,
                'provenance': prov.to_dict(),
                'source_confidences': s_confs,
                'confidence': compute_noisy_or_confidence(s_confs),
            }
            ts_vals = [t for t in (ba.get('created_at'), bb.get('created_at')) if t]
            if ts_vals:
                merged_entry['created_at'] = min(ts_vals)
            in_vars = sorted(set(ba.get('in_list', [])) | set(bb.get('in_list', [])))
            out_vars = sorted(set(ba.get('out_list', [])) | set(bb.get('out_list', [])))
            if in_vars:
                merged_entry['in_list'] = in_vars
            if out_vars:
                merged_entry['out_list'] = out_vars
            merged_branches[etype] = merged_entry
        else:
            merged_branches[etype] = dict(branches_a[etype] if etype in branches_a else branches_b[etype])

    sorted_types = sorted(merged_branches)
    if len(sorted_types) == 1:
        sole = merged_branches[sorted_types[0]]
        result = {
            'type': sole['type'],
            'confidence': sole['confidence'],
            'provenance': sole['provenance'],
            'source_confidences': sole['source_confidences'],
        }
        if sole.get('created_at'):
            result['created_at'] = sole['created_at']
        return result

    # Multiple distinct relation types on (u, v): retain ALL branches without clobbering.
    combined_prov = ProvenancePolynomial.zero()
    combined_confs: dict[str, float] = {}
    ts_all: list[str] = []
    for etype in sorted_types:
        b = merged_branches[etype]
        combined_prov = combined_prov.join(ProvenancePolynomial.coerce(b['provenance']))
        combined_confs = _merge_source_confidences(combined_confs, b['source_confidences'])
        if b.get('created_at'):
            ts_all.append(b['created_at'])

    result = {
        'type': sorted_types[0],
        'confidence': compute_noisy_or_confidence(combined_confs),
        'provenance': combined_prov.to_dict(),
        'source_confidences': combined_confs,
        'conflict': True,
        'jtms_branches': [merged_branches[t] for t in sorted_types],
    }
    if ts_all:
        result['created_at'] = min(ts_all)
    return result


def _merge_node_attrs(data_a: dict[str, Any], data_b: dict[str, Any]) -> dict[str, Any]:
    """Commutative, associative, idempotent merge of two node attribute dictionaries."""
    na = _normalize_node_attrs(data_a)
    nb = _normalize_node_attrs(data_b)

    prov_a = ProvenancePolynomial.coerce(na['provenance'])
    prov_b = ProvenancePolynomial.coerce(nb['provenance'])
    annihilated = _is_annihilated_node(na, prov_a) or _is_annihilated_node(nb, prov_b)

    hist_a = ProvenancePolynomial.coerce(na.get('historical_provenance'))
    hist_b = ProvenancePolynomial.coerce(nb.get('historical_provenance'))
    hist_joined = hist_a.join(hist_b)

    merged_confs = _merge_source_confidences(na['source_confidences'], nb['source_confidences'])

    merged: dict[str, Any] = {
        'type': _merge_node_type(
            str(na.get('type', NodeType.CONCEPT.value)),
            str(nb.get('type', NodeType.CONCEPT.value)),
        ),
        'content': _merge_content_idempotent(str(na.get('content', '')), str(nb.get('content', ''))),
        'pinned': bool(na.get('pinned', False)) or bool(nb.get('pinned', False)),
        'sources': sorted(set(na.get('sources', [])) | set(nb.get('sources', []))),
        'retrieval_count': max(int(na.get('retrieval_count', 0)), int(nb.get('retrieval_count', 0))),
        'source_confidences': merged_confs,
    }

    if annihilated:
        # Preserve historical lineage before annihilating active provenance to 0.
        historical = hist_joined.join(prov_a).join(prov_b)
        merged['provenance'] = ProvenancePolynomial.zero().to_dict()
        if not historical.is_zero():
            merged['historical_provenance'] = historical.to_dict()
        merged['annihilated'] = True
        merged['confidence'] = 0.0
        merged['status'] = 'refuted'
    else:
        merged['provenance'] = prov_a.join(prov_b).to_dict()
        if not hist_joined.is_zero():
            merged['historical_provenance'] = hist_joined.to_dict()
        merged['confidence'] = compute_noisy_or_confidence(merged_confs)
        merged['status'] = _merge_status(str(na.get('status', 'active')), str(nb.get('status', 'active')))

    # Merge timestamps deterministically
    created_vals = [str(v) for v in (na.get('created_at'), nb.get('created_at')) if v]
    if created_vals:
        merged['created_at'] = min(created_vals)
    updated_vals = [str(v) for v in (na.get('updated_at'), nb.get('updated_at')) if v]
    if updated_vals:
        merged['updated_at'] = max(updated_vals)

    # Merge optional tags, schema_version, decay_rate, justifications, embeddings
    tags = sorted(set(na.get('tags', [])) | set(nb.get('tags', [])))
    if tags:
        merged['tags'] = tags

    sv_vals = [int(v) for v in (na.get('schema_version'), nb.get('schema_version')) if v is not None]
    if sv_vals:
        merged['schema_version'] = max(sv_vals)

    decay_vals = [float(v) for v in (na.get('decay_rate'), nb.get('decay_rate')) if v is not None]
    if merged['type'] in APOPHATIC_NODE_TYPES:
        merged['decay_rate'] = 0.0
    elif decay_vals:
        merged['decay_rate'] = min(decay_vals)

    justifications = _merge_justifications(na.get('jtms_justifications'), nb.get('jtms_justifications'))
    if justifications:
        merged['jtms_justifications'] = justifications

    if na.get('jtms_dilemma') or nb.get('jtms_dilemma'):
        merged['jtms_dilemma'] = True

    if na.get('embedding_model') or nb.get('embedding_model'):
        # Choose deterministically by lexicographic model name and vector tuple (commutative & associative)
        models = sorted(m for m in (na.get('embedding_model'), nb.get('embedding_model')) if m)
        chosen_model = models[0]
        merged['embedding_model'] = chosen_model
        matching_vectors = [
            tuple(float(x) for x in d['embedding_vector'])
            for d in (na, nb)
            if d.get('embedding_model') == chosen_model and d.get('embedding_vector')
        ]
        fallback_vectors = [
            tuple(float(x) for x in d['embedding_vector']) for d in (na, nb) if d.get('embedding_vector')
        ]
        candidates = matching_vectors or fallback_vectors
        if candidates:
            merged['embedding_vector'] = list(min(candidates))

    return merged


def semilattice_join(graph_a: nx.DiGraph, graph_b: nx.DiGraph) -> nx.DiGraph:
    """Compute the deterministic CRDT join (G_A ⊔ G_B) of two L2 memory graphs.

    Guaranteed to satisfy the join-semilattice axioms:
    - Commutativity: G_A ⊔ G_B == G_B ⊔ G_A
    - Associativity: (G_A ⊔ G_B) ⊔ G_C == G_A ⊔ (G_B ⊔ G_C)
    - Idempotence:   G_A ⊔ G_A == G_A
    """
    merged = nx.DiGraph()

    all_nodes = sorted(set(graph_a.nodes) | set(graph_b.nodes))
    for node_id in all_nodes:
        in_a = graph_a.has_node(node_id)
        in_b = graph_b.has_node(node_id)
        if in_a and in_b:
            merged.add_node(node_id, **_merge_node_attrs(dict(graph_a.nodes[node_id]), dict(graph_b.nodes[node_id])))
        elif in_a:
            merged.add_node(node_id, **_merge_node_attrs(dict(graph_a.nodes[node_id]), dict(graph_a.nodes[node_id])))
        else:
            merged.add_node(node_id, **_merge_node_attrs(dict(graph_b.nodes[node_id]), dict(graph_b.nodes[node_id])))

    all_edges = sorted(set(graph_a.edges) | set(graph_b.edges))
    for u, v in all_edges:
        in_a = graph_a.has_edge(u, v)
        in_b = graph_b.has_edge(u, v)
        if in_a and in_b:
            merged.add_edge(u, v, **_merge_edge_attrs(dict(graph_a.edges[u, v]), dict(graph_b.edges[u, v])))
        elif in_a:
            merged.add_edge(u, v, **_merge_edge_attrs(dict(graph_a.edges[u, v]), dict(graph_a.edges[u, v])))
        else:
            merged.add_edge(u, v, **_merge_edge_attrs(dict(graph_b.edges[u, v]), dict(graph_b.edges[u, v])))

    return merged


def is_apophatic_node(graph: nx.DiGraph, node_id: str) -> bool:
    """Return True if a node is an apophatic boundary invariant immune to Hebbian decay."""
    if not graph.has_node(node_id):
        return False
    data = graph.nodes[node_id]
    if data.get('type') in APOPHATIC_NODE_TYPES:
        return True
    decay_rate = data.get('decay_rate')
    if decay_rate is not None and math.isclose(float(decay_rate), 0.0, abs_tol=1e-12):
        return True
    return any(graph.edges[node_id, succ].get('type') == EdgeType.REFUTES.value for succ in graph.successors(node_id))


def _cascade_zero_annihilator(graph: nx.DiGraph, root_id: str, now_iso: str) -> list[str]:
    """Propagate absorbing zero (0 ⊗ P = 0) downstream along depends_on and refines edges."""
    cascaded: list[str] = []
    visited: set[str] = {root_id}
    queue: list[str] = [root_id]

    while queue:
        current = queue.pop(0)
        dependents = sorted(
            u
            for u, v in graph.edges
            if v == current
            and graph.edges[u, v].get('type') in (EdgeType.DEPENDS_ON.value, EdgeType.REFINES.value)
            and u not in visited
        )
        for dep in dependents:
            visited.add(dep)
            dep_data = graph.nodes[dep]
            if dep_data.get('pinned', False) or is_apophatic_node(graph, dep):
                continue
            prev_prov = ProvenancePolynomial.coerce(dep_data.get('provenance'))
            prev_hist = ProvenancePolynomial.coerce(dep_data.get('historical_provenance'))
            preserved_hist = prev_hist.join(prev_prov)
            if not preserved_hist.is_zero():
                dep_data['historical_provenance'] = preserved_hist.to_dict()
            dep_data['provenance'] = prev_prov.annihilate().to_dict()
            dep_data['annihilated'] = True
            dep_data['confidence'] = 0.0
            dep_data['status'] = 'refuted'
            dep_data['updated_at'] = now_iso
            if not graph.has_edge(dep, current):
                graph.add_edge(dep, current, type=EdgeType.REFUTED_BY.value, confidence=1.0, created_at=now_iso)
            cascaded.append(dep)
            queue.append(dep)

    return cascaded


def apply_apophatic_refutation(
    graph: nx.DiGraph,
    target_id: str,
    refuting_agent: str,
    reason: str | None = None,
) -> str:
    """Apply an apophatic refutation using the absorbing zero annihilator (0 ⊗ P = 0).

    Collapses the target node's active provenance and downstream dependents to 0 without
    erasing historical provenance, and anchors a permanent zero-decay ApophaticBoundary hull node.
    Returns the created/updated hull node ID.
    """
    if not graph.has_node(target_id):
        raise KeyError(f"Target node '{target_id}' not found in cognitive graph.")

    now_iso = datetime.now(UTC).isoformat()
    target = graph.nodes[target_id]

    prev_prov = ProvenancePolynomial.coerce(target.get('provenance'))
    prev_hist = ProvenancePolynomial.coerce(target.get('historical_provenance'))
    preserved_hist = prev_hist.join(prev_prov)
    if not preserved_hist.is_zero():
        target['historical_provenance'] = preserved_hist.to_dict()

    target['provenance'] = prev_prov.annihilate().to_dict()
    target['annihilated'] = True
    target['confidence'] = 0.0
    target['status'] = 'refuted'
    target['updated_at'] = now_iso

    _cascade_zero_annihilator(graph, target_id, now_iso)

    hull_id = f'bound-{target_id}'
    hull_prov = ProvenancePolynomial.from_variable(refuting_agent)
    hull_content = reason or f"Apophatic boundary: refuted premise '{target.get('content', target_id)}'"
    hull_attrs = _normalize_node_attrs(
        {
            'type': NodeType.APOPHATIC_BOUNDARY.value,
            'content': hull_content,
            'pinned': True,
            'decay_rate': 0.0,
            'provenance': hull_prov.to_dict(),
            'source_confidences': {refuting_agent: 1.0},
            'sources': list(target.get('sources', [])),
            'created_at': now_iso,
            'updated_at': now_iso,
            'retrieval_count': 0,
            'status': 'active',
        }
    )
    if graph.has_node(hull_id):
        graph.nodes[hull_id].update(_merge_node_attrs(dict(graph.nodes[hull_id]), hull_attrs))
    else:
        graph.add_node(hull_id, **hull_attrs)

    graph.add_edge(
        hull_id,
        target_id,
        type=EdgeType.REFUTES.value,
        confidence=1.0,
        provenance=hull_prov.to_dict(),
        source_confidences={refuting_agent: 1.0},
        created_at=now_iso,
    )
    return hull_id


def enforce_apophatic_boundaries(graph: nx.DiGraph) -> tuple[list[str], list[str]]:
    """Enforce zero-decay immunity on apophatic boundaries and cascade active refutations.

    Returns (protected_boundary_node_ids, annihilated_node_ids).
    """
    now_iso = datetime.now(UTC).isoformat()
    annihilated: set[str] = set()

    # Snapshot active nodes before mutating so refutation evaluation is independent of edge iteration order
    initially_active = {node_id for node_id in graph.nodes if graph.nodes[node_id].get('status') == 'active'}
    direct_targets: set[str] = set()
    for u, v in sorted(graph.edges):
        edge_data = graph.edges[u, v]
        if edge_data.get('conflict'):
            # Conflicting edge branches are held in Doyle JTMS containment, not annihilated
            continue
        etype = edge_data.get('type')
        if etype == EdgeType.REFUTES.value and u in initially_active and graph.has_node(v):
            direct_targets.add(v)
        elif etype == EdgeType.REFUTED_BY.value and v in initially_active and graph.has_node(u):
            direct_targets.add(u)

    # Apply absorbing zero for all direct refutation targets and cascade deterministically
    for target_to_annihilate in sorted(direct_targets):
        t_data = graph.nodes[target_to_annihilate]
        if t_data.get('status') != 'refuted' or not ProvenancePolynomial.coerce(t_data.get('provenance')).is_zero():
            prev_prov = ProvenancePolynomial.coerce(t_data.get('provenance'))
            prev_hist = ProvenancePolynomial.coerce(t_data.get('historical_provenance'))
            preserved = prev_hist.join(prev_prov)
            if not preserved.is_zero():
                t_data['historical_provenance'] = preserved.to_dict()
            t_data['provenance'] = prev_prov.annihilate().to_dict()
            t_data['annihilated'] = True
            t_data['confidence'] = 0.0
            t_data['status'] = 'refuted'
            t_data['updated_at'] = now_iso
            annihilated.add(target_to_annihilate)
        annihilated.update(_cascade_zero_annihilator(graph, target_to_annihilate, now_iso))

    protected: list[str] = []
    for node_id in sorted(graph.nodes):
        if is_apophatic_node(graph, node_id):
            graph.nodes[node_id]['decay_rate'] = 0.0
            protected.append(node_id)

    return protected, sorted(annihilated)


def _detect_content_contradiction(
    node_a_id: str,
    data_a: dict[str, Any],
    node_b_id: str,
    data_b: dict[str, Any],
) -> str | None:
    """Detect deterministic semantic contradictions between two active nodes from distinct manifestations."""
    content_a = str(data_a.get('content', '')).strip()
    content_b = str(data_b.get('content', '')).strip()
    if not content_a or not content_b or content_a == content_b:
        return None

    mem_a = Memory(
        id=node_a_id,
        type=MemoryType.FACT,
        scope=MemoryScope.INCARNATION,
        content=content_a,
    )
    interceptor = ContradictionInterceptor(memory_manager=None)
    conflicts = interceptor.check_conflicts(content=content_b, candidate_memories=[mem_a])
    if conflicts:
        return conflicts[0].conflict_reason
    return None


def _build_dilemma_id(prefix: str, parts: Sequence[str]) -> str:
    digest = hashlib.sha256('|'.join(sorted(parts)).encode('utf-8')).hexdigest()[:8]
    return f'{prefix}-{digest}'


def _attach_node_justification(node_data: dict[str, Any], justification: JustifiedAssertion) -> None:
    existing = node_data.get('jtms_justifications', [])
    node_data['jtms_justifications'] = _merge_justifications(existing, [justification])


def _contain_edge_conflicts(graph: nx.DiGraph, now_iso: str) -> tuple[list[str], int]:
    dilemmas_created: list[str] = []
    edge_conflicts = 0

    for u, v in sorted(graph.edges):
        edge_data = graph.edges[u, v]
        raw_branches = edge_data.get('jtms_branches')
        if not isinstance(raw_branches, list) or len(raw_branches) < 2:
            continue

        edge_conflicts += 1
        all_branch_vars: set[str] = set()
        branch_vars_list: list[tuple[dict[str, Any], set[str]]] = []
        for branch in raw_branches:
            b_prov = ProvenancePolynomial.coerce(branch.get('provenance'))
            b_vars = set(b_prov.variables)
            all_branch_vars.update(b_vars)
            branch_vars_list.append((branch, b_vars))

        branch_justifications: list[JustifiedAssertion] = []
        combined_prov = ProvenancePolynomial.zero()
        branch_summaries: list[str] = []
        for branch, b_vars in branch_vars_list:
            b_prov = ProvenancePolynomial.coerce(branch.get('provenance'))
            combined_prov = combined_prov.join(b_prov)
            in_list = sorted(b_vars)
            out_list = sorted(all_branch_vars - b_vars)
            branch['in_list'] = in_list
            branch['out_list'] = out_list
            branch['status'] = 'CONDITIONED'
            ctx_label = ', '.join(in_list) if in_list else 'unknown'
            branch_summaries.append(f'{branch["type"]} [IN: {ctx_label}]')
            branch_justifications.append(
                JustifiedAssertion(
                    assertion_id=f'{u}->{v}:{branch["type"]}',
                    context=ctx_label,
                    in_list=in_list,
                    out_list=out_list,
                    status='CONDITIONED',
                    edge_type=str(branch['type']),
                )
            )

        dilemma_id = _build_dilemma_id('dilemma-edge', [u, v, *(b['type'] for b in raw_branches)])
        dilemma_content = (
            f"Awaiting Empirical Resolution: Conflicting relations between '{u}' and '{v}': "
            + ' vs '.join(branch_summaries)
        )
        dilemma_attrs = _normalize_node_attrs(
            {
                'type': NodeType.OPEN_QUESTION.value,
                'content': dilemma_content,
                'pinned': False,
                'provenance': combined_prov.to_dict(),
                'sources': sorted(set(graph.nodes[u].get('sources', [])) | set(graph.nodes[v].get('sources', []))),
                'jtms_justifications': [j.model_dump(mode='json', exclude_none=True) for j in branch_justifications],
                'jtms_dilemma': True,
                'created_at': now_iso,
                'updated_at': now_iso,
                'confidence': 0.8,
                'retrieval_count': 0,
                'status': 'active',
            }
        )
        if not graph.has_node(dilemma_id):
            graph.add_node(dilemma_id, **dilemma_attrs)
        else:
            graph.nodes[dilemma_id].update(_merge_node_attrs(dict(graph.nodes[dilemma_id]), dilemma_attrs))

        for endpoint in (u, v):
            if not graph.has_edge(endpoint, dilemma_id):
                graph.add_edge(
                    endpoint,
                    dilemma_id,
                    type=EdgeType.COMPETES_WITH.value,
                    confidence=0.8,
                    provenance=combined_prov.to_dict(),
                    created_at=now_iso,
                )
        dilemmas_created.append(dilemma_id)

    return dilemmas_created, edge_conflicts


def apply_jtms_containment(graph: nx.DiGraph) -> tuple[nx.DiGraph, list[str], int]:
    """Apply Doyle JTMS non-monotonic containment for conflicting multi-manifestation claims.

    Preserves competing deductions as conditioned (IN, OUT) branches and generates
    OpenQuestion dilemma nodes awaiting empirical resolution rather than clobbering via LWW.
    Returns (graph, dilemma_node_ids, edge_conflicts_contained).
    """
    now_iso = datetime.now(UTC).isoformat()
    dilemmas_created, edge_conflicts = _contain_edge_conflicts(graph, now_iso)

    # Identify candidate node-level conflicts across distinct manifestations
    active_nodes = [
        n
        for n in sorted(graph.nodes)
        if graph.nodes[n].get('status', 'active') in ('active', 'conditioned')
        and graph.nodes[n].get('type') not in (NodeType.OPEN_QUESTION.value, NodeType.APOPHATIC_BOUNDARY.value)
        and not graph.nodes[n].get('jtms_dilemma', False)
    ]

    conflict_pairs: list[tuple[str, str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    # 1. Explicit contradicts edges between distinct manifestations
    for u, v in sorted(graph.edges):
        if graph.edges[u, v].get('type') != EdgeType.CONTRADICTS.value:
            continue
        if u not in active_nodes or v not in active_nodes:
            continue
        vars_u = ProvenancePolynomial.coerce(graph.nodes[u].get('provenance')).variables
        vars_v = ProvenancePolynomial.coerce(graph.nodes[v].get('provenance')).variables
        if vars_u and vars_v and vars_u != vars_v:
            pair = (min(u, v), max(u, v))
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                conflict_pairs.append((pair[0], pair[1], 'Explicit contradiction edge between manifestations'))

    # 2. Implicit polarity / antonym / competing assertion conflicts across distinct manifestations
    for idx, u in enumerate(active_nodes):
        vars_u = ProvenancePolynomial.coerce(graph.nodes[u].get('provenance')).variables
        if not vars_u:
            continue
        for v in active_nodes[idx + 1 :]:
            pair = (u, v)
            if pair in seen_pairs:
                continue
            vars_v = ProvenancePolynomial.coerce(graph.nodes[v].get('provenance')).variables
            if not vars_v or not vars_u.isdisjoint(vars_v):
                continue
            reason = _detect_content_contradiction(u, graph.nodes[u], v, graph.nodes[v])
            if reason:
                seen_pairs.add(pair)
                conflict_pairs.append((u, v, reason))

    for u, v, reason in conflict_pairs:
        data_u = graph.nodes[u]
        data_v = graph.nodes[v]
        prov_u = ProvenancePolynomial.coerce(data_u.get('provenance'))
        prov_v = ProvenancePolynomial.coerce(data_v.get('provenance'))
        vars_u = sorted(prov_u.variables)
        vars_v = sorted(prov_v.variables)

        just_u = JustifiedAssertion(
            assertion_id=u,
            context=', '.join(vars_u) or 'branch_a',
            in_list=vars_u,
            out_list=[x for x in vars_v if x not in vars_u],
            status='CONDITIONED',
            content=str(data_u.get('content', '')),
        )
        just_v = JustifiedAssertion(
            assertion_id=v,
            context=', '.join(vars_v) or 'branch_b',
            in_list=vars_v,
            out_list=[x for x in vars_u if x not in vars_v],
            status='CONDITIONED',
            content=str(data_v.get('content', '')),
        )

        _attach_node_justification(data_u, just_u)
        _attach_node_justification(data_v, just_v)
        data_u['status'] = 'conditioned'
        data_v['status'] = 'conditioned'

        if not graph.has_edge(u, v) and not graph.has_edge(v, u):
            graph.add_edge(
                u,
                v,
                type=EdgeType.COMPETES_WITH.value,
                confidence=0.9,
                provenance=prov_u.join(prov_v).to_dict(),
                created_at=now_iso,
            )

        dilemma_id = _build_dilemma_id('dilemma', [u, v])
        combined_prov = prov_u.join(prov_v)
        dilemma_content = (
            f'Awaiting Empirical Resolution ({reason}): '
            f'Branch A [{", ".join(vars_u)}]: "{data_u.get("content", u)}" vs '
            f'Branch B [{", ".join(vars_v)}]: "{data_v.get("content", v)}"'
        )
        dilemma_attrs = _normalize_node_attrs(
            {
                'type': NodeType.OPEN_QUESTION.value,
                'content': dilemma_content,
                'pinned': False,
                'provenance': combined_prov.to_dict(),
                'sources': sorted(set(data_u.get('sources', [])) | set(data_v.get('sources', []))),
                'jtms_justifications': [
                    just_u.model_dump(mode='json', exclude_none=True),
                    just_v.model_dump(mode='json', exclude_none=True),
                ],
                'jtms_dilemma': True,
                'created_at': now_iso,
                'updated_at': now_iso,
                'confidence': 0.9,
                'retrieval_count': 0,
                'status': 'active',
            }
        )
        if not graph.has_node(dilemma_id):
            graph.add_node(dilemma_id, **dilemma_attrs)
        else:
            graph.nodes[dilemma_id].update(_merge_node_attrs(dict(graph.nodes[dilemma_id]), dilemma_attrs))

        for branch_node in (u, v):
            if not graph.has_edge(branch_node, dilemma_id):
                graph.add_edge(
                    branch_node,
                    dilemma_id,
                    type=EdgeType.COMPETES_WITH.value,
                    confidence=0.9,
                    provenance=combined_prov.to_dict(),
                    created_at=now_iso,
                )
        dilemmas_created.append(dilemma_id)

    return graph, sorted(set(dilemmas_created)), edge_conflicts


def _memory_type_to_node_type(raw_type: str, tags: Sequence[str] = ()) -> str:
    lower_tags = {str(t).strip().lower() for t in tags}
    if 'apophatic' in lower_tags or 'apophatic_boundary' in lower_tags:
        return NodeType.APOPHATIC_BOUNDARY.value
    if 'constraint' in lower_tags or 'boundary' in lower_tags:
        return NodeType.CONSTRAINT.value

    match str(raw_type).strip().lower():
        case 'fact':
            return NodeType.FACT.value
        case 'axiom' | 'core':
            return NodeType.CONSTRAINT.value
        case 'constraint':
            return NodeType.CONSTRAINT.value
        case 'apophaticboundary' | 'apophatic_boundary':
            return NodeType.APOPHATIC_BOUNDARY.value
        case 'boundarynode' | 'boundary_node':
            return NodeType.BOUNDARY_NODE.value
        case 'decision':
            return NodeType.DECISION.value
        case 'hypothesis':
            return NodeType.HYPOTHESIS.value
        case 'dependency':
            return NodeType.DEPENDENCY.value
        case 'openquestion' | 'open_question':
            return NodeType.OPEN_QUESTION.value
        case 'concept':
            return NodeType.CONCEPT.value
        case _:
            return NodeType.INSIGHT.value


def _canonical_concept_id(content: str, explicit_id: str | None = None) -> str:
    if explicit_id and str(explicit_id).strip():
        return str(explicit_id).strip().lower().replace(' ', '-')
    normalized = ' '.join(content.strip().lower().split())
    digest = hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:10]
    return f'concept-{digest}'


def _ingest_explicit_graph_payload(
    graph: nx.DiGraph,
    parsed: dict[str, Any],
    agent_id: str,
    agent_prov: ProvenancePolynomial,
    now_iso: str,
    memory_id_map: dict[str, str] | None,
) -> nx.DiGraph:
    """Populate a localized subgraph from an explicit {'nodes': [...], 'edges'|'links': [...]} payload."""
    for raw_node in parsed['nodes']:
        if not isinstance(raw_node, dict):
            continue
        content = str(raw_node.get('content', '')).strip()
        nid = _canonical_concept_id(content, raw_node.get('id'))
        node_prov = ProvenancePolynomial.coerce(raw_node.get('provenance'))
        if node_prov.is_zero() and raw_node.get('status') != 'refuted':
            node_prov = agent_prov
        conf = _clamp_confidence(float(raw_node.get('confidence', 1.0)))
        tags = list(raw_node.get('tags', []))
        ntype = _memory_type_to_node_type(str(raw_node.get('type', NodeType.CONCEPT.value)), tags)
        sources = list(raw_node.get('sources', []))
        if memory_id_map and content in memory_id_map and memory_id_map[content] not in sources:
            sources.append(memory_id_map[content])
        attrs = _normalize_node_attrs(
            {
                'type': ntype,
                'content': content,
                'pinned': bool(raw_node.get('pinned', ntype in APOPHATIC_NODE_TYPES)),
                'provenance': node_prov.to_dict(),
                'source_confidences': raw_node.get('source_confidences') or {agent_id: conf},
                'sources': sources,
                'tags': tags,
                'created_at': raw_node.get('created_at', now_iso),
                'updated_at': raw_node.get('updated_at', now_iso),
                'retrieval_count': int(raw_node.get('retrieval_count', 0)),
                'status': raw_node.get('status', 'active'),
                'decay_rate': 0.0 if ntype in APOPHATIC_NODE_TYPES else raw_node.get('decay_rate'),
            }
        )
        if graph.has_node(nid):
            graph.nodes[nid].update(_merge_node_attrs(dict(graph.nodes[nid]), attrs))
        else:
            graph.add_node(nid, **attrs)

    raw_edges = parsed.get('edges') or parsed.get('links') or []
    for raw_edge in raw_edges:
        if not isinstance(raw_edge, dict):
            continue
        src = str(raw_edge.get('source', '')).strip().lower().replace(' ', '-')
        tgt = str(raw_edge.get('target', '')).strip().lower().replace(' ', '-')
        if not src or not tgt or not (graph.has_node(src) and graph.has_node(tgt)):
            continue
        e_prov = ProvenancePolynomial.coerce(raw_edge.get('provenance'))
        if e_prov.is_zero():
            e_prov = agent_prov
        e_conf = _clamp_confidence(float(raw_edge.get('confidence', 1.0)))
        edge_attrs = {
            'type': str(raw_edge.get('type', 'links')).strip().lower().replace('-', '_').replace(' ', '_'),
            'confidence': e_conf,
            'provenance': e_prov.to_dict(),
            'source_confidences': raw_edge.get('source_confidences') or {agent_id: e_conf},
            'created_at': raw_edge.get('created_at', now_iso),
        }
        if graph.has_edge(src, tgt):
            graph.edges[src, tgt].update(_merge_edge_attrs(dict(graph.edges[src, tgt]), edge_attrs))
        else:
            graph.add_edge(src, tgt, **edge_attrs)

    return graph


def _resolve_derived_provenance(
    agent_prov: ProvenancePolynomial,
    derived_from: Any,
) -> ProvenancePolynomial:
    """Compute causal derivation provenance polynomial from optional 'derived_from' metadata."""
    node_prov = agent_prov
    if isinstance(derived_from, str) and derived_from.strip():
        return ProvenancePolynomial.from_variable(derived_from.strip()) * agent_prov
    if isinstance(derived_from, list):
        for upstream in derived_from:
            if str(upstream).strip():
                node_prov = node_prov * ProvenancePolynomial.from_variable(str(upstream).strip())
    return node_prov


def _ingest_memory_list_payload(
    graph: nx.DiGraph,
    parsed: Any,
    agent_id: str,
    agent_prov: ProvenancePolynomial,
    now_iso: str,
    memory_id_map: dict[str, str] | None,
) -> nx.DiGraph:
    """Populate a localized subgraph from a staged memory list or {'memories': [...]} envelope."""
    mems: list[Any]
    if isinstance(parsed, dict):
        mems = parsed.get('memories', parsed.get('added_memories', []))
    elif isinstance(parsed, list):
        mems = parsed
    else:
        mems = []

    for mem in mems:
        if not isinstance(mem, dict):
            continue
        content = str(mem.get('content', '')).strip()
        if not content:
            continue
        nid = _canonical_concept_id(content, mem.get('node_id') or mem.get('id'))
        tags = list(mem.get('tags', []))
        ntype = _memory_type_to_node_type(str(mem.get('type', 'insight')), tags)
        conf = _clamp_confidence(float(mem.get('confidence', 1.0)))
        sources: list[str] = list(mem.get('sources', []))
        if memory_id_map and content in memory_id_map and memory_id_map[content] not in sources:
            sources.append(memory_id_map[content])

        node_prov = _resolve_derived_provenance(agent_prov, mem.get('derived_from'))

        attrs = _normalize_node_attrs(
            {
                'type': ntype,
                'content': content,
                'pinned': bool(mem.get('pinned', ntype in APOPHATIC_NODE_TYPES)),
                'provenance': node_prov.to_dict(),
                'source_confidences': {agent_id: conf},
                'sources': sources,
                'tags': tags,
                'created_at': mem.get('created_at', now_iso),
                'updated_at': mem.get('updated_at', now_iso),
                'retrieval_count': 0,
                'status': 'active',
                'decay_rate': 0.0 if ntype in APOPHATIC_NODE_TYPES else None,
            }
        )
        if graph.has_node(nid):
            graph.nodes[nid].update(_merge_node_attrs(dict(graph.nodes[nid]), attrs))
        else:
            graph.add_node(nid, **attrs)

        refutes_target = mem.get('refutes')
        if refutes_target and isinstance(refutes_target, str) and graph.has_node(refutes_target):
            graph.add_edge(
                nid,
                refutes_target,
                type=EdgeType.REFUTES.value,
                confidence=conf,
                provenance=node_prov.to_dict(),
                source_confidences={agent_id: conf},
                created_at=now_iso,
            )

    return graph


def build_manifestation_subgraph(
    agent_id: str,
    staged_payload: str | dict[str, Any] | list[dict[str, Any]],
    memory_id_map: dict[str, str] | None = None,
) -> nx.DiGraph:
    """Construct a localized L2 subgraph with N[X] provenance for a single manifestation.

    Accepts either a staged memory list/envelope (`memories` / list of dicts) or an explicit
    staged graph payload (`nodes` + `edges`/`links`).
    """
    graph = nx.DiGraph()
    if isinstance(staged_payload, str):
        stripped = staged_payload.strip()
        if not stripped:
            return graph
        parsed = json.loads(stripped)
    else:
        parsed = staged_payload

    agent_prov = ProvenancePolynomial.from_variable(agent_id)
    now_iso = datetime.now(UTC).isoformat()

    if isinstance(parsed, dict) and 'nodes' in parsed and isinstance(parsed['nodes'], list):
        return _ingest_explicit_graph_payload(graph, parsed, agent_id, agent_prov, now_iso, memory_id_map)

    return _ingest_memory_list_payload(graph, parsed, agent_id, agent_prov, now_iso, memory_id_map)


def serialize_graph_for_storage(graph: nx.DiGraph) -> nx.DiGraph:
    """Return a copy of graph with all custom provenance/JTMS attributes converted to YAML-safe primitives."""
    clean = nx.DiGraph(**dict(graph.graph))
    for node_id, data in graph.nodes(data=True):
        out = dict(data)
        if 'provenance' in out and isinstance(out['provenance'], ProvenancePolynomial):
            out['provenance'] = out['provenance'].to_dict()
        if 'historical_provenance' in out and isinstance(out['historical_provenance'], ProvenancePolynomial):
            out['historical_provenance'] = out['historical_provenance'].to_dict()
        if 'jtms_justifications' in out and isinstance(out['jtms_justifications'], list):
            out['jtms_justifications'] = [
                j.model_dump(mode='json', exclude_none=True) if isinstance(j, JustifiedAssertion) else j
                for j in out['jtms_justifications']
            ]
        clean.add_node(node_id, **out)

    for u, v, data in graph.edges(data=True):
        out = dict(data)
        if 'provenance' in out and isinstance(out['provenance'], ProvenancePolynomial):
            out['provenance'] = out['provenance'].to_dict()
        clean.add_edge(u, v, **out)
    return clean


def save_cognitive_map(graph: nx.DiGraph, persona_dir: Path) -> None:
    """Atomically persist the L2 Cognitive Map to knowledge_graph.yaml and OKF concepts/."""
    from tur.memory.introspection import save_l2_graph_to_okf

    clean_graph = serialize_graph_for_storage(graph)
    kg_path = persona_dir / 'knowledge_graph.yaml'
    persona_dir.mkdir(parents=True, exist_ok=True)

    kg_temp_fd, kg_temp_path = tempfile.mkstemp(dir=persona_dir, prefix='kg.tmp.')
    try:
        graph_data = nx.node_link_data(clean_graph)
        yaml_content = yaml.dump(graph_data, sort_keys=False)
        with open(kg_temp_fd, 'w', encoding='utf-8') as f:
            f.write(str(yaml_content))
            f.flush()
            os.fsync(f.fileno())
        if kg_path.exists():
            with contextlib.suppress(Exception):
                os.chmod(kg_path, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(kg_temp_path, kg_path)
    except Exception:
        with contextlib.suppress(OSError):
            os.remove(kg_temp_path)
        raise

    with contextlib.suppress(Exception):
        os.chmod(kg_path, stat.S_IRUSR)

    save_l2_graph_to_okf(clean_graph, persona_dir)


def run_meditation_sync(
    persona_dir: Path,
    staged_entries: Sequence[tuple[str, str | dict[str, Any] | list[dict[str, Any]]]],
    *,
    memory_id_map: dict[str, str] | None = None,
    existing_graph: nx.DiGraph | None = None,
    verify_integrity: bool = True,
    persist: bool = True,
) -> tuple[nx.DiGraph, ConsensusReport]:
    """Execute the EP-0122 Meditation Sync consensus pipeline over staged manifestation payloads.

    Steps:
    1. Build localized subgraphs per manifestation with N[X] provenance.
    2. Compute deterministic CRDT Semilattice Join across existing graph and all subgraphs.
    3. Apply Doyle JTMS non-monotonic contradiction containment.
    4. Enforce apophatic boundary preservation (0-decay) and absorbing zero refutation cascade.
    5. Run IntegrityVerifier, BoundaryEnforcer, and SymmetryValidator checks.
    6. Atomically persist knowledge_graph.yaml and OKF concepts/.
    """
    from tur.memory.introspection import (
        BoundaryEnforcer,
        IntegrityVerifier,
        SymmetryValidator,
        load_cognitive_map,
    )

    compaction_lock = persona_dir / '.locks' / 'compaction.lock'
    with state_lock(compaction_lock, timeout=HEAVY_LOCK_TIMEOUT_SECONDS):
        base_graph = existing_graph if existing_graph is not None else load_cognitive_map(persona_dir)
        merged = base_graph.copy() if base_graph is not None else nx.DiGraph()

        manifestations: set[str] = set()
        # Sort by agent_id for deterministic fold order (though join itself is commutative/associative)
        for agent_id, payload in sorted(staged_entries, key=lambda item: item[0]):
            sub = build_manifestation_subgraph(agent_id, payload, memory_id_map=memory_id_map)
            if sub.number_of_nodes() > 0 or sub.number_of_edges() > 0:
                manifestations.add(agent_id)
                merged = semilattice_join(merged, sub)

        merged, dilemmas_created, edge_conflicts = apply_jtms_containment(merged)
        protected_boundaries, annihilated_nodes = enforce_apophatic_boundaries(merged)

        # Validation passes: IntegrityVerifier, BoundaryEnforcer, SymmetryValidator
        ctx: dict[str, Any] = {'persona_dir': persona_dir, 'raw_memories': []}
        if verify_integrity:
            merged, ctx = IntegrityVerifier().run(merged, ctx)
        merged, ctx = BoundaryEnforcer().run(merged, ctx)
        if memory_id_map:
            # Verify all staged facts/axioms passed via memory_id_map are represented in L2
            staged_ids = set(memory_id_map.values())
            ctx['raw_memories'] = [m for m in ctx.get('raw_memories', []) if m.id in staged_ids]
            merged, ctx = SymmetryValidator().run(merged, ctx)

        if persist and (merged.number_of_nodes() > 0 or base_graph is not None):
            save_cognitive_map(merged, persona_dir)

        report = ConsensusReport(
            manifestations=sorted(manifestations),
            nodes_joined=merged.number_of_nodes(),
            edges_joined=merged.number_of_edges(),
            dilemmas_created=dilemmas_created,
            edge_conflicts_contained=edge_conflicts,
            apophatic_boundaries_preserved=protected_boundaries,
            apophatic_refutations_applied=annihilated_nodes,
        )
        return merged, report


def inspect_node_provenance(persona_dir: Path, node_id: str) -> dict[str, Any]:
    """Inspect the N[X] provenance polynomial, JTMS justifications, and causal neighborhood of an L2 node."""
    from tur.memory.introspection import load_cognitive_map

    graph = load_cognitive_map(persona_dir)
    if graph is None or graph.number_of_nodes() == 0:
        raise FileNotFoundError('No L2 Cognitive Map found for the active persona.')

    resolved_id = node_id if graph.has_node(node_id) else None
    if resolved_id is None:
        matches = sorted(n for n in graph.nodes if n.startswith(node_id))
        if len(matches) == 1:
            resolved_id = matches[0]
        elif len(matches) > 1:
            raise ValueError(f"Ambiguous node ID prefix '{node_id}': matches {', '.join(matches[:5])}")
        else:
            raise KeyError(f"Node '{node_id}' not found in L2 Cognitive Map.")

    data = graph.nodes[resolved_id]
    prov = ProvenancePolynomial.coerce(data.get('provenance'))
    hist_prov = ProvenancePolynomial.coerce(data.get('historical_provenance'))

    outgoing: list[dict[str, Any]] = []
    related_dilemmas: list[str] = []
    for succ in sorted(graph.successors(resolved_id)):
        edata = graph.edges[resolved_id, succ]
        e_prov = ProvenancePolynomial.coerce(edata.get('provenance'))
        entry: dict[str, Any] = {
            'target': succ,
            'type': edata.get('type', 'links'),
            'confidence': float(edata.get('confidence', 1.0)),
            'provenance': e_prov.format() if not e_prov.is_zero() else None,
        }
        if edata.get('jtms_branches'):
            entry['jtms_branches'] = edata['jtms_branches']
        outgoing.append(entry)
        if graph.nodes[succ].get('type') == NodeType.OPEN_QUESTION.value:
            related_dilemmas.append(succ)

    incoming: list[dict[str, Any]] = []
    for pred in sorted(graph.predecessors(resolved_id)):
        edata = graph.edges[pred, resolved_id]
        e_prov = ProvenancePolynomial.coerce(edata.get('provenance'))
        entry = {
            'source': pred,
            'type': edata.get('type', 'links'),
            'confidence': float(edata.get('confidence', 1.0)),
            'provenance': e_prov.format() if not e_prov.is_zero() else None,
        }
        if edata.get('jtms_branches'):
            entry['jtms_branches'] = edata['jtms_branches']
        incoming.append(entry)
        if graph.nodes[pred].get('type') == NodeType.OPEN_QUESTION.value:
            related_dilemmas.append(pred)

    return {
        'node_id': resolved_id,
        'type': data.get('type', NodeType.CONCEPT.value),
        'status': data.get('status', 'active'),
        'content': data.get('content', ''),
        'confidence': float(data.get('confidence', 1.0)),
        'pinned': bool(data.get('pinned', False)),
        'decay_rate': data.get('decay_rate'),
        'is_apophatic_boundary': is_apophatic_node(graph, resolved_id),
        'provenance': prov.format(),
        'provenance_terms': prov.to_dict()['terms'],
        'manifestations': sorted(prov.variables),
        'degree': prov.degree,
        'total_support': prov.total_support,
        'historical_provenance': hist_prov.format() if not hist_prov.is_zero() else None,
        'source_confidences': data.get('source_confidences', {}),
        'sources': list(data.get('sources', [])),
        'jtms_justifications': list(data.get('jtms_justifications', [])),
        'incoming_relations': incoming,
        'outgoing_relations': outgoing,
        'related_dilemmas': sorted(set(related_dilemmas)),
    }
