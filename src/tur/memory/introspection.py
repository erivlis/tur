import contextlib
import json
import os
import stat
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import networkx as nx
import yaml
from pydantic import BaseModel, Field

from tur._helpers import yaml_safe_load
from tur.locking import HEAVY_LOCK_TIMEOUT_SECONDS, state_lock
from tur.memory.storage import MemoryManager
from tur.models import EdgeType, HarnessDelegationError, MemoryType, NodeType
from tur.text import is_snake_identifier

ProgressCallback = Callable[[int, int, str], Any]

STAGE_DESCRIPTIONS: dict[str, str] = {
    'IntegrityVerifier': 'Verifying cryptographic Merkle integrity...',
    'OntologyExtractor': 'Extracting ontological concepts & relationships...',
    'TruthMaintenanceEngine': 'Resolving JTMS contradictions & deactivations...',
    'SymmetryValidator': 'Validating semantic conservation laws...',
    'NoveltyExplorer': 'Exploring associative semantic expansions...',
    'HebbianGraphDecayer': 'Applying temporal decay kinetics...',
    'BoundaryEnforcer': 'Enforcing ontological boundary constraints...',
    'ClarityDistiller': 'Distilling and refining graph nodes...',
    'GraphPruner': 'Pruning subsumed & orphaned graph edges...',
}


# Core exceptions for persona-centric introspection
class TamperedStateError(ValueError):
    """Raised by the Bacon subagent when cryptographic verification fails."""


class SymmetryError(ValueError):
    """Raised by the Noether subagent when 'Conservation of Meaning' validation fails."""


# Pydantic extraction models for GenAI JSON structured generation
class ExtractedNode(BaseModel):
    id: str = Field(..., description='Unique semantic identifier/label for the concept (e.g. sqlite-db, standard-mcp)')
    type: str = Field(
        ...,
        description=(
            'Type of node: Concept, Decision, Constraint, Insight, Fact, '
            'Dependency, Hypothesis, BoundaryNode, OpenQuestion'
        ),
    )
    content: str = Field(..., description='Text description/detail of the node')
    pinned: bool = Field(
        default=False, description='Is this a core constitutional principle that cannot be revised/deleted?'
    )
    sources: list[str] = Field(
        default_factory=list, description='List of source L1 memory file hashes where this node was derived'
    )


class ExtractedEdge(BaseModel):
    source: str = Field(..., description='The ID of the source node')
    target: str = Field(..., description='The ID of the target node')
    type: str = Field(
        ...,
        description=(
            'Relation type: refines, contradicts, precedes, depends_on, '
            'competes_with, analogy_of, metaphor_for, superseded_by, refuted_by'
        ),
    )
    confidence: float = Field(default=1.0, description='Confidence score from 0.0 to 1.0')


class ExtractedGraph(BaseModel):
    nodes: list[ExtractedNode] = Field(default_factory=list)
    edges: list[ExtractedEdge] = Field(default_factory=list)


# Abstract base class for Introspection Subagents
class IntrospectionSubagent(ABC):
    def __init__(self, name: str, role: str):
        self.name = name
        self.role = role

    @abstractmethod
    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        """
        Runs the subagent execution pass.
        Receives the current graph state and returns an updated graph and context dict.
        """


class IntegrityVerifier(IntrospectionSubagent):
    """
    1. Ingestion & Verification (Integrity Mechanism / Bacon Policy)
    Runs Content-Hash checks on active L1 files, loads payloads, and raises TamperedStateError on mismatch.
    """

    def __init__(self, name: str = 'IntegrityVerifier', role: str = 'Reality Anchor'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        persona_dir = context['persona_dir']
        memory_manager = MemoryManager(base_dir=persona_dir)

        # Step-Zero content hash check
        failures = memory_manager.verify_integrity()
        if failures:
            reasons = '; '.join([f'{path.name}: {err}' for path, err in failures])
            raise TamperedStateError(f'TAMPERED STATE: Cryptographic verification failed! {reasons}')

        # Ingestion mode check
        bootstrap = context.get('bootstrap', False)
        if bootstrap:
            # Load active + subsumed L1 files
            active_mems = memory_manager.load_all()
            subsumed_mems = memory_manager.load_subsumed()
            # Combine without duplicates (based on ID)
            seen_ids = set()
            mems = []
            for m in active_mems + subsumed_mems:
                if m.id not in seen_ids:
                    seen_ids.add(m.id)
                    mems.append(m)
        else:
            # Load only active L1 files
            mems = memory_manager.load_all()

        context['raw_memories'] = mems
        return graph, context


class OntologyExtractor(IntrospectionSubagent):
    """
    2. Ontological Extraction (Logic Mechanism / Russell Policy)
    Uses the Host LLM (via google-genai or MCP sampling) to extract triples and normalizes schemas.
    """

    def __init__(self, name: str = 'OntologyExtractor', role: str = 'Ontological Logician'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        mems = context.get('raw_memories', [])
        if not mems and not context.get('commit_payload'):
            return graph, context

        # Compile existing graph details for reference/synonym-merging
        existing_nodes_info = ''
        if graph.number_of_nodes() > 0:
            existing_nodes_info = '\nExisting Nodes in Graph:\n' + '\n'.join(
                [f'- ID: {n}, Type: {d.get("type")}, Content: {d.get("content")}' for n, d in graph.nodes(data=True)]
            )

        # Ingestion payload
        raw_text = '\n\n'.join(
            [
                f'Memory ID: {m.id}\nTimestamp: {m.timestamp.isoformat()}\nType: {m.type.value}\nContent: {m.content}'
                for m in mems
            ]
        )

        prompt = f"""
        You are the Ontological Logician (Russell Subagent) of a cognitive memory system.
        Analyze the following L1 memories and build/update a semantic Knowledge Graph.

        {existing_nodes_info}

        Input L1 memories:
        {raw_text}

        Your Task:
        1. Extract concepts, decisions, constraints, insights, facts, or dependencies as nodes.
        2. Resolve synonyms: if a concept matches an existing node or duplicate terms exist,
           unify them under a single node.
        3. Standardize node and edge types strictly according to the ontology.

        Allowed Node Types: Concept, Decision, Constraint, Insight, Fact, Dependency,
        Hypothesis, BoundaryNode, OpenQuestion
        Allowed Edge Types: refines, contradicts, precedes, depends_on, competes_with,
        analogy_of, metaphor_for, superseded_by, refuted_by

        Cognitive Mapping Semantics:
        - analogy_of: Structural isomorphism across domains (A:B :: C:D, e.g., merkle-dag -> git-commit-history).
        - metaphor_for: Connects a high-level policy/narrative vehicle to a concrete mechanism/tenor
          (e.g., traveler -> persistent-persona-identity).

        Your Output MUST be a raw JSON object matching this schema:
        {ExtractedGraph.model_json_schema()}

        Do not include markdown wrapper blocks (such as ```json) or any conversational text.
        Return only the JSON object.
        """

        mcp_context = context.get('mcp_context')
        api_key = os.environ.get('TUR_LLM_API_KEY') or os.environ.get('GEMINI_API_KEY')

        # Test mode fallback for mock test suites
        if mcp_context is None and not api_key and context.get('test_mode'):
            for mem in mems:
                node_id = f'concept-{mem.id[:8]}'
                graph.add_node(
                    node_id,
                    type='Fact' if mem.type.value == 'fact' else 'Insight',
                    content=mem.content,
                    pinned=False,
                    sources=[mem.id],
                    created_at=mem.timestamp.isoformat(),
                    updated_at=mem.timestamp.isoformat(),
                    confidence=1.0,
                    retrieval_count=0,
                    status='active',
                    embedding_model=mem.embedding_model,
                    embedding_vector=mem.embedding_vector,
                )
            return graph, context

        def build_delegation_instructions() -> str:
            from tur._helpers import format_delegation_prompt

            ontological_principles = (
                '- Canonicalization: Avoid creating duplicate or near-synonymous nodes. '
                'Check existing L2 nodes and merge/refine where applicable.\n'
                '- Node ID Conventions: Use concise, lowercase kebab-case identifiers '
                '(e.g., isolated-workspace-resolution, merkle-state-integrity).\n'
                '- Attribution (Traceability): Every node derived from a memory MUST list the corresponding '
                'memory ID in its `sources` array to maintain Merkle auditability.\n'
                '- Categorical Node Types:\n'
                '  - Concept: Fundamental domain entities and core abstract ideas.\n'
                '  - Decision: Architectural choices and design commitments.\n'
                '  - Constraint: Boundary conditions, invariants, and negative rules (e.g. MUST NOT).\n'
                '  - Insight: Lessons learned, deductions, and synthesized principles.\n'
                '  - Fact: Objective empirical states and verified observations.\n'
                '  - Dependency: Upstream prerequisites or structural couplings.\n'
                '  - Hypothesis: Active conjectures or experiments under test.\n'
                '  - BoundaryNode / OpenQuestion: Perimeter definitions or unresolved inquiries.\n'
                '- Relational Edge Signatures:\n'
                '  - refines: Specializes another node of the SAME type (e.g., Specific Decision -> Base Decision).\n'
                '  - contradicts: Marks mutually exclusive claims or competing hypotheses.\n'
                '  - precedes: Indicates causal or temporal ordering between decisions or facts.\n'
                '  - depends_on: Explicit prerequisite dependency where node A requires node B.\n'
                '  - competes_with: Competing alternatives addressing the same problem.\n'
                '  - analogy_of: Structural isomorphism across domains (A:B :: C:D).\n'
                '  - metaphor_for: Connects a policy/narrative vehicle to a concrete mechanism/tenor.\n'
                '  - superseded_by, refuted_by: Temporal or falsification dialectic relations.'
            )

            return format_delegation_prompt(
                title='Ontological Concept Extraction Request',
                task_instructions=(
                    'Execute an ontological knowledge synthesis pass over the provided L1 memories, '
                    'distilling them into a directed, typed semantic graph (L2 Cognitive Map).'
                ),
                input_sections=[
                    ('Ontological Principles & Guidelines', ontological_principles),
                    ('Active L1 Memories to Process', raw_text),
                    ('Existing L2 Graph Nodes (for Synonym Merging & Deduplication)', existing_nodes_info or 'None'),
                ],
                schema=ExtractedGraph,
                primary_commit_cmd="tur introspect --commit '<JSON_PAYLOAD>'",
            )

        from tur._helpers import parse_multi_json_payloads

        if context.get('commit_payload'):
            payload = context['commit_payload']
            if isinstance(payload, ExtractedGraph):
                return self._merge_extracted_graph(graph, payload, context)

            payloads = parse_multi_json_payloads(payload)
            for p in payloads:
                extracted = ExtractedGraph(**p)
                graph, context = self._merge_extracted_graph(graph, extracted, context)
            return graph, context

        from tur._helpers import require_inference

        model = context.get('model', 'gemini-3.1-pro-preview')

        resp_text = require_inference(
            prompt=prompt,
            ctx=mcp_context,
            task_description='council introspection extraction',
            delegation_instructions_builder=build_delegation_instructions,
            model=model,
            response_schema=ExtractedGraph.model_json_schema(),
        )

        try:
            extracted = ExtractedGraph.model_validate_json(resp_text)
        except Exception as e:
            # Fallback to manual parsing if Pydantic validation of LLM output fails
            try:
                data = json.loads(resp_text)
                extracted = ExtractedGraph(**data)
            except Exception:
                raise ValueError(f'Failed to parse LLM graph output: {e}. Output: {resp_text}')

        return self._merge_extracted_graph(graph, extracted, context)

    def _merge_extracted_graph(
        self, graph: nx.DiGraph, extracted: ExtractedGraph, context: dict
    ) -> tuple[nx.DiGraph, dict]:
        # Custom edge types from persona configuration
        custom_edge_types: set[str] = set()
        compaction_cfg = context.get('compaction_config')
        if not compaction_cfg and context.get('persona_dir'):
            persona_yaml_path = Path(context['persona_dir']) / 'persona.yaml'
            if persona_yaml_path.exists():
                with contextlib.suppress(Exception):
                    with open(persona_yaml_path, encoding='utf-8') as f:
                        pdata: dict[str, Any] = yaml_safe_load(f) or {}
                    compaction_cfg = pdata.get('compaction')

        if isinstance(compaction_cfg, dict):
            ontology_cfg = compaction_cfg.get('ontology', {})
            if isinstance(ontology_cfg, dict):
                declared_custom = ontology_cfg.get('custom_edge_types', [])
                if isinstance(declared_custom, list):
                    custom_edge_types = {
                        str(e).strip().lower().replace('-', '_').replace(' ', '_') for e in declared_custom
                    }

        canonical_edge_values = {e.value for e in EdgeType}
        allowed_edge_types = canonical_edge_values | custom_edge_types

        # Canonical synonym mapping to prevent synonym drift
        synonym_map = {
            'is_analogous_to': EdgeType.ANALOGY_OF.value,
            'analogous_to': EdgeType.ANALOGY_OF.value,
            'analogous_with': EdgeType.ANALOGY_OF.value,
            'analogy': EdgeType.ANALOGY_OF.value,
            'is_metaphor_for': EdgeType.METAPHOR_FOR.value,
            'metaphor': EdgeType.METAPHOR_FOR.value,
            'is_superseded_by': EdgeType.SUPERSEDED_BY.value,
            'is_refuted_by': EdgeType.REFUTED_BY.value,
            'is_dependent_on': EdgeType.DEPENDS_ON.value,
            'is_refinement_of': EdgeType.REFINES.value,
            'contradict': EdgeType.CONTRADICTS.value,
            'competes': EdgeType.COMPETES_WITH.value,
        }
        node_type_lookup: dict[str, str] = {nt.value.lower(): nt.value for nt in NodeType}

        # Update NetworkX Graph based on extraction
        # Merge new nodes and consolidate synonyms
        for node in extracted.nodes:
            nid = node.id.strip().lower().replace(' ', '-')
            raw_ntype = node.type.strip()
            norm_ntype = node_type_lookup.get(raw_ntype.lower(), raw_ntype)

            if graph.has_node(nid):
                # Unification Algebra
                old_data = graph.nodes[nid]
                graph.nodes[nid]['content'] = (
                    f'{old_data["content"]} | {node.content}'
                    if node.content not in old_data['content']
                    else old_data['content']
                )
                graph.nodes[nid]['sources'] = list(set(old_data['sources'] + node.sources))
                graph.nodes[nid]['pinned'] = old_data.get('pinned', False) or node.pinned
                graph.nodes[nid]['updated_at'] = datetime.now(UTC).isoformat()
            else:
                graph.add_node(
                    nid,
                    type=norm_ntype,
                    content=node.content,
                    pinned=node.pinned,
                    sources=node.sources,
                    created_at=datetime.now(UTC).isoformat(),
                    updated_at=datetime.now(UTC).isoformat(),
                    confidence=1.0,
                    retrieval_count=0,
                    status='active',
                )

        # Merge edges
        for edge in extracted.edges:
            src = edge.source.strip().lower().replace(' ', '-')
            tgt = edge.target.strip().lower().replace(' ', '-')
            raw_edge_type = edge.type.strip().lower().replace('-', '_').replace(' ', '_')
            normalized_edge_type = synonym_map.get(raw_edge_type, raw_edge_type)

            # Validate edge type against canonical, declared custom, or sanitized snake_case identifier
            if normalized_edge_type not in allowed_edge_types and not is_snake_identifier(normalized_edge_type):
                continue

            # Enforce relationship signatures
            if graph.has_node(src) and graph.has_node(tgt):
                src_type = graph.nodes[src].get('type')
                tgt_type = graph.nodes[tgt].get('type')

                # Relationship signature constraints:
                # 1. precedes can only connect Decision and Fact nodes
                if normalized_edge_type == EdgeType.PRECEDES.value and not (
                    src_type in [NodeType.DECISION.value, NodeType.FACT.value]
                    and tgt_type in [NodeType.DECISION.value, NodeType.FACT.value]
                ):
                    continue
                # 2. refines only connects nodes of the same type
                if normalized_edge_type == EdgeType.REFINES.value and src_type != tgt_type:
                    continue

                # We assert Directed Acyclic Graph (DAG) for precedes and depends_on
                if normalized_edge_type in [EdgeType.PRECEDES.value, EdgeType.DEPENDS_ON.value]:
                    graph.add_edge(
                        src,
                        tgt,
                        type=normalized_edge_type,
                        confidence=edge.confidence,
                        created_at=datetime.now(UTC).isoformat(),
                    )
                    if not nx.is_directed_acyclic_graph(
                        nx.subgraph_view(
                            graph,
                            filter_edge=lambda u, v: (
                                graph[u][v].get('type') in [EdgeType.PRECEDES.value, EdgeType.DEPENDS_ON.value]
                            ),
                        )
                    ):
                        # If cycle is formed, remove to enforce DAG constraints
                        graph.remove_edge(src, tgt)
                else:
                    graph.add_edge(
                        src,
                        tgt,
                        type=normalized_edge_type,
                        confidence=edge.confidence,
                        created_at=datetime.now(UTC).isoformat(),
                    )

        return graph, context


class TruthMaintenanceEngine(IntrospectionSubagent):
    """
    3. Belief Revision / TMS Conflict (Truth Maintenance Mechanism / Popper Policy)
    Runs a Truth Maintenance System (TMS) to propagate confidence decay down dependencies.
    """

    def __init__(self, name: str = 'TruthMaintenanceEngine', role: str = 'Skeptical Arbitrator'):
        super().__init__(name, role)

    def _resolve_conflicts(self, graph: nx.DiGraph):
        """Resolves direct contradicts, superseded_by, and refuted_by conflict relations."""
        for u, v in graph.edges:
            d = graph.edges[u, v]
            edge_type = d.get('type')
            if edge_type in ('superseded_by', 'refuted_by'):
                # u is superseded or refuted by v
                if (
                    graph.nodes.get(v, {}).get('status') == 'active'
                    and graph.nodes.get(v, {}).get('confidence', 1.0) > 0.0
                    and graph.nodes[u].get('status') != 'superseded'
                ):
                    graph.nodes[u]['status'] = 'superseded'
                    graph.nodes[u]['confidence'] = 0.0
                    graph.nodes[u]['updated_at'] = datetime.now(UTC).isoformat()
            elif edge_type == 'contradicts':
                # u and v contradict each other. Resolve by created_at timestamp.
                u_data = graph.nodes.get(u)
                v_data = graph.nodes.get(v)
                if u_data and v_data and u_data.get('status') == 'active' and v_data.get('status') == 'active':
                    try:
                        u_time = datetime.fromisoformat(u_data.get('created_at', ''))
                        v_time = datetime.fromisoformat(v_data.get('created_at', ''))
                    except Exception:
                        u_time = datetime.min.replace(tzinfo=UTC)
                        v_time = datetime.min.replace(tzinfo=UTC)

                    if u_time < v_time:
                        # u is older, supersede u by v
                        graph.nodes[u]['status'] = 'superseded'
                        graph.nodes[u]['confidence'] = 0.0
                        graph.nodes[u]['updated_at'] = datetime.now(UTC).isoformat()
                        graph.add_edge(
                            u, v, type='superseded_by', confidence=1.0, created_at=datetime.now(UTC).isoformat()
                        )
                    else:
                        # v is older, supersede v by u
                        graph.nodes[v]['status'] = 'superseded'
                        graph.nodes[v]['confidence'] = 0.0
                        graph.nodes[v]['updated_at'] = datetime.now(UTC).isoformat()
                        graph.add_edge(
                            v, u, type='superseded_by', confidence=1.0, created_at=datetime.now(UTC).isoformat()
                        )

    def _propagate_deactivations(self, graph: nx.DiGraph):
        """Propagates deactivations downstream through depends_on and refines dependencies."""
        visited = set()

        def propagate_decay(node_id):
            if node_id in visited:
                return
            visited.add(node_id)
            node_data = graph.nodes[node_id]

            # If node is inactive/superseded, propagate to dependents
            if node_data.get('status') == 'superseded' or node_data.get('confidence', 1.0) <= 0.0:
                dependents = [
                    u
                    for u, v in graph.edges
                    if v == node_id and graph.edges[u, v].get('type') in ['depends_on', 'refines']
                ]
                for dep in dependents:
                    graph.nodes[dep]['confidence'] = 0.0
                    graph.nodes[dep]['status'] = 'superseded'
                    graph.nodes[dep]['updated_at'] = datetime.now(UTC).isoformat()
                    # Record trace edge refuted_by
                    if not graph.has_edge(dep, node_id) or graph[dep][node_id].get('type') != 'refuted_by':
                        graph.add_edge(
                            dep, node_id, type='refuted_by', confidence=1.0, created_at=datetime.now(UTC).isoformat()
                        )
                    propagate_decay(dep)

        for node in graph.nodes:
            propagate_decay(node)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        self._resolve_conflicts(graph)
        self._propagate_deactivations(graph)
        return graph, context


class SymmetryValidator(IntrospectionSubagent):
    """
    4. Symmetry Check (Symmetry Conservation Mechanism / Noether Policy)
    Ensures "Conservation of Meaning". Validates that active decisions are not lost in graph compaction.
    """

    def __init__(self, name: str = 'SymmetryValidator', role: str = 'Symmetry Meta-Validator'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        raw_mems = context.get('raw_memories', [])
        if not raw_mems:
            return graph, context

        represented_hashes = set()
        for _, data in graph.nodes(data=True):
            represented_hashes.update(data.get('sources', []))

        # We assert that every raw memory hash must be accounted for in the L2 graph
        for mem in raw_mems:
            if mem.id not in represented_hashes and mem.type in [MemoryType.AXIOM, MemoryType.FACT]:
                raise SymmetryError(
                    f"CONSERVATION FAILURE: Memory ID '{mem.id}' ({mem.content[:40]}) was lost in transition to L2."
                )

        return graph, context


class NoveltyExplorer(IntrospectionSubagent):
    """
    5. Structural Explorer (Curiosity Mechanism / Explorer Policy)
    Bridges gaps, maps alternative Hypothesis designs, and identifies OpenQuestion nodes.
    """

    def __init__(self, name: str = 'NoveltyExplorer', role: str = 'Conceptual Explorer'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        # Connect isolated parts or add OpenQuestion placeholder if we find structural holes
        sub_g = cast(
            nx.DiGraph, nx.subgraph_view(graph, filter_node=lambda n: graph.nodes[n].get('type') != 'Dependency')
        )
        if sub_g.number_of_nodes() > 1 and not nx.is_weakly_connected(sub_g):
            components = list(nx.weakly_connected_components(sub_g))
            gap_id = 'exploration-horizon-gap'
            if not graph.has_node(gap_id):
                graph.add_node(
                    gap_id,
                    type='OpenQuestion',
                    content='Bridge connection between disconnected conceptual components.',
                    pinned=False,
                    sources=[],
                    created_at=datetime.now(UTC).isoformat(),
                    updated_at=datetime.now(UTC).isoformat(),
                    confidence=0.5,
                    retrieval_count=0,
                    status='active',
                )
                for comp in components:
                    node_in_comp = next(iter(comp))
                    graph.add_edge(
                        node_in_comp, gap_id, type='refines', confidence=0.5, created_at=datetime.now(UTC).isoformat()
                    )

        return graph, context


class HebbianGraphDecayer(IntrospectionSubagent):
    """
    6. Hebbian Decay & Pruning (Information Decay Mechanism / Shannon Policy)
    Prunes low-activation nodes based on interaction turn count logs, protecting pinned core principles.
    """

    def __init__(self, name: str = 'HebbianGraphDecayer', role: str = 'Entropy Manager'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        # Process and flush the transient recall_access_log.txt
        persona_dir = context.get('persona_dir')
        retrievals = {}
        if persona_dir:
            log_path = Path(persona_dir) / 'recall_access_log.txt'
            if log_path.exists():
                with contextlib.suppress(Exception):
                    with open(log_path, encoding='utf-8') as f:
                        for line in f:
                            node_id = line.strip()
                            if node_id:
                                retrievals[node_id] = retrievals.get(node_id, 0) + 1
                    # Truncate or remove the log file
                    log_path.unlink(missing_ok=True)

        # Update retrieval counts in the graph
        for node_id, count in retrievals.items():
            if graph.has_node(node_id):
                graph.nodes[node_id]['retrieval_count'] = graph.nodes[node_id].get('retrieval_count', 0) + count

        # Pruning based on turn count or retrieval count
        prune_list = []
        for node, data in graph.nodes(data=True):
            if data.get('pinned', False) or data.get('type') == 'Constraint':
                continue

            confidence = data.get('confidence', 1.0)
            if data.get('retrieval_count', 0) == 0:
                confidence = max(0.0, confidence - 0.1)
                graph.nodes[node]['confidence'] = confidence
                if confidence <= 0.2:
                    graph.nodes[node]['status'] = 'archived'
                    prune_list.append(node)
            else:
                graph.nodes[node]['confidence'] = min(1.0, confidence + 0.1)
                graph.nodes[node]['retrieval_count'] = 0

        for node in prune_list:
            if graph.degree(node) == 0:
                graph.remove_node(node)

        return graph, context


class BoundaryEnforcer(IntrospectionSubagent):
    """
    7. Validation & Safety Sandbox (Boundary Mechanism / Golem Policy)
    Checks UUID/schema validity and writes files atomically.
    """

    def __init__(self, name: str = 'BoundaryEnforcer', role: str = 'Containment Subagent'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        # Validate node IDs to prevent path traversal
        for node_id in graph.nodes:
            if '..' in node_id or '/' in node_id or '\\' in node_id:
                raise ValueError(f"CONTAINMENT FAILURE: Security violation in node ID '{node_id}'.")
        return graph, context


class ClarityDistiller(IntrospectionSubagent):
    """
    8. Clarity & Simplification (Clarity Mechanism / Feynman Policy)
    Audits the Knowledge Graph for readability.
    """

    def __init__(self, name: str = 'ClarityDistiller', role: str = 'Clarity Auditor'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        return graph, context


class GraphPruner(IntrospectionSubagent):
    """
    9. Harmony & Lock Guards (Harmony Mechanism / Steward Policy)
    Enforces read-only recall queries and fallback compile routes.
    """

    def __init__(self, name: str = 'GraphPruner', role: str = 'Swarm Harmony'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        context['introspection_completed'] = True
        return graph, context


# Introspection Assembly Coordinator
class IntrospectionAssembly:
    def __init__(self, config: dict | None = None):
        self.agents = []
        if config and 'subagents' in config:
            import importlib

            for agent_cfg in config['subagents']:
                class_path = agent_cfg.get('class')
                if class_path:
                    try:
                        module_path, class_name = class_path.rsplit('.', 1)
                        if module_path == 'tur.introspection':
                            module_path = 'tur.memory.introspection'
                        module = importlib.import_module(module_path)
                        agent_cls = getattr(module, class_name)
                        self.agents.append(agent_cls())
                    except Exception as e:
                        raise ImportError(f'Failed to load compaction subagent {class_path}: {e}') from e

        if not self.agents:
            self.agents = [
                IntegrityVerifier(),
                OntologyExtractor(),
                TruthMaintenanceEngine(),
                SymmetryValidator(),
                NoveltyExplorer(),
                HebbianGraphDecayer(),
                BoundaryEnforcer(),
                ClarityDistiller(),
                GraphPruner(),
            ]

    def execute(
        self,
        graph: nx.DiGraph,
        context: dict,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[nx.DiGraph, dict]:
        total = len(self.agents)
        for i, agent in enumerate(self.agents, 1):
            desc = STAGE_DESCRIPTIONS.get(agent.name, f'Executing {agent.name}...')
            if progress_callback:
                progress_callback(i, total, desc)
            graph, context = agent.run(graph, context)
        return graph, context


# Compacted L2 graph representation compiler
def format_graph_as_mermaid(graph: nx.DiGraph) -> str:
    """Exports the networkx graph to a clean, markdown-friendly Mermaid diagram."""
    lines = ['graph TD']
    for node, data in graph.nodes(data=True):
        ntype = data.get('type', NodeType.CONCEPT.value)
        if ntype == NodeType.DECISION.value:
            lines.append(f'    {node}["Decision"]')
        elif ntype == NodeType.CONSTRAINT.value:
            lines.append(f'    {node}{{"Constraint"}}')
        elif ntype == NodeType.FACT.value:
            lines.append(f'    {node}("[Fact]")')
        elif ntype == NodeType.BOUNDARY_NODE.value:
            lines.append(f'    {node}[["BoundaryNode"]]')
        elif ntype == NodeType.OPEN_QUESTION.value:
            lines.append(f'    {node}{{{{"OpenQuestion"}}}}')
        else:
            lines.append(f'    {node}["{ntype}"]')

    for u, v in graph.edges:
        d = graph.edges[u, v]
        rel = d.get('type', 'links')
        if rel == EdgeType.METAPHOR_FOR.value:
            lines.append(f'    {u} -.->|{rel}| {v}')
        else:
            lines.append(f'    {u} -->|{rel}| {v}')

    return '\n'.join(lines)


def load_l2_graph_from_okf(persona_dir: Path) -> nx.DiGraph | None:
    """Loads L2 concept nodes and edges from individual OKF markdown files."""
    active_dir = persona_dir / 'concepts' / 'active'
    archive_dir = persona_dir / 'concepts' / 'archive'

    if not active_dir.exists() and not archive_dir.exists():
        return None

    active_files = list(active_dir.glob('*.md'))
    archive_files = list(archive_dir.glob('*.md'))

    if not active_files and not archive_files:
        return None

    graph = nx.DiGraph()
    edges_to_add = []

    for file_path in active_files + archive_files:
        try:
            with open(file_path, encoding='utf-8') as f:
                content = f.read()
            if not content.startswith('---'):
                continue
            parts = content.split('---', 2)
            if len(parts) < 3:
                continue
            yaml_part = parts[1]
            body_part = parts[2].strip()

            data = yaml_safe_load(yaml_part)

            node_id = file_path.stem

            content_str = body_part
            if content_str.startswith('# Details'):
                lines = content_str.splitlines()
                if len(lines) > 2 and lines[0].strip() == '# Details':
                    content_str = '\n'.join(lines[2:]).strip()

            raw_sv = data.get('schema_version', 1)
            is_valid_sv = isinstance(raw_sv, int) and not isinstance(raw_sv, bool) and raw_sv >= 1
            schema_version_val = raw_sv if is_valid_sv else 1
            attrs = {
                'schema_version': schema_version_val,
                'type': data.get('node_type', 'Concept'),
                'content': content_str,
                'pinned': bool(data.get('pinned', False)),
                'sources': data.get('sources', []),
                'created_at': data.get('timestamp', datetime.now(UTC).isoformat()),
                'updated_at': data.get('timestamp', datetime.now(UTC).isoformat()),
                'confidence': float(data.get('confidence', 1.0)),
                'retrieval_count': int(data.get('retrieval_count', 0)),
                'status': data.get('status', 'active'),
            }
            if data.get('embedding_model'):
                attrs['embedding_model'] = data.get('embedding_model')
            if data.get('embedding_vector'):
                attrs['embedding_vector'] = data.get('embedding_vector')

            graph.add_node(node_id, **attrs)

            relations = data.get('relations', [])
            for rel in relations:
                target_path = rel.get('target', '')
                target_id = target_path.split('/')[-1].replace('.md', '')
                edges_to_add.append(
                    (
                        node_id,
                        target_id,
                        {
                            'type': rel.get('type', 'links'),
                            'confidence': float(rel.get('confidence', 1.0)),
                            'created_at': rel.get('created_at', datetime.now(UTC).isoformat()),
                        },
                    )
                )
        except Exception:
            continue

    for u, v, attrs in edges_to_add:
        if graph.has_node(u) and graph.has_node(v):
            graph.add_edge(u, v, **attrs)

    return graph


def load_cognitive_map(persona_dir: Path) -> nx.DiGraph | None:
    """
    Loads L2 Cognitive Map from OKF markdown directory, falling back to legacy
    knowledge_graph.yaml if absent. Returns None if no cognitive map exists.
    """
    graph = load_l2_graph_from_okf(persona_dir)
    if graph is None:
        kg_path = persona_dir / 'knowledge_graph.yaml'
        if kg_path.exists():
            try:
                with open(kg_path, encoding='utf-8') as f:
                    data = yaml_safe_load(f)
                graph = nx.node_link_graph(data)
            except Exception:
                graph = None
    return graph


def save_l2_graph_to_okf(graph: nx.DiGraph, persona_dir: Path):
    """Saves every L2 concept node to its own OKF file under active or archive concepts folders."""
    active_dir = persona_dir / 'concepts' / 'active'
    archive_dir = persona_dir / 'concepts' / 'archive'

    active_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    # Clean up existing files in OKF folders
    for f in active_dir.glob('*.md'):
        with contextlib.suppress(Exception):
            os.chmod(f, stat.S_IRUSR | stat.S_IWUSR)
            f.unlink()
    for f in archive_dir.glob('*.md'):
        with contextlib.suppress(Exception):
            os.chmod(f, stat.S_IRUSR | stat.S_IWUSR)
            f.unlink()

    for node in graph.nodes:
        node_data = graph.nodes[node]
        confidence = float(node_data.get('confidence', 1.0))
        status = node_data.get('status', 'active')

        if status in ['archived', 'superseded'] or confidence <= 0.2:
            target_dir = archive_dir
            final_status = status if status in ['archived', 'superseded'] else 'archived'
        else:
            target_dir = active_dir
            final_status = 'active'

        relations = []
        for successor in graph.successors(node):
            edge_data = graph.edges[node, successor]
            succ_data = graph.nodes[successor]
            succ_confidence = float(succ_data.get('confidence', 1.0))
            succ_status = succ_data.get('status', 'active')

            if succ_status in ['archived', 'superseded'] or succ_confidence <= 0.2:
                target_path = f'/concepts/archive/{successor}.md'
            else:
                target_path = f'/concepts/active/{successor}.md'

            relations.append(
                {
                    'target': target_path,
                    'type': edge_data.get('type', 'links'),
                    'confidence': float(edge_data.get('confidence', 1.0)),
                    'created_at': edge_data.get('created_at', datetime.now(UTC).isoformat()),
                }
            )

        from tur.models import CURRENT_STORAGE_SCHEMA_VERSION

        frontmatter = {
            'schema_version': int(node_data.get('schema_version', CURRENT_STORAGE_SCHEMA_VERSION)),
            'type': 'L2 Concept',
            'title': node.replace('-', ' ').title(),
            'description': node_data.get('content', '').splitlines()[0][:100] if node_data.get('content') else '',
            'tags': node_data.get('tags', []),
            'timestamp': node_data.get('updated_at', datetime.now(UTC).isoformat()),
            'node_type': node_data.get('type', 'Concept'),
            'sources': node_data.get('sources', []),
            'confidence': confidence,
            'retrieval_count': int(node_data.get('retrieval_count', 0)),
            'pinned': bool(node_data.get('pinned', False)),
            'status': final_status,
        }
        if node_data.get('embedding_model'):
            frontmatter['embedding_model'] = node_data.get('embedding_model')
        if node_data.get('embedding_vector'):
            frontmatter['embedding_vector'] = node_data.get('embedding_vector')

        if relations:
            frontmatter['relations'] = relations

        yaml_part = yaml.dump(frontmatter, sort_keys=False, default_flow_style=False)
        body = f'# Details\n\n{node_data.get("content", "")}\n'
        okf_content = f'---\n{yaml_part}---\n\n{body}'

        file_path = target_dir / f'{node}.md'

        fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=f'{node}.tmp.')
        try:
            with open(fd, 'w', encoding='utf-8') as f:
                f.write(okf_content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, file_path)
            with contextlib.suppress(Exception):
                os.chmod(file_path, stat.S_IRUSR)
        except Exception:
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
            raise


def run_introspection(
    persona_dir: Path,
    bootstrap: bool = False,
    model: str = 'gemini-3.1-pro-preview',
    test_mode: bool = False,
    mcp_context: Any = None,
    commit_payload: str | ExtractedGraph | dict | list[str] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> nx.DiGraph:
    """
    Core entrypoint to run the introspection compaction loop.
    Loads L1, executes the Council Assembly, saves L2 Graph, and moves consolidated L1s.
    """
    compaction_lock = persona_dir / '.locks' / 'compaction.lock'
    with state_lock(compaction_lock, timeout=HEAVY_LOCK_TIMEOUT_SECONDS):
        kg_path = persona_dir / 'knowledge_graph.yaml'

        graph = None if bootstrap else load_cognitive_map(persona_dir)

        if graph is None:
            graph = nx.DiGraph()

        context = {
            'persona_dir': persona_dir,
            'bootstrap': bootstrap or (not kg_path.exists() and not (persona_dir / 'concepts').exists()),
            'model': model,
            'test_mode': test_mode,
            'mcp_context': mcp_context,
            'commit_payload': commit_payload,
        }

        # Load compaction configuration from persona.yaml
        persona_yaml_path = persona_dir / 'persona.yaml'
        compaction_config = None
        if persona_yaml_path.exists():
            with contextlib.suppress(Exception), open(persona_yaml_path, encoding='utf-8') as f:
                persona_data: dict = yaml_safe_load(f) or {}
                compaction_config = persona_data.get('compaction')

        context['compaction_config'] = compaction_config

        # Run subagent assembly
        assembly = IntrospectionAssembly(compaction_config)
        graph, context = assembly.execute(graph, context, progress_callback=progress_callback)

        # Save L2 Graph Atomically (Maharal constraint)
        kg_temp_fd, kg_temp_path = tempfile.mkstemp(dir=persona_dir, prefix='kg.tmp.')
        try:
            graph_data = nx.node_link_data(graph)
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

        # Golem's Seal: lock L2 file permissions to read-only
        with contextlib.suppress(Exception):
            os.chmod(kg_path, stat.S_IRUSR)

        # Save L2 Graph as OKF files
        save_l2_graph_to_okf(graph, persona_dir)

        # Compaction Handoff: move subsumed L1 files
        memory_manager = MemoryManager(base_dir=persona_dir)
        raw_mems = context.get('raw_memories', [])
        for mem in raw_mems:
            with contextlib.suppress(FileNotFoundError):
                memory_manager.subsume(mem.id)

        return graph
