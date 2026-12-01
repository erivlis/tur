import json
import os
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field
from rich.console import Console

from tur._helpers import (
    _clean_json_response,
    _mcp_sample,
    format_delegation_prompt,
    parse_multi_json_payloads,
    require_inference,
    run_async,
)
from tur.memory.storage import MemoryManager
from tur.models import Memory, MemoryLink, MemoryScope, MemoryType, Note
from tur.persona import get_active_persona_id, get_persona_path

console = Console()


class ExtractedMemory(BaseModel):
    type: MemoryType = Field(description='The classification of the memory.')
    content: str = Field(description='The distilled memory content.')
    scope: MemoryScope = Field(description='The context reach of this memory.')
    tags: list[str] = Field(description="A list of tags. (e.g. ['tag1', 'tag2'])")


class Dream(BaseModel):
    memories: list[ExtractedMemory]


DREAMING_EXTRACTION_PRINCIPLES = """- Scope Assignment:
  - `universal`: Cross-persona engineering principles, shared technical standards, and general domain truths.
  - `persona`: Persona-specific values, behavioral axioms, and cross-project milestones.
  - `user`: User directives, coding tastes, communication style, and workflow preferences.
  - `incarnation`: Project-specific architectural decisions, repository constraints, and codebase states.
- Memory Type Taxonomy:
  - `axiom`: Permanent, immutable rules, boundary invariants, and fundamental principles.
  - `fact`: Verifiable project states, dependencies, and established technical decisions.
  - `insight`: Synthesized lessons learned, deductions, and architectural findings.
  - `event`: Salient temporal milestones (major releases, phase transitions, structural changes).
  - `preference`: User directives, coding tastes, communication style, and workflow preferences.
- Three-Tiered Distillation Lens:
  - Atemporal Concept Crystallization: De-temporalize narrative into timeless invariants and axioms,
    stripping transient execution details.
  - Salient Temporal Events: Preserve major releases and structural phase transitions as `event` memories
    with temporal coordinates.
  - Causal Chain Synthesis: Synthesize multi-step empirical arcs (Problem -> Investigation -> Intervention
    -> Consequence) into a single cohesive `insight` rather than fragmented facts.
- Exclusion & Sanitization Directives:
  - Do NOT extract transient engineering steps, ephemeral file inspections, or resolved syntax errors.
  - Extract only durable invariants that should survive session resets.
  - NEVER extract or store passwords, API keys, session tokens, or private credentials.
  - If a secret is observed in the transcript or notes, extract only the architectural role
    (e.g. "Uses AWS S3 with IAM authentication") and omit the credential string entirely."""


def _is_meaningful_note(item: dict[str, Any] | Note) -> bool:
    """Returns True if a session note is non-empty and not an auto-seeded continuity/start marker."""
    if isinstance(item, dict):
        if item.get('is_seed', False):
            return False
        content = str(item.get('content', '')).strip()
    else:
        if getattr(item, 'is_seed', False):
            return False
        content = str(getattr(item, 'content', '')).strip()
    return bool(content) and content != 'Session started.'


def format_notes_timeline(notes: Sequence[dict[str, Any] | Note]) -> str:
    """Formats chronological session notes into a structured markdown timeline."""
    lines: list[str] = []
    for item in notes:
        if not _is_meaningful_note(item):
            continue
        if isinstance(item, dict):
            ts_raw = item.get('timestamp', '')
            sender = item.get('sender') or 'agent'
            content = str(item.get('content', '')).strip()
        else:
            ts_raw = getattr(item, 'timestamp', '')
            sender = getattr(item, 'sender', None) or 'agent'
            content = str(getattr(item, 'content', '')).strip()

        if hasattr(ts_raw, 'strftime'):
            ts_str = ts_raw.strftime('%Y-%m-%d %H:%M:%S')
        else:
            ts_str = str(ts_raw).replace('T', ' ')[:19]
        lines.append(f'- [{ts_str}] ({sender}): {content}')
    return '\n'.join(lines)


def build_note_dreaming_prompt(session_id: str, notes: Sequence[dict[str, Any] | Note]) -> str:
    """Builds a chronological markdown prompt for note-based dreaming."""
    timeline = format_notes_timeline(notes)
    schema_json = json.dumps(Dream.model_json_schema(), separators=(',', ':'))
    return f"""Analyze the following chronological milestone notes recorded during session '{session_id}'
and extract durable long-term memories that should be consolidated across sessions.

Session Notes Timeline:

{timeline}

Memory Extraction Principles & Scoping Rules:
{DREAMING_EXTRACTION_PRINCIPLES}

Your Output MUST be a raw JSON object matching this schema:
{schema_json}

Do not include markdown wrapper blocks (such as ```json) or any conversational text. Return only the JSON object.
"""


def build_dreaming_prompt(log_content: str) -> str:
    """Builds a standardized, sanitized session dreaming extraction prompt."""
    schema_json = json.dumps(Dream.model_json_schema(), separators=(',', ':'))
    return f"""Analyze the following session chat log and extract durable long-term memories
that should be consolidated across sessions.

Memory Extraction Principles & Scoping Rules:
{DREAMING_EXTRACTION_PRINCIPLES}

Chat Log:
{log_content}

Your Output MUST be a raw JSON object matching this schema:
{schema_json}

Do not include markdown wrapper blocks (such as ```json) or any conversational text. Return only the JSON object.
"""


def _validate_meaningful_notes(session_id: str, notes: Sequence[dict[str, Any] | Note]) -> list[dict[str, Any] | Note]:
    meaningful = [n for n in notes if _is_meaningful_note(n)]
    if not meaningful:
        raise ValueError(f"Session '{session_id}' contains zero meaningful notes to consolidate.")
    return meaningful


def _build_validated_memories(
    raw_items: Sequence[dict[str, Any]],
    session_id: str | None,
    session_links: list[MemoryLink],
) -> list[Memory]:
    memories: list[Memory] = []
    for mem_data in raw_items:
        raw_type = mem_data['type']
        raw_scope = mem_data.get('scope', MemoryScope.INCARNATION)
        m_type = MemoryType(raw_type) if isinstance(raw_type, str) else raw_type
        m_scope = MemoryScope(raw_scope) if isinstance(raw_scope, str) else raw_scope
        raw_tags = mem_data.get('tags') or []
        memories.append(
            Memory(
                type=m_type,
                scope=m_scope,
                tags=list(dict.fromkeys([*raw_tags, 'dreaming'])),
                content=mem_data['content'],
                links=list(session_links),
                source_session=session_id,
            )
        )
    return memories


def _commit_dreaming_payloads(
    commit_payload: str | dict | list[str],
    resolved_active_id: str,
    resolved_session_id: str | None,
    session_links: list[MemoryLink],
    memory_manager: MemoryManager,
    derived_ids: list[str],
) -> int:
    from tur.contracts.dreaming import DreamingDeltaOutput
    from tur.contracts.executor import apply_dreaming_output

    payloads = parse_multi_json_payloads(commit_payload)
    if not payloads:
        raise ValueError('Empty dreaming commit payload.')

    delta_models: list[DreamingDeltaOutput] = []
    legacy_memories: list[dict[str, Any]] = []

    for p in payloads:
        if not isinstance(p, dict):
            raise TypeError(f'Unrecognized dreaming commit payload entry: expected object, got {type(p).__name__}')
        if any(
            k in p
            for k in (
                'added_memories',
                'superseded_memories',
                'tms_refutations',
                'staged_core_memories',
                'memories',
            )
        ):
            delta_models.append(DreamingDeltaOutput.model_validate(p))
        elif 'type' in p and 'content' in p:
            legacy_memories.append(p)
        else:
            raise ValueError(f'Unrecognized dreaming commit payload keys: {sorted(p.keys())}')

    validated_legacy = _build_validated_memories(legacy_memories, resolved_session_id, session_links)

    count = 0
    for delta in delta_models:
        res = apply_dreaming_output(
            delta,
            active_id=resolved_active_id,
            session_id=resolved_session_id,
            derived_memory_ids=derived_ids,
        )
        count += res['added'] + res['staged_core']
        if res['superseded']:
            console.print(f"  [yellow]~ Superseded {res['superseded']} memories[/yellow]")
        if res['refuted']:
            console.print(f"  [red]- Refuted {res['refuted']} memories[/red]")
        if res['staged_core']:
            console.print(f"  [cyan]* Staged {res['staged_core']} core memories[/cyan]")

    for memory in validated_legacy:
        memory_manager.save(memory)
        derived_ids.append(memory.id)
        count += 1
        console.print(f'  [green]+ Consolidated:[/green] {memory.content[:50]}...')

    return count


def perform_sleep_dreaming(
    log_content: str | None = None,
    active_id: str = '',
    session_id: str | None = None,
    model: str = 'gemini-3.1-pro-preview',
    ctx: Any = None,
    commit_payload: str | dict | list[str] | None = None,
    from_notes: bool | None = None,
    force: bool = False,
    auto_rotate: bool = True,
) -> int:
    """
    Dehydrate a session by distilling session notes (default) or an explicit chat log
    into L1 memories, recording consolidation provenance and enforcing idempotency.
    Returns the number of consolidated memories.
    """
    from tur.contracts.dreaming import DreamingDeltaOutput
    from tur.contracts.executor import apply_dreaming_output
    from tur.session import (
        ensure_session_not_consolidated,
        get_active_session_id,
        mark_session_consolidated,
        read_notes_logic,
        rotate_session_archive,
    )

    resolved_active_id = active_id or get_active_persona_id()
    persona_dir = get_persona_path(resolved_active_id)
    memory_manager = MemoryManager(base_dir=persona_dir)

    resolved_session_id = session_id or get_active_session_id()
    if resolved_session_id:
        ensure_session_not_consolidated(persona_dir, resolved_session_id, force=force)

    derived_ids: list[str] = []
    note_count = 0
    session_links = (
        [MemoryLink(uri=f'tur://session/{resolved_session_id}', relation='consolidated_from')]
        if resolved_session_id
        else []
    )

    if commit_payload:
        count = _commit_dreaming_payloads(
            commit_payload=commit_payload,
            resolved_active_id=resolved_active_id,
            resolved_session_id=resolved_session_id,
            session_links=session_links,
            memory_manager=memory_manager,
            derived_ids=derived_ids,
        )
        if resolved_session_id:
            mark_session_consolidated(
                persona_dir,
                resolved_session_id,
                derived_memory_ids=derived_ids,
                model='commit',
                note_count=note_count,
            )
            if auto_rotate:
                rotate_session_archive(persona_dir)
        return count

    use_notes = from_notes if from_notes is not None else not (log_content and log_content.strip())

    if use_notes:
        if not resolved_session_id:
            raise ValueError('No session ID provided or active session found for note-based dreaming.')

        notes = read_notes_logic(resolved_session_id, limit=500, persona_dir=persona_dir)
        meaningful_notes = _validate_meaningful_notes(resolved_session_id, notes)
        note_count = len(meaningful_notes)
        prompt = build_note_dreaming_prompt(session_id=resolved_session_id, notes=meaningful_notes)
        timeline_text = format_notes_timeline(meaningful_notes)

        def build_delegation_instructions() -> str:
            return format_delegation_prompt(
                title='Session Epilogue & Memory Extraction Request',
                task_instructions=(
                    'Analyze the chronological session notes and extract durable long-term memories '
                    '(atemporal axioms/insights/facts, salient events, and causal chains), '
                    'categorizing each by type, scope, and tags.'
                ),
                input_sections=[
                    ('Memory Extraction Principles & Scoping Rules', DREAMING_EXTRACTION_PRINCIPLES),
                    ('Session Notes Timeline', timeline_text),
                ],
                schema=DreamingDeltaOutput,
                primary_commit_cmd=f"tur sleep --session-id {resolved_session_id} --commit '<JSON_PAYLOAD>'",
                secondary_commit_cmd="tur learn --json '<JSON_PAYLOAD>'",
            )
    else:
        raw_log = log_content or ''
        prompt = build_dreaming_prompt(raw_log)
        session_flag = f'--session-id {resolved_session_id} ' if resolved_session_id else ''

        def build_delegation_instructions() -> str:
            return format_delegation_prompt(
                title='Session Epilogue & Memory Extraction Request',
                task_instructions=(
                    'Analyze the session chat log and extract durable long-term memories, '
                    'categorizing each by type, scope, and tags.'
                ),
                input_sections=[
                    ('Memory Extraction Principles & Scoping Rules', DREAMING_EXTRACTION_PRINCIPLES),
                    ('Chat Log to Process', raw_log),
                ],
                schema=DreamingDeltaOutput,
                primary_commit_cmd=f"tur sleep {session_flag}--commit '<JSON_PAYLOAD>'",
                secondary_commit_cmd="tur learn --json '<JSON_PAYLOAD>'",
            )

    resp_text = require_inference(
        prompt=prompt,
        ctx=ctx,
        task_description='session dreaming extraction',
        delegation_instructions_builder=build_delegation_instructions,
        model=model,
        response_schema=Dream.model_json_schema(),
    )

    resp_text = _clean_json_response(resp_text)
    dream_data = json.loads(resp_text)
    if not isinstance(dream_data, dict):
        raise TypeError(f'Expected JSON object from dreaming inference, got {type(dream_data).__name__}')

    count = 0
    if any(k in dream_data for k in ('superseded_memories', 'tms_refutations', 'staged_core_memories')):
        delta = DreamingDeltaOutput.model_validate(dream_data)
        res = apply_dreaming_output(
            delta,
            active_id=resolved_active_id,
            session_id=resolved_session_id,
            derived_memory_ids=derived_ids,
        )
        count = res['added'] + res['staged_core']
    else:
        extracted_memories = dream_data.get('memories', dream_data.get('added_memories', []))
        validated_memories = _build_validated_memories(extracted_memories, resolved_session_id, session_links)
        for memory in validated_memories:
            memory_manager.save(memory)
            derived_ids.append(memory.id)
            count += 1
            console.print(f'  [green]+ Consolidated:[/green] {memory.content[:50]}...')

    consolidation_model = 'mcp-sampling' if ctx is not None else model
    if resolved_session_id:
        mark_session_consolidated(
            persona_dir,
            resolved_session_id,
            derived_memory_ids=derived_ids,
            model=consolidation_model,
            note_count=note_count,
        )
        if auto_rotate:
            rotate_session_archive(persona_dir)

    return count



def stage_sleep_dreaming(
    log_content: str,
    model: str = 'gemini-3.1-pro-preview',
    ctx: Any = None,
) -> str:
    """
    Dehydrate a session log to extract memories and return them as a JSON list.
    Does not save to memory manager.
    """
    prompt = build_dreaming_prompt(log_content)

    if ctx is not None:

        async def do_sampling():
            return await _mcp_sample(ctx, prompt)

        resp_text = run_async(do_sampling())
        return _clean_json_response(resp_text)

    api_key = os.environ.get('GEMINI_API_KEY') or os.environ.get('TUR_LLM_API_KEY')
    if not api_key:
        return '[]'

    from tur._helpers import _local_gemini_generate

    resp_text = _local_gemini_generate(
        prompt=prompt,
        api_key=api_key,
        model=model,
        response_schema=Dream.model_json_schema(),
    )
    return _clean_json_response(resp_text)
