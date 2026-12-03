"""Authoritative public facade for the Tur memory subsystem.

Consolidates L1 flat persistence, Merkle trees, L2 cognitive maps, graph-theoretic recall,
session transcript dreaming, observation provenance, delta tracking, and sanitization.
"""

from tur.memory.diff import (
    compute_session_diff,
    format_diff_json,
    format_diff_summary,
    format_diff_terminal,
)
from tur.memory.dreaming import build_note_dreaming_prompt, perform_sleep_dreaming, stage_sleep_dreaming
from tur.memory.embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    MODEL_ALIASES,
    RECOMMENDED_MODELS,
    VectorEngine,
    batch_cosine_similarity,
    is_model_compatible,
    pure_cosine_similarity,
)
from tur.memory.introspection import (
    DEFAULT_ASSEMBLY_STAGES,
    SUBAGENT_REGISTRY,
    IntrospectionAssembly,
    PromptChainStage,
    format_graph_as_mermaid,
    load_cognitive_map,
    load_l2_graph_from_okf,
    load_persona_introspection_context,
    parse_compaction_config,
    resolve_introspection_strategy,
    run_introspection,
    save_l2_graph_to_okf,
)
from tur.memory.provenance import (
    DEFAULT_DECAY_POLICIES,
    create_provenance_and_decay,
    evaluate_staleness,
    get_git_commit_distance,
    get_git_head_sha,
)
from tur.memory.recall import (
    SEMANTIC_EDGE_WEIGHTS,
    CognitiveGraphEngine,
    pure_algebraic_connectivity,
    pure_pagerank,
    topological_recall,
)
from tur.memory.sanitizer import (
    calculate_shannon_entropy,
    detect_high_entropy_tokens,
    is_sensitive,
    sanitize_text,
)
from tur.memory.storage import MemoryManager
from tur.memory.tms import (
    ContradictionInterceptor,
    InvariantMemoryError,
    TMSConflict,
    TMSConflictError,
)

__all__ = [
    'DEFAULT_ASSEMBLY_STAGES',
    'DEFAULT_DECAY_POLICIES',
    'DEFAULT_EMBEDDING_MODEL',
    'MODEL_ALIASES',
    'RECOMMENDED_MODELS',
    'SEMANTIC_EDGE_WEIGHTS',
    'SUBAGENT_REGISTRY',
    'ContradictionInterceptor',
    'IntrospectionAssembly',
    'InvariantMemoryError',
    'MemoryManager',
    'PromptChainStage',
    'TMSConflict',
    'TMSConflictError',
    'VectorEngine',
    'batch_cosine_similarity',
    'build_note_dreaming_prompt',
    'calculate_shannon_entropy',
    'compute_session_diff',
    'create_provenance_and_decay',
    'detect_high_entropy_tokens',
    'evaluate_staleness',
    'format_diff_json',
    'format_diff_summary',
    'format_diff_terminal',
    'format_graph_as_mermaid',
    'get_git_commit_distance',
    'get_git_head_sha',
    'is_model_compatible',
    'is_sensitive',
    'load_cognitive_map',
    'load_l2_graph_from_okf',
    'load_persona_introspection_context',
    'parse_compaction_config',
    'perform_sleep_dreaming',
    'pure_algebraic_connectivity',
    'pure_cosine_similarity',
    'pure_pagerank',
    'resolve_introspection_strategy',
    'run_introspection',
    'sanitize_text',
    'save_l2_graph_to_okf',
    'stage_sleep_dreaming',
    'topological_recall',
]
