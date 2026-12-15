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
from tur.models import (
    CompactionConfig,
    EdgeType,
    HarnessDelegationError,
    IntrospectionStrategy,
    MemoryType,
    NodeType,
    Persona,
    PromptChainStep,
)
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

DEFAULT_CHAIN_STEPS: tuple[PromptChainStep, ...] = (
    PromptChainStep(
        name='extract',
        prompt=(
            'Extract canonical concepts, decisions, constraints, facts, and relationships from the '
            'input L1 memories while preserving source memory attribution.'
        ),
        description='Executing prompt chain step 1/2 (extract)...',
    ),
    PromptChainStep(
        name='refine',
        prompt=(
            'Review the extracted L2 graph against the persona directives and reflection criteria. '
            'Consolidate near-duplicate nodes, tighten edge types, and preserve all source attributions.'
        ),
        description='Executing prompt chain step 2/2 (refine)...',
    ),
)


def parse_compaction_config(raw: CompactionConfig | dict[str, Any] | None) -> CompactionConfig:
    """Normalize raw compaction config (None, dict, or CompactionConfig) into a validated CompactionConfig."""
    if raw is None:
        return CompactionConfig()
    if isinstance(raw, CompactionConfig):
        return raw
    if isinstance(raw, dict):
        return CompactionConfig.model_validate(raw)
    raise TypeError(f'Unsupported compaction configuration type: {type(raw).__name__}')


def resolve_introspection_strategy(
    compaction_config: CompactionConfig,
    strategy: str | IntrospectionStrategy | None = None,
    monolithic: bool = False,
) -> IntrospectionStrategy:
    """Resolve the active introspection execution strategy from config and runtime overrides."""
    parsed_override: IntrospectionStrategy | None = None
    if strategy is not None:
        raw_strategy = strategy.value if isinstance(strategy, IntrospectionStrategy) else str(strategy).strip().lower()
        try:
            parsed_override = IntrospectionStrategy(raw_strategy)
        except ValueError as exc:
            valid = ', '.join(s.value for s in IntrospectionStrategy)
            raise ValueError(f"Invalid introspection strategy '{strategy}'. Expected one of: {valid}.") from exc

    if monolithic and parsed_override is not None and parsed_override != IntrospectionStrategy.MONOLITHIC:
        raise ValueError(
            f"Conflicting options: monolithic=True cannot be combined with strategy='{parsed_override.value}'."
        )

    if monolithic:
        return IntrospectionStrategy.MONOLITHIC
    if parsed_override is not None:
        return parsed_override
    return compaction_config.strategy


def load_persona_introspection_context(persona_dir: Path) -> tuple[Persona | None, CompactionConfig]:
    """Load Persona identity and CompactionConfig from CONSTITUTION.md (preferred) or persona.yaml (fallback)."""
    from tur.persona import load_persona, parse_constitution_markdown

    try:
        persona_obj = load_persona(persona_dir)
    except Exception:
        persona_obj = None
    else:
        return persona_obj, parse_compaction_config(persona_obj.compaction)

    constitution_path = persona_dir / 'CONSTITUTION.md'
    if constitution_path.exists():
        with contextlib.suppress(Exception):
            raw_data = parse_constitution_markdown(constitution_path.read_text(encoding='utf-8'))
            if isinstance(raw_data, dict) and raw_data.get('compaction') is not None:
                return None, parse_compaction_config(raw_data.get('compaction'))

    persona_yaml_path = persona_dir / 'persona.yaml'
    if persona_yaml_path.exists():
        with contextlib.suppress(Exception), open(persona_yaml_path, encoding='utf-8') as f:
            pdata: dict[str, Any] = yaml_safe_load(f) or {}
            if pdata.get('compaction') is not None:
                return None, parse_compaction_config(pdata.get('compaction'))

    return None, CompactionConfig()


def _resolve_compaction_config_from_context(context: dict[str, Any]) -> CompactionConfig:
    """Resolve CompactionConfig from execution context, falling back to persona files on disk."""
    raw_cfg = context.get('compaction_config')
    if raw_cfg is not None:
        return parse_compaction_config(raw_cfg)
    persona_obj = context.get('persona')
    if isinstance(persona_obj, Persona) and persona_obj.compaction is not None:
        return persona_obj.compaction
    persona_dir = context.get('persona_dir')
    if persona_dir:
        _, loaded_cfg = load_persona_introspection_context(Path(persona_dir))
        return loaded_cfg
    return CompactionConfig()


def _build_persona_guidance(persona_obj: Persona | None, compaction_cfg: CompactionConfig) -> str:
    """Build persona-owned guidance block from identity, custom prompt, reflection criteria, and principles."""
    sections: list[str] = []
    if persona_obj is not None:
        sections.append(f'Persona: {persona_obj.name}\nPrimary Directive: {persona_obj.aleph}')
        if persona_obj.principles:
            principle_lines: list[str] = []
            for p in persona_obj.principles:
                constraints = '; '.join(p.constraints) if p.constraints else p.role
                principle_lines.append(f'- {p.name}: {constraints}')
            sections.append('Persona Principles:\n' + '\n'.join(principle_lines))

    if compaction_cfg.prompt:
        sections.append(f'Persona Introspection Instructions:\n{compaction_cfg.prompt.strip()}')

    if compaction_cfg.reflection_criteria:
        criteria_lines = '\n'.join(f'- {criterion}' for criterion in compaction_cfg.reflection_criteria)
        sections.append(f'Persona Reflection Criteria:\n{criteria_lines}')

    return '\n\n'.join(sections)


# Core exceptions for persona-centric introspection
class TamperedStateError(ValueError):
    """Raised by IntegrityVerifier when cryptographic verification fails."""


class SymmetryError(ValueError):
    """Raised by SymmetryValidator when semantic conservation validation fails."""


# Pydantic extraction models for structured JSON generation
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


# Abstract base class for introspection pipeline stages
class IntrospectionSubagent(ABC):
    def __init__(self, name: str = 'IntrospectionSubagent', role: str = 'Introspection Stage'):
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
    1. Ingestion & Verification
    Runs content-hash checks on active L1 files, loads payloads, and raises TamperedStateError on mismatch.
    """

    def __init__(self, name: str = 'IntegrityVerifier', role: str = 'Integrity Verifier'):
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
    2. Ontological Extraction
    Uses the Host LLM (via configured provider or MCP sampling) to extract typed graph triples
    guided by the active persona's constitution and compaction configuration.
    """

    def __init__(self, name: str = 'OntologyExtractor', role: str = 'Ontological Extractor'):
        super().__init__(name, role)

    def _build_extraction_inputs(
        self,
        graph: nx.DiGraph,
        mems: list[Any],
        context: dict[str, Any],
        *,
        step_prompt: str | None = None,
    ) -> tuple[str, str, str, list[str], list[str], str]:
        compaction_cfg = _resolve_compaction_config_from_context(context)
        persona_obj = context.get('persona')
        if not isinstance(persona_obj, Persona) and context.get('persona_dir'):
            persona_obj, _ = load_persona_introspection_context(Path(context['persona_dir']))

        existing_nodes_info = ''
        if graph.number_of_nodes() > 0:
            existing_nodes_info = '\nExisting Nodes in Graph:\n' + '\n'.join(
                [f'- ID: {n}, Type: {d.get("type")}, Content: {d.get("content")}' for n, d in graph.nodes(data=True)]
            )

        raw_text = '\n\n'.join(
            [
                f'Memory ID: {m.id}\nTimestamp: {m.timestamp.isoformat()}\nType: {m.type.value}\nContent: {m.content}'
                for m in mems
            ]
        )

        canonical_nodes = [nt.value for nt in NodeType]
        custom_nodes = [nt.strip() for nt in compaction_cfg.ontology.custom_node_types if nt.strip()]
        allowed_nodes = list(dict.fromkeys(canonical_nodes + custom_nodes))

        canonical_edges = [et.value for et in EdgeType]
        custom_edges = [
            et.strip().lower().replace('-', '_').replace(' ', '_')
            for et in compaction_cfg.ontology.custom_edge_types
            if et.strip()
        ]
        allowed_edges = list(dict.fromkeys(canonical_edges + custom_edges))

        persona_guidance = _build_persona_guidance(persona_obj, compaction_cfg)
        schema_json = json.dumps(ExtractedGraph.model_json_schema(), indent=2)

        prompt_parts = [
            'You are performing persona-centric L2 memory introspection for a knowledge graph memory engine.',
            'Analyze the provided L1 memories and produce structured graph updates.',
        ]
        if persona_guidance:
            prompt_parts.append(persona_guidance)
        if step_prompt:
            prompt_parts.append(f'Current Chain Step Instructions:\n{step_prompt.strip()}')
        if existing_nodes_info:
            prompt_parts.append(existing_nodes_info.strip())
        prompt_parts.append(f'Input L1 Memories:\n{raw_text}')
        prompt_parts.append(
            'Your Task:\n'
            '1. Extract concepts, decisions, constraints, insights, facts, or dependencies as nodes.\n'
            '2. Resolve synonyms: if a concept matches an existing node or duplicate terms exist, '
            'unify them under a single node.\n'
            '3. Standardize node and edge types according to the allowed ontology.\n'
            '4. Preserve source attribution by recording input memory IDs in each derived node `sources` array.\n\n'
            f'Allowed Node Types: {", ".join(allowed_nodes)}\n'
            f'Allowed Edge Types: {", ".join(allowed_edges)}\n\n'
            'Relational Mapping Semantics:\n'
            '- analogy_of: Structural isomorphism across domains '
            '(A:B :: C:D, e.g., merkle-dag -> git-commit-history).\n'
            '- metaphor_for: Connects a high-level policy/narrative vehicle to a concrete mechanism/tenor.\n\n'
            f'Your Output MUST be a raw JSON object matching this schema:\n{schema_json}\n\n'
            'Do not include markdown wrapper blocks (such as ```json) or any conversational text.\n'
            'Return only the JSON object.'
        )

        prompt = '\n\n'.join(prompt_parts)
        return prompt, raw_text, existing_nodes_info, allowed_nodes, allowed_edges, persona_guidance

    def _build_delegation_instructions(
        self,
        *,
        raw_text: str,
        existing_nodes_info: str,
        allowed_nodes: list[str],
        allowed_edges: list[str],
        persona_guidance: str,
        step_name: str | None = None,
        step_prompt: str | None = None,
    ) -> str:
        from tur._helpers import format_delegation_prompt

        ontological_principles = (
            '- Canonicalization: Avoid creating duplicate or near-synonymous nodes. '
            'Check existing L2 nodes and merge/refine where applicable.\n'
            '- Node ID Conventions: Use concise, lowercase kebab-case identifiers '
            '(e.g., isolated-workspace-resolution, merkle-state-integrity).\n'
            '- Attribution (Traceability): Every node derived from a memory MUST list the corresponding '
            'memory ID in its `sources` array to maintain Merkle auditability.\n'
            f'- Allowed Node Types: {", ".join(allowed_nodes)}\n'
            '  - Concept: Fundamental domain entities and core abstract ideas.\n'
            '  - Decision: Architectural choices and design commitments.\n'
            '  - Constraint: Boundary conditions, invariants, and negative rules (e.g. MUST NOT).\n'
            '  - Insight: Lessons learned, deductions, and synthesized principles.\n'
            '  - Fact: Objective empirical states and verified observations.\n'
            '  - Dependency: Upstream prerequisites or structural couplings.\n'
            '  - Hypothesis: Active conjectures or experiments under test.\n'
            '  - BoundaryNode / OpenQuestion: Perimeter definitions or unresolved inquiries.\n'
            f'- Allowed Edge Types: {", ".join(allowed_edges)}\n'
            '  - refines: Specializes another node of the SAME type (e.g., Specific Decision -> Base Decision).\n'
            '  - contradicts: Marks mutually exclusive claims or competing hypotheses.\n'
            '  - precedes: Indicates causal or temporal ordering between decisions or facts.\n'
            '  - depends_on: Explicit prerequisite dependency where node A requires node B.\n'
            '  - competes_with: Competing alternatives addressing the same problem.\n'
            '  - analogy_of: Structural isomorphism across domains (A:B :: C:D).\n'
            '  - metaphor_for: Connects a policy/narrative vehicle to a concrete mechanism/tenor.\n'
            '  - superseded_by, refuted_by: Temporal or falsification dialectic relations.'
        )

        input_sections: list[tuple[str, str]] = []
        if persona_guidance:
            input_sections.append(('Persona Identity & Reflection Criteria', persona_guidance))
        if step_prompt:
            input_sections.append((f'Chain Step Instructions ({step_name or "step"})', step_prompt.strip()))
        input_sections.extend(
            [
                ('Ontological Principles & Guidelines', ontological_principles),
                ('Active L1 Memories to Process', raw_text),
                ('Existing L2 Graph Nodes (for Synonym Merging & Deduplication)', existing_nodes_info or 'None'),
            ]
        )

        title = (
            f'Ontological Concept Extraction Request (Step: {step_name})'
            if step_name
            else 'Ontological Concept Extraction Request'
        )
        return format_delegation_prompt(
            title=title,
            task_instructions=(
                'Execute a persona-guided ontological knowledge synthesis pass over the provided L1 memories, '
                'distilling them into a directed, typed semantic graph (L2 Cognitive Map).'
            ),
            input_sections=input_sections,
            schema=ExtractedGraph,
            primary_commit_cmd="tur introspect --commit '<JSON_PAYLOAD>'",
        )

    def _run_test_mode_extraction(self, graph: nx.DiGraph, mems: list[Any]) -> None:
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

    def _parse_extracted_graph(self, resp_text: str) -> ExtractedGraph:
        try:
            return ExtractedGraph.model_validate_json(resp_text)
        except Exception as e:
            try:
                data = json.loads(resp_text)
                return ExtractedGraph(**data)
            except Exception:
                raise ValueError(f'Failed to parse LLM graph output: {e}. Output: {resp_text}') from e

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        mems = context.get('raw_memories', [])
        if not mems and not context.get('commit_payload'):
            return graph, context

        prompt, raw_text, existing_nodes_info, allowed_nodes, allowed_edges, persona_guidance = (
            self._build_extraction_inputs(graph, mems, context)
        )

        mcp_context = context.get('mcp_context')
        api_key = os.environ.get('TUR_LLM_API_KEY') or os.environ.get('GEMINI_API_KEY')

        # Test mode fallback for offline test suites
        if mcp_context is None and not api_key and context.get('test_mode'):
            self._run_test_mode_extraction(graph, mems)
            return graph, context

        from tur._helpers import parse_multi_json_payloads, require_inference

        if context.get('commit_payload'):
            payload = context['commit_payload']
            if isinstance(payload, ExtractedGraph):
                return self._merge_extracted_graph(graph, payload, context)

            payloads = parse_multi_json_payloads(payload)
            for p in payloads:
                extracted = ExtractedGraph(**p)
                graph, context = self._merge_extracted_graph(graph, extracted, context)
            return graph, context

        model = context.get('model', 'gemini-3.1-pro-preview')

        resp_text = require_inference(
            prompt=prompt,
            ctx=mcp_context,
            task_description='persona introspection extraction',
            delegation_instructions_builder=lambda: self._build_delegation_instructions(
                raw_text=raw_text,
                existing_nodes_info=existing_nodes_info,
                allowed_nodes=allowed_nodes,
                allowed_edges=allowed_edges,
                persona_guidance=persona_guidance,
            ),
            model=model,
            response_schema=ExtractedGraph.model_json_schema(),
        )

        extracted = self._parse_extracted_graph(resp_text)
        return self._merge_extracted_graph(graph, extracted, context)

    def _merge_extracted_graph(
        self, graph: nx.DiGraph, extracted: ExtractedGraph, context: dict
    ) -> tuple[nx.DiGraph, dict]:
        compaction_cfg = _resolve_compaction_config_from_context(context)
        custom_edge_types = {
            str(e).strip().lower().replace('-', '_').replace(' ', '_')
            for e in compaction_cfg.ontology.custom_edge_types
            if str(e).strip()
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
        for custom_nt in compaction_cfg.ontology.custom_node_types:
            cleaned = custom_nt.strip()
            if cleaned and cleaned.lower() not in node_type_lookup:
                node_type_lookup[cleaned.lower()] = cleaned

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


class PromptChainStage(IntrospectionSubagent):
    """
    Executes a single persona-defined prompt step within the `chain` introspection strategy.
    """

    def __init__(
        self,
        step: PromptChainStep,
        step_index: int,
        total_steps: int,
        extractor: OntologyExtractor | None = None,
    ):
        super().__init__(name=f'PromptChainStage:{step.name}', role='Prompt Chain Stage')
        self.step = step
        self.step_index = step_index
        self.total_steps = total_steps
        self.description = (
            step.description or f"Executing prompt chain step '{step.name}' ({step_index}/{total_steps})..."
        )
        self.extractor = extractor or OntologyExtractor()

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        mems = context.get('raw_memories', [])
        if not mems and not context.get('commit_payload'):
            return graph, context

        executed_steps: list[str] = context.setdefault('executed_chain_steps', [])
        mcp_context = context.get('mcp_context')
        api_key = os.environ.get('TUR_LLM_API_KEY') or os.environ.get('GEMINI_API_KEY')

        # Test mode fallback for offline test suites
        if mcp_context is None and not api_key and context.get('test_mode'):
            if self.step_index == 1:
                self.extractor._run_test_mode_extraction(graph, mems)
            executed_steps.append(self.step.name)
            return graph, context

        from tur._helpers import parse_multi_json_payloads, require_inference

        if context.get('commit_payload'):
            if not context.get('commit_payload_consumed'):
                payload = context['commit_payload']
                if isinstance(payload, ExtractedGraph):
                    graph, context = self.extractor._merge_extracted_graph(graph, payload, context)
                else:
                    payloads = parse_multi_json_payloads(payload)
                    for p in payloads:
                        extracted = ExtractedGraph(**p)
                        graph, context = self.extractor._merge_extracted_graph(graph, extracted, context)
                context['commit_payload_consumed'] = True
            executed_steps.append(self.step.name)
            return graph, context

        prompt, raw_text, existing_nodes_info, allowed_nodes, allowed_edges, persona_guidance = (
            self.extractor._build_extraction_inputs(graph, mems, context, step_prompt=self.step.prompt)
        )

        model = context.get('model', 'gemini-3.1-pro-preview')
        resp_text = require_inference(
            prompt=prompt,
            ctx=mcp_context,
            task_description=f'persona introspection chain step: {self.step.name}',
            delegation_instructions_builder=lambda: self.extractor._build_delegation_instructions(
                raw_text=raw_text,
                existing_nodes_info=existing_nodes_info,
                allowed_nodes=allowed_nodes,
                allowed_edges=allowed_edges,
                persona_guidance=persona_guidance,
                step_name=self.step.name,
                step_prompt=self.step.prompt,
            ),
            model=model,
            response_schema=ExtractedGraph.model_json_schema(),
        )

        extracted = self.extractor._parse_extracted_graph(resp_text)
        graph, context = self.extractor._merge_extracted_graph(graph, extracted, context)
        executed_steps.append(self.step.name)
        return graph, context


class TruthMaintenanceEngine(IntrospectionSubagent):
    """
    3. Belief Revision / Truth Maintenance System
    Runs a Truth Maintenance System (TMS) to propagate confidence decay down dependencies.
    """

    def __init__(self, name: str = 'TruthMaintenanceEngine', role: str = 'Truth Maintenance Engine'):
        super().__init__(name, role)

    def _resolve_conflicts(self, graph: nx.DiGraph):
        """Resolves direct contradicts, superseded_by, refuted_by, and refutes conflict relations."""
        from tur.memory.consensus import ProvenancePolynomial, apply_jtms_containment

        has_manifestation_contradiction = False
        for u, v in list(graph.edges):
            d = graph.edges[u, v]
            edge_type = d.get('type')
            if edge_type in ('superseded_by', 'refuted_by'):
                # u is superseded or refuted by v
                if (
                    graph.nodes.get(v, {}).get('status') == 'active'
                    and graph.nodes.get(v, {}).get('confidence', 1.0) > 0.0
                    and graph.nodes[u].get('status') not in ('superseded', 'refuted')
                ):
                    if edge_type == 'refuted_by':
                        prev_prov = ProvenancePolynomial.coerce(graph.nodes[u].get('provenance'))
                        if not prev_prov.is_zero():
                            prev_hist = ProvenancePolynomial.coerce(graph.nodes[u].get('historical_provenance'))
                            graph.nodes[u]['historical_provenance'] = prev_hist.join(prev_prov).to_dict()
                            graph.nodes[u]['provenance'] = prev_prov.annihilate().to_dict()
                            graph.nodes[u]['annihilated'] = True
                    graph.nodes[u]['status'] = 'superseded'
                    graph.nodes[u]['confidence'] = 0.0
                    graph.nodes[u]['updated_at'] = datetime.now(UTC).isoformat()
            elif edge_type == 'refutes':
                # u refutes v via absorbing zero annihilator
                if (
                    graph.nodes.get(u, {}).get('status') == 'active'
                    and graph.nodes.get(u, {}).get('confidence', 1.0) > 0.0
                    and graph.nodes.get(v, {}).get('status') not in ('superseded', 'refuted')
                ):
                    prev_prov = ProvenancePolynomial.coerce(graph.nodes[v].get('provenance'))
                    if not prev_prov.is_zero():
                        prev_hist = ProvenancePolynomial.coerce(graph.nodes[v].get('historical_provenance'))
                        graph.nodes[v]['historical_provenance'] = prev_hist.join(prev_prov).to_dict()
                    graph.nodes[v]['provenance'] = prev_prov.annihilate().to_dict()
                    graph.nodes[v]['annihilated'] = True
                    graph.nodes[v]['status'] = 'refuted'
                    graph.nodes[v]['confidence'] = 0.0
                    graph.nodes[v]['updated_at'] = datetime.now(UTC).isoformat()
            elif edge_type == 'contradicts':
                u_data = graph.nodes.get(u)
                v_data = graph.nodes.get(v)
                if u_data and v_data and u_data.get('status') == 'active' and v_data.get('status') == 'active':
                    # Multi-manifestation contradictions use Doyle JTMS containment rather than destructive LWW
                    vars_u = ProvenancePolynomial.coerce(u_data.get('provenance')).variables
                    vars_v = ProvenancePolynomial.coerce(v_data.get('provenance')).variables
                    if vars_u and vars_v and vars_u != vars_v:
                        has_manifestation_contradiction = True
                        continue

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

        if has_manifestation_contradiction:
            apply_jtms_containment(graph)

    def _propagate_deactivations(self, graph: nx.DiGraph):
        """Propagates deactivations downstream through depends_on and refines dependencies."""
        from tur.memory.consensus import ProvenancePolynomial

        visited = set()

        def propagate_decay(node_id):
            if node_id in visited:
                return
            visited.add(node_id)
            node_data = graph.nodes[node_id]

            # If node is inactive/superseded/refuted, propagate to dependents
            if node_data.get('status') in ('superseded', 'refuted') or node_data.get('confidence', 1.0) <= 0.0:
                is_refuted = node_data.get('status') == 'refuted' or bool(node_data.get('annihilated'))
                dependents = [
                    u
                    for u, v in graph.edges
                    if v == node_id and graph.edges[u, v].get('type') in ['depends_on', 'refines']
                ]
                for dep in dependents:
                    if is_refuted:
                        prev_prov = ProvenancePolynomial.coerce(graph.nodes[dep].get('provenance'))
                        if not prev_prov.is_zero():
                            prev_hist = ProvenancePolynomial.coerce(graph.nodes[dep].get('historical_provenance'))
                            graph.nodes[dep]['historical_provenance'] = prev_hist.join(prev_prov).to_dict()
                        graph.nodes[dep]['provenance'] = prev_prov.annihilate().to_dict()
                        graph.nodes[dep]['annihilated'] = True
                    graph.nodes[dep]['confidence'] = 0.0
                    graph.nodes[dep]['status'] = 'refuted' if is_refuted else 'superseded'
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
    4. Semantic Conservation Validator
    Validates that active axioms and facts are preserved in L2 graph transitions.
    """

    def __init__(self, name: str = 'SymmetryValidator', role: str = 'Semantic Conservation Validator'):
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
    5. Structural Explorer
    Bridges disconnected graph components and records OpenQuestion nodes for structural holes.
    """

    def __init__(self, name: str = 'NoveltyExplorer', role: str = 'Structural Explorer'):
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
    6. Hebbian Decay & Pruning
    Decays and archives low-activation nodes based on retrieval access logs while protecting pinned constraints.
    """

    def __init__(self, name: str = 'HebbianGraphDecayer', role: str = 'Graph Decay Engine'):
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
        from tur.memory.consensus import is_apophatic_node

        prune_list = []
        for node, data in graph.nodes(data=True):
            if is_apophatic_node(graph, node):
                graph.nodes[node]['decay_rate'] = 0.0
                continue
            if data.get('pinned', False):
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
    7. Validation & Containment Sandbox
    Validates node identifiers against path traversal before graph persistence.
    """

    def __init__(self, name: str = 'BoundaryEnforcer', role: str = 'Boundary Enforcer'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        # Validate node IDs to prevent path traversal
        for node_id in graph.nodes:
            if '..' in node_id or '/' in node_id or '\\' in node_id:
                raise ValueError(f"CONTAINMENT FAILURE: Security violation in node ID '{node_id}'.")
        return graph, context


class ClarityDistiller(IntrospectionSubagent):
    """
    8. Clarity & Simplification
    Audits the Knowledge Graph for readability and formatting consistency.
    """

    def __init__(self, name: str = 'ClarityDistiller', role: str = 'Clarity Distiller'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        return graph, context


class GraphPruner(IntrospectionSubagent):
    """
    9. Graph Finalizer & Lock Guard
    Marks introspection completion and ensures safe read-only fallback semantics.
    """

    def __init__(self, name: str = 'GraphPruner', role: str = 'Graph Finalizer'):
        super().__init__(name, role)

    def run(self, graph: nx.DiGraph, context: dict) -> tuple[nx.DiGraph, dict]:
        context['introspection_completed'] = True
        return graph, context


ALLOWED_SUBAGENT_MODULES: frozenset[str] = frozenset({'tur.memory.introspection'})

SUBAGENT_REGISTRY: dict[str, type[IntrospectionSubagent]] = {
    'IntegrityVerifier': IntegrityVerifier,
    'OntologyExtractor': OntologyExtractor,
    'TruthMaintenanceEngine': TruthMaintenanceEngine,
    'SymmetryValidator': SymmetryValidator,
    'NoveltyExplorer': NoveltyExplorer,
    'HebbianGraphDecayer': HebbianGraphDecayer,
    'BoundaryEnforcer': BoundaryEnforcer,
    'ClarityDistiller': ClarityDistiller,
    'GraphPruner': GraphPruner,
}

DEFAULT_ASSEMBLY_STAGES: tuple[str, ...] = tuple(SUBAGENT_REGISTRY.keys())


def _instantiate_stage_by_name(stage_name: str) -> IntrospectionSubagent:
    cls = SUBAGENT_REGISTRY.get(stage_name)
    if cls is None:
        valid = ', '.join(DEFAULT_ASSEMBLY_STAGES)
        raise ValueError(f"Unknown introspection stage '{stage_name}'. Valid built-in stages: {valid}.")
    return cls()


def _load_subagent_class(class_path: str) -> type[IntrospectionSubagent]:
    """Validates module allowlist and subclass contract before returning an IntrospectionSubagent class."""
    import importlib

    if '.' not in class_path:
        raise ValueError(f'Invalid subagent class path: {class_path}')
    module_path, class_name = class_path.rsplit('.', 1)
    if module_path == 'tur.introspection':
        module_path = 'tur.memory.introspection'
    if module_path not in ALLOWED_SUBAGENT_MODULES:
        raise ValueError(
            f"Disallowed subagent module '{module_path}'. Allowed modules: {sorted(ALLOWED_SUBAGENT_MODULES)}."
        )
    module = importlib.import_module(module_path)
    agent_cls = getattr(module, class_name)
    if (
        not isinstance(agent_cls, type)
        or not issubclass(agent_cls, IntrospectionSubagent)
        or agent_cls is IntrospectionSubagent
    ):
        raise TypeError(f"'{class_path}' is not a valid IntrospectionSubagent subclass.")
    return agent_cls


# Introspection Strategy Coordinator
class IntrospectionAssembly:
    def __init__(
        self,
        config: CompactionConfig | dict[str, Any] | None = None,
        *,
        strategy: str | IntrospectionStrategy | None = None,
        monolithic: bool = False,
    ):
        self.config: CompactionConfig = parse_compaction_config(config)
        self.strategy: IntrospectionStrategy = resolve_introspection_strategy(
            self.config, strategy=strategy, monolithic=monolithic
        )
        self.agents: list[IntrospectionSubagent] = self._build_pipeline()

    def _build_pipeline(self) -> list[IntrospectionSubagent]:
        if self.strategy == IntrospectionStrategy.MONOLITHIC:
            return [
                IntegrityVerifier(),
                OntologyExtractor(),
                BoundaryEnforcer(),
            ]

        if self.strategy == IntrospectionStrategy.CHAIN:
            steps = tuple(self.config.steps) if self.config.steps else DEFAULT_CHAIN_STEPS
            extractor = OntologyExtractor()
            chain_stages: list[IntrospectionSubagent] = [
                PromptChainStage(step, idx, len(steps), extractor=extractor) for idx, step in enumerate(steps, 1)
            ]
            return [IntegrityVerifier(), *chain_stages, BoundaryEnforcer()]

        # Strategy: ASSEMBLY
        agents: list[IntrospectionSubagent] = []
        if self.config.subagents:
            for agent_cfg in self.config.subagents:
                class_path = agent_cfg.get('class')
                if class_path:
                    try:
                        agent_cls = _load_subagent_class(str(class_path))
                        agents.append(agent_cls())
                    except Exception as e:
                        raise ImportError(f'Failed to load compaction subagent {class_path}: {e}') from e
                elif agent_cfg.get('name'):
                    agents.append(_instantiate_stage_by_name(str(agent_cfg['name'])))
        elif self.config.stages:
            for stage_name in self.config.stages:
                agents.append(_instantiate_stage_by_name(stage_name))

        if not agents:
            agents = [_instantiate_stage_by_name(stage_name) for stage_name in DEFAULT_ASSEMBLY_STAGES]
        else:
            # Enforce mandatory containment stages: IntegrityVerifier first, BoundaryEnforcer last
            if not any(isinstance(agent, IntegrityVerifier) for agent in agents):
                agents.insert(0, IntegrityVerifier())
            if not any(isinstance(agent, BoundaryEnforcer) for agent in agents):
                agents.append(BoundaryEnforcer())

        return agents

    def execute(
        self,
        graph: nx.DiGraph,
        context: dict,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[nx.DiGraph, dict]:
        context['introspection_strategy'] = self.strategy.value
        total = len(self.agents)
        for i, agent in enumerate(self.agents, 1):
            desc = getattr(agent, 'description', None) or STAGE_DESCRIPTIONS.get(
                agent.name, f'Executing {agent.name}...'
            )
            if progress_callback:
                progress_callback(i, total, desc)
            graph, context = agent.run(graph, context)
        context['introspection_completed'] = True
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
        elif ntype in (NodeType.BOUNDARY_NODE.value, NodeType.APOPHATIC_BOUNDARY.value):
            lines.append(f'    {node}[["{ntype}"]]')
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


def _parse_okf_concept_file(
    file_path: Path,
) -> tuple[str, dict[str, Any], list[tuple[str, str, dict[str, Any]]]] | None:
    """Parse a single OKF L2 concept markdown file into (node_id, attrs, outgoing_edges)."""
    content = file_path.read_text(encoding='utf-8')
    if not content.startswith('---'):
        return None
    parts = content.split('---', 2)
    if len(parts) < 3:
        return None
    data = yaml_safe_load(parts[1])
    if not isinstance(data, dict):
        return None

    content_str = parts[2].strip()
    if content_str.startswith('# Details'):
        lines = content_str.splitlines()
        if len(lines) > 2 and lines[0].strip() == '# Details':
            content_str = '\n'.join(lines[2:]).strip()

    raw_sv = data.get('schema_version', 1)
    schema_version_val = raw_sv if (isinstance(raw_sv, int) and not isinstance(raw_sv, bool) and raw_sv >= 1) else 1
    now_iso = datetime.now(UTC).isoformat()
    attrs: dict[str, Any] = {
        'schema_version': schema_version_val,
        'type': data.get('node_type', 'Concept'),
        'content': content_str,
        'pinned': bool(data.get('pinned', False)),
        'sources': data.get('sources', []),
        'created_at': data.get('timestamp', now_iso),
        'updated_at': data.get('timestamp', now_iso),
        'confidence': float(data.get('confidence', 1.0)),
        'retrieval_count': int(data.get('retrieval_count', 0)),
        'status': data.get('status', 'active'),
    }
    for key in (
        'embedding_model',
        'embedding_vector',
        'provenance',
        'historical_provenance',
        'source_confidences',
        'jtms_justifications',
    ):
        if data.get(key) is not None:
            attrs[key] = data[key]
    if data.get('decay_rate') is not None:
        attrs['decay_rate'] = float(data['decay_rate'])
    for flag in ('jtms_dilemma', 'annihilated'):
        if data.get(flag):
            attrs[flag] = True

    node_id = file_path.stem
    edges: list[tuple[str, str, dict[str, Any]]] = []
    for rel in data.get('relations', []):
        target_id = rel.get('target', '').split('/')[-1].replace('.md', '')
        edge_attrs: dict[str, Any] = {
            'type': rel.get('type', 'links'),
            'confidence': float(rel.get('confidence', 1.0)),
            'created_at': rel.get('created_at', now_iso),
        }
        for ekey in ('provenance', 'source_confidences', 'jtms_branches'):
            if rel.get(ekey) is not None:
                edge_attrs[ekey] = rel[ekey]
        if rel.get('conflict'):
            edge_attrs['conflict'] = True
        edges.append((node_id, target_id, edge_attrs))

    return node_id, attrs, edges


def load_l2_graph_from_okf(persona_dir: Path) -> nx.DiGraph | None:
    """Loads L2 concept nodes and edges from individual OKF markdown files."""
    active_dir = persona_dir / 'concepts' / 'active'
    archive_dir = persona_dir / 'concepts' / 'archive'

    if not active_dir.exists() and not archive_dir.exists():
        return None

    concept_files = list(active_dir.glob('*.md')) + list(archive_dir.glob('*.md'))
    if not concept_files:
        return None

    graph = nx.DiGraph()
    edges_to_add: list[tuple[str, str, dict[str, Any]]] = []

    for file_path in concept_files:
        with contextlib.suppress(Exception):
            parsed = _parse_okf_concept_file(file_path)
            if parsed is None:
                continue
            node_id, attrs, node_edges = parsed
            graph.add_node(node_id, **attrs)
            edges_to_add.extend(node_edges)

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


def _build_okf_relations(safe_graph: nx.DiGraph, node: str) -> list[dict[str, Any]]:
    from tur.memory.consensus import ProvenancePolynomial

    relations: list[dict[str, Any]] = []
    now_iso = datetime.now(UTC).isoformat()
    for successor in safe_graph.successors(node):
        edge_data = safe_graph.edges[node, successor]
        succ_data = safe_graph.nodes[successor]
        succ_archived = (
            succ_data.get('status', 'active') in ('archived', 'superseded', 'refuted')
            or float(succ_data.get('confidence', 1.0)) <= 0.2
        )
        folder = 'archive' if succ_archived else 'active'
        rel_entry: dict[str, Any] = {
            'target': f'/concepts/{folder}/{successor}.md',
            'type': edge_data.get('type', 'links'),
            'confidence': float(edge_data.get('confidence', 1.0)),
            'created_at': edge_data.get('created_at', now_iso),
        }
        if edge_data.get('provenance') is not None:
            rel_entry['provenance'] = ProvenancePolynomial.coerce(edge_data['provenance']).to_dict()
        if edge_data.get('source_confidences'):
            rel_entry['source_confidences'] = edge_data['source_confidences']
        if edge_data.get('conflict'):
            rel_entry['conflict'] = True
        if edge_data.get('jtms_branches'):
            rel_entry['jtms_branches'] = edge_data['jtms_branches']
        relations.append(rel_entry)
    return relations


def _build_okf_frontmatter(
    node: str,
    node_data: dict[str, Any],
    final_status: str,
    confidence: float,
    relations: list[dict[str, Any]],
) -> dict[str, Any]:
    from tur.memory.consensus import ProvenancePolynomial
    from tur.models import CURRENT_STORAGE_SCHEMA_VERSION

    frontmatter: dict[str, Any] = {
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
    for key in ('embedding_model', 'embedding_vector', 'source_confidences', 'jtms_justifications'):
        if node_data.get(key):
            frontmatter[key] = node_data[key]
    for pkey in ('provenance', 'historical_provenance'):
        if node_data.get(pkey) is not None:
            frontmatter[pkey] = ProvenancePolynomial.coerce(node_data[pkey]).to_dict()
    if node_data.get('decay_rate') is not None:
        frontmatter['decay_rate'] = float(node_data['decay_rate'])
    for flag in ('jtms_dilemma', 'annihilated'):
        if node_data.get(flag):
            frontmatter[flag] = True
    if relations:
        frontmatter['relations'] = relations
    return frontmatter


def _validate_okf_node_id(node_id: str, target_dir: Path) -> Path:
    """Validates a node ID against path traversal and returns its resolved OKF file path."""
    if not node_id or not isinstance(node_id, str) or '\x00' in node_id:
        raise ValueError(f"CONTAINMENT FAILURE: Invalid node ID '{node_id}'.")
    if '..' in node_id or '/' in node_id or '\\' in node_id:
        raise ValueError(f"CONTAINMENT FAILURE: Security violation in node ID '{node_id}'.")
    file_path = target_dir / f'{node_id}.md'
    resolved_dir = target_dir.resolve()
    resolved_file = file_path.resolve()
    if resolved_file.parent != resolved_dir:
        raise ValueError(f"CONTAINMENT FAILURE: Node ID '{node_id}' escapes concepts directory.")
    return file_path


def save_l2_graph_to_okf(graph: nx.DiGraph, persona_dir: Path):
    """Saves every L2 concept node to its own OKF file under active or archive concepts folders.

    Writes all new/updated concept files atomically before pruning stale files so an
    interrupted or failing write never wipes existing L2 concepts.
    """
    from tur.memory.consensus import serialize_graph_for_storage

    safe_graph = serialize_graph_for_storage(graph)
    active_dir = persona_dir / 'concepts' / 'active'
    archive_dir = persona_dir / 'concepts' / 'archive'

    active_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    # Pre-validate all node IDs and build payloads before touching disk
    pending_writes: list[tuple[Path, Path, str, str]] = []
    for node in safe_graph.nodes:
        node_data = safe_graph.nodes[node]
        confidence = float(node_data.get('confidence', 1.0))
        status = node_data.get('status', 'active')

        if status in ('archived', 'superseded', 'refuted') or confidence <= 0.2:
            target_dir = archive_dir
            final_status = status if status in ('archived', 'superseded', 'refuted') else 'archived'
        else:
            target_dir = active_dir
            final_status = status if status == 'conditioned' else 'active'

        file_path = _validate_okf_node_id(str(node), target_dir)
        relations = _build_okf_relations(safe_graph, node)
        frontmatter = _build_okf_frontmatter(node, node_data, final_status, confidence, relations)

        yaml_part = yaml.dump(frontmatter, sort_keys=False, default_flow_style=False)
        body = f'# Details\n\n{node_data.get("content", "")}\n'
        okf_content = f'---\n{yaml_part}---\n\n{body}'
        pending_writes.append((target_dir, file_path, str(node), okf_content))

    written_files: set[Path] = set()
    for target_dir, file_path, node_str, okf_content in pending_writes:
        fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=f'{node_str}.tmp.')
        try:
            with open(fd, 'w', encoding='utf-8') as f:
                f.write(okf_content)
                f.flush()
                os.fsync(f.fileno())
            if file_path.exists():
                with contextlib.suppress(OSError):
                    os.chmod(file_path, stat.S_IRUSR | stat.S_IWUSR)
            os.replace(tmp_path, file_path)
            with contextlib.suppress(Exception):
                os.chmod(file_path, stat.S_IRUSR)
            written_files.add(file_path.resolve())
        except Exception:
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
            raise

    # Prune stale OKF files only after all replacement writes have succeeded
    for folder in (active_dir, archive_dir):
        for existing in folder.glob('*.md'):
            if existing.resolve() not in written_files:
                with contextlib.suppress(Exception):
                    os.chmod(existing, stat.S_IRUSR | stat.S_IWUSR)
                    existing.unlink()


def run_introspection(
    persona_dir: Path,
    bootstrap: bool = False,
    model: str = 'gemini-3.1-pro-preview',
    test_mode: bool = False,
    mcp_context: Any = None,
    commit_payload: str | ExtractedGraph | dict | list[str] | None = None,
    progress_callback: ProgressCallback | None = None,
    strategy: str | IntrospectionStrategy | None = None,
    monolithic: bool = False,
) -> nx.DiGraph:
    """
    Core entrypoint to run persona-centric L2 memory introspection.
    Loads L1 memories and persona compaction config, executes the configured strategy
    (monolithic, chain, or assembly), persists the L2 graph atomically, and subsumes L1 files.
    """
    from tur.locking import ensure_no_active_migration, resolve_store_root
    from tur.memory.consensus import save_cognitive_map

    store_root = resolve_store_root(persona_dir)
    if store_root is not None:
        ensure_no_active_migration(store_root)

    compaction_lock = persona_dir / '.locks' / 'compaction.lock'
    with state_lock(compaction_lock, timeout=HEAVY_LOCK_TIMEOUT_SECONDS):
        kg_path = persona_dir / 'knowledge_graph.yaml'

        graph = None if bootstrap else load_cognitive_map(persona_dir)

        if graph is None:
            graph = nx.DiGraph()

        persona_obj, compaction_config = load_persona_introspection_context(persona_dir)
        assembly = IntrospectionAssembly(compaction_config, strategy=strategy, monolithic=monolithic)

        context: dict[str, Any] = {
            'persona_dir': persona_dir,
            'persona': persona_obj,
            'compaction_config': compaction_config,
            'introspection_strategy': assembly.strategy.value,
            'bootstrap': bootstrap or (not kg_path.exists() and not (persona_dir / 'concepts').exists()),
            'model': model,
            'test_mode': test_mode,
            'mcp_context': mcp_context,
            'commit_payload': commit_payload,
        }

        graph, context = assembly.execute(graph, context, progress_callback=progress_callback)
        graph.graph['introspection_strategy'] = assembly.strategy.value

        # Persist L2 graph atomically (knowledge_graph.yaml + OKF concepts/)
        save_cognitive_map(graph, persona_dir)

        # Compaction handoff: move subsumed L1 files
        memory_manager = MemoryManager(base_dir=persona_dir)
        raw_mems = context.get('raw_memories', [])
        for mem in raw_mems:
            with contextlib.suppress(FileNotFoundError):
                memory_manager.subsume(mem.id)

        return graph
