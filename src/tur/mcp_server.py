import asyncio
import contextlib
import functools
import inspect
import json
import logging
import os
import sys
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any, Literal, Protocol, cast

import anyio
import anyio.from_thread
import anyio.to_thread
from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.types import SamplingMessage, TextContent

from tur import __version__
from tur.compiler import compile_persona
from tur.locking import LockTimeoutError, lock_contention_guard
from tur.memory import MemoryManager, perform_sleep_dreaming
from tur.metrics import CognitiveMetrics, compute_persona_metrics
from tur.models import HarnessDelegationError, Memory, MemoryScope, MemoryType, SessionAlreadyConsolidatedError
from tur.persona import get_active_persona_id, get_persona_path
from tur.session import (
    SignalRecord,
    ack_messages_logic,
    end_session_logic,
    ensure_session_not_consolidated,
    get_active_session_id,
    get_persona_status_summary,
    get_signals_since,
    hydrate_session_state,
    is_safe_identifier,
    list_agents_logic,
    load_session_index,
    message_logic,
    note_logic,
    read_board_logic,
    read_messages_logic,
    read_notes_logic,
    rotate_session_archive,
    session_db_exists,
    start_session_logic,
    tired_logic,
    write_board_logic,
)

ERROR_NO_ACTIVE_SESSION = 'No active session ID found.'

logger = logging.getLogger('tur.mcp')


class _SignalServerSession(Protocol):
    """Minimal structural interface for the MCP ServerSession used by the signal watcher.

    Declares only the members invoked during reactive signal delivery. Per-request
    MCP contexts expose the underlying session via ``ctx.session``.
    """

    async def send_resource_updated(self, uri: str) -> None: ...

    async def create_message(
        self,
        messages: list[SamplingMessage],
        *,
        max_tokens: int,
        metadata: dict[str, Any] | None = None,
    ) -> Any: ...

    @property
    def client_params(self) -> Any: ...


@asynccontextmanager
async def server_lifespan(server: MCPServer) -> AsyncGenerator[dict]:
    """Lifecycle hook for startup and graceful shutdown.

    Starts the reactive signal watcher as a background task so that newly
    inserted signals trigger Tier 1 resource notifications and Tier 2 sampling
    escalations for the lifetime of the server.
    """
    logger.debug('Starting Tur MCP Server on stdio...')
    watcher = asyncio.create_task(_signal_watcher_loop())
    _background_tasks.add(watcher)
    watcher.add_done_callback(_background_tasks.discard)
    try:
        yield {}
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        logger.debug('Shutting down Tur MCP Server...')


mcp = MCPServer('tur-mcp', version=__version__, lifespan=server_lifespan)

# Process-isolated active session tracker for this specific connection/harness
_active_session_id: str | None = None


def format_contention_error(e: Exception | str, as_dict: bool = False) -> Any:
    """Formats standardized non-fatal retry guidance on LockTimeoutError."""
    if as_dict:
        return {'status': 'contended', 'error': f'State lock is currently held by another process: {e}'}
    return f'Status: Contended. The state lock is currently held by another process: {e}. Please retry shortly.'


def mcp_contention_guard(as_dict: bool = False) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator to catch LockTimeoutError across MCP tools and return standardized retry guidance."""
    return lock_contention_guard(on_contention=lambda e: format_contention_error(e, as_dict=as_dict))


# --- Reactive Signal Delivery state ---
class SignalDeliveryState:
    """Consolidated state for reactive signal delivery.

    Holds all delivery-related state in one place:
      * Subscribers: session_id -> {agent_id: ServerSession}
      * Watch cursor: (session_id, agent_id) -> last watched signal sequence
      * Sampling dispatches: session_id -> list of monotonic timestamps (rate limiter)
      * Sampling depth: (session_id, agent_id) -> anti-cascade depth counter
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, dict[str, _SignalServerSession]] = {}
        self._subscriber_last_seen: dict[tuple[str, str], float] = {}
        self._watch_cursor: dict[tuple[str, str], int] = {}
        self._sampling_dispatches: dict[str, list[float]] = {}
        self._sampling_depth: dict[tuple[str, str], int] = {}

    # --- Subscriber management ---
    def register_subscriber(self, session_id: str, agent_id: str, server_session: _SignalServerSession) -> None:
        """Register a live MCP session so the watcher can push notifications to it."""
        self._subscribers.setdefault(session_id, {})[agent_id] = server_session
        self._subscriber_last_seen[(session_id, agent_id)] = time.monotonic()

    def unregister_subscriber(self, session_id: str, agent_id: str) -> None:
        """Drop a subscriber and clean up its associated cursor and depth state."""
        agents = self._subscribers.get(session_id)
        if agents:
            agents.pop(agent_id, None)
            if not agents:
                del self._subscribers[session_id]
                self._sampling_dispatches.pop(session_id, None)
        self._subscriber_last_seen.pop((session_id, agent_id), None)
        self._watch_cursor.pop((session_id, agent_id), None)
        self._sampling_depth.pop((session_id, agent_id), None)

    def iter_subscribers(self) -> Iterator[tuple[str, str, _SignalServerSession]]:
        """Yield (session_id, agent_id, server_session) for all live subscribers."""
        for session_id in list(self._subscribers.keys()):
            agents = self._subscribers.get(session_id, {})
            for agent_id in list(agents.keys()):
                yield session_id, agent_id, agents[agent_id]

    def has_subscribers(self) -> bool:
        """True if at least one subscriber is registered (watchers can skip DB polling otherwise)."""
        return bool(self._subscribers)

    def touch_subscriber(self, session_id: str, agent_id: str) -> None:
        """Update the last-seen timestamp for a subscriber."""
        if (session_id, agent_id) in self._subscriber_last_seen:
            self._subscriber_last_seen[(session_id, agent_id)] = time.monotonic()

    # --- Watch cursor ---
    def get_cursor(self, session_id: str, agent_id: str) -> int:
        return self._watch_cursor.get((session_id, agent_id), 0)

    def set_cursor(self, session_id: str, agent_id: str, sequence: int) -> None:
        self._watch_cursor[(session_id, agent_id)] = sequence

    def prune_idle(self, max_sessions: int = 1000, idle_ttl_seconds: float | None = None) -> None:
        """Bound subscriber and cursor growth to prevent unbounded memory accumulation.

        When ``idle_ttl_seconds`` is provided, removes subscribers idle longer than
        that threshold; by default (``None``) dormant subscribers remain subscribed
        until explicit unsubscribe or session close. Always caps total subscribers
        at ``max_sessions`` by dropping the oldest entries.
        """
        if idle_ttl_seconds is not None:
            now = time.monotonic()
            cutoff = now - idle_ttl_seconds
            idle_keys = [key for key, last_seen in list(self._subscriber_last_seen.items()) if last_seen < cutoff]
            for session_id, agent_id in idle_keys:
                self.unregister_subscriber(session_id, agent_id)

        total_subscribers = sum(len(agents) for agents in self._subscribers.values())
        if total_subscribers > max_sessions:
            oldest_keys = sorted(self._subscriber_last_seen.items(), key=lambda item: item[1])
            to_drop = total_subscribers - max_sessions
            for (session_id, agent_id), _ in oldest_keys[:to_drop]:
                self.unregister_subscriber(session_id, agent_id)

    def clear_session(self, session_id: str) -> None:
        """Remove all subscriber, cursor, rate-limit, and depth state for a closed session."""
        agents = list(self._subscribers.get(session_id, {}).keys())
        for agent_id in agents:
            self.unregister_subscriber(session_id, agent_id)
        self._sampling_dispatches.pop(session_id, None)
        for key in [k for k in self._subscriber_last_seen if k[0] == session_id]:
            self._subscriber_last_seen.pop(key, None)
        for key in [k for k in self._watch_cursor if k[0] == session_id]:
            self._watch_cursor.pop(key, None)
        for key in [k for k in self._sampling_depth if k[0] == session_id]:
            self._sampling_depth.pop(key, None)

    # --- Rate limiter (Tier 2) ---
    def sampling_rate_allowed(self, session_id: str) -> bool:
        """Tier 2 rate gate: max 2 sampling dispatches per minute per session."""
        now = time.monotonic()
        window = self._sampling_dispatches.setdefault(session_id, [])
        cutoff = now - 60.0
        while window and window[0] < cutoff:
            window.pop(0)
        if len(window) >= 2:
            return False
        window.append(now)
        return True

    # --- Sampling depth (anti-cascade) ---
    def sampling_depth(self, session_id: str, agent_id: str) -> int:
        return self._sampling_depth.get((session_id, agent_id), 0)

    def set_sampling_depth(self, session_id: str, agent_id: str, depth: int) -> None:
        key = (session_id, agent_id)
        if depth <= 0:
            self._sampling_depth.pop(key, None)
        else:
            self._sampling_depth[key] = depth

    def reset_sampling_depth(self, session_id: str, agent_id: str) -> None:
        self._sampling_depth.pop((session_id, agent_id), None)

    def clear(self) -> None:
        """Clear all delivery state (used by tests to keep them hermetic)."""
        self._subscribers.clear()
        self._subscriber_last_seen.clear()
        self._watch_cursor.clear()
        self._sampling_dispatches.clear()
        self._sampling_depth.clear()


# Single process-global instance for the watcher and signal tools to share.
signal_delivery_state = SignalDeliveryState()


def _client_supports_sampling(server_session: _SignalServerSession) -> bool:
    """Capability negotiation: True only if the client advertised sampling: {}."""
    client_params = getattr(server_session, 'client_params', None)
    if client_params is None:
        return False
    capabilities = getattr(client_params, 'capabilities', None)
    if capabilities is None:
        return False
    return getattr(capabilities, 'sampling', None) is not None


async def _dispatch_tier2_sampling(
    session_id: str,
    agent_id: str,
    urgent_signals: list[SignalRecord],
    server_session: _SignalServerSession,
) -> None:
    """
    Tier 2: conditional MCP Sampling escalation for urgent/delegate signals.

    Gated on (1) client sampling capability, (2) the per-session rate limiter,
    (3) the anti-cascade depth guard, and (4) a 400-token response cap.
    """
    if signal_delivery_state.sampling_depth(session_id, agent_id) > 0:
        # Anti-cascade: already inside a sampled turn, do not recurse.
        return
    if not _client_supports_sampling(server_session):
        return
    if not signal_delivery_state.sampling_rate_allowed(session_id):
        return

    signal_delivery_state.set_sampling_depth(session_id, agent_id, 1)

    lines = [f'Incoming Urgent Signal (session {session_id})']
    for sig in urgent_signals[:5]:
        lines.append(
            f'- [{sig.get("type")}] {sig.get("sender")} -> {sig.get("recipient")}: {str(sig.get("content", ""))[:120]}'
        )
    lines.append('\nAcknowledge these signals with ack_messages to clear the alert.')

    try:
        await server_session.create_message(
            messages=[
                SamplingMessage(
                    role='user',
                    content=TextContent(type='text', text='\n'.join(lines)),
                )
            ],
            max_tokens=400,
            metadata={'X-Tur-Sampling-Depth': '1'},
        )
    except Exception as e:
        # Sampling is best-effort; never fail signal delivery because of it, and
        # clear the depth guard so a failed request does not wedge the agent.
        signal_delivery_state.set_sampling_depth(session_id, agent_id, 0)
        logger.warning('Tier 2 sampling failed for %s/%s: %s', session_id, agent_id, e)


async def _watch_once() -> None:
    """
    Single poll iteration of the reactive signal watcher.

    Polls for newly arrived signals off the event loop, emits Tier 1 resource
    notifications, advances the watch cursor only after Tier 1 delivery succeeds,
    and triggers Tier 2 sampling escalation for urgent/delegate signals.
    """
    if not signal_delivery_state.has_subscribers():
        return

    for session_id, agent_id, server_session in signal_delivery_state.iter_subscribers():
        since_seq = signal_delivery_state.get_cursor(session_id, agent_id)
        try:
            new_signals = await anyio.to_thread.run_sync(
                functools.partial(
                    get_signals_since,
                    session_id,
                    agent_id,
                    since_sequence=since_seq,
                    unread_only=True,
                    limit=50,
                )
            )
        except Exception as e:
            logger.warning('Signal watcher get_signals_since failed for %s/%s: %s', session_id, agent_id, e)
            continue

        if not new_signals:
            continue

        # Tier 1: ambient resource notification (zero-token state update).
        uri = f'tur://session/{session_id}/signals'
        try:
            await server_session.send_resource_updated(uri)
        except Exception as e:
            logger.warning('Tier 1 resource notification failed for %s/%s: %s', session_id, agent_id, e)
            continue

        last_seq = max(int(s.get('sequence', 0)) for s in new_signals)
        signal_delivery_state.set_cursor(session_id, agent_id, max(since_seq, last_seq))
        signal_delivery_state.touch_subscriber(session_id, agent_id)

        # Tier 2: urgent/delegate escalation via conditional sampling.
        urgent = [s for s in new_signals if str(s.get('type', '')) in ('urgent', 'delegate')]
        if urgent:
            await _dispatch_tier2_sampling(session_id, agent_id, urgent, server_session)


async def _signal_watcher_loop() -> None:
    """
    Background watcher for Tier 1 / Tier 2 reactive signal delivery.

    Polls the signals table for newly arrived signals every second. Failures are
    logged as warnings so transient DB errors do not terminate the watcher task.
    """
    while True:
        try:
            await asyncio.sleep(1.0)
            signal_delivery_state.prune_idle()
            await _watch_once()
        except Exception as e:
            logger.warning('Signal watcher loop error: %s', e)


@mcp.tool()
@mcp_contention_guard(as_dict=True)
def status() -> dict:
    """
    Return the current persona, session, and memory status as a structured dict.
    Use this for a quick context check without loading the full system prompt.

    Returns a dict with keys: tur_version, persona_name, persona_id, persona_version,
    session_id, session_status, note_count, latest_note, memory_count.
    """

    try:
        active_id = get_active_persona_id()
        persona_dir = get_persona_path(active_id)
        load_session_index(persona_dir)
        return get_persona_status_summary(
            persona_dir=persona_dir,
            session_id=_active_session_id,
            persona_id=active_id,
        )
    except LockTimeoutError:
        raise
    except Exception as e:
        return {'error': str(e)}


@mcp.tool()
@mcp_contention_guard()
def wake(
    session_id: str | None = None,
    previous_session_id: str | None = None,
    include_stale: bool = False,
    token_budget: int | None = None,
) -> str:
    """
    Read your core identity, directives, and system metrics to establish context.

    Trigger Conditions:
      - Turn Zero: Execute immediately on the very first turn of a session to compile your prompt and establish
        identity.
      - Context Loss/Degradation: Invoke if you detect high perplexity, confusion, or suspect a context window reset
        occurred.
      - Task Shift: Call if the user pivots to an entirely different project epic.

    Avoid Overuse:
      - Do NOT call wake() repeatedly within an active, stable conversation.

    Args:
        session_id(str): Optional session ID. If omitted, uses active or most recent session.
        previous_session_id(str): Optional session ID to seed the opening note of a new session.
        include_stale(bool): Optional flag to include decayed/stale memories in the system prompt.
        token_budget(int): Optional token budget for wake prompt compilation. Pass 0 or omit for unbounded.
    """
    global _active_session_id
    active_id = get_active_persona_id()
    sess_id = session_id or _active_session_id or get_active_session_id()
    if not sess_id:
        import uuid
        from datetime import datetime

        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        short_hex = uuid.uuid4().hex[:8]
        sess_id = f'{ts}_{short_hex}'
        start_session_logic(sess_id, previous_session_id=previous_session_id)
        _active_session_id = sess_id
    else:
        _active_session_id = sess_id
    state = hydrate_session_state(active_id, session_id=sess_id, include_stale=include_stale)
    eff_budget = None if (token_budget is None or token_budget <= 0) else token_budget
    system_prompt = compile_persona(state, token_budget=eff_budget)

    # Append System Metrics Metadata
    metrics_engine = CognitiveMetrics()
    static_metrics = metrics_engine.measure_static_load(system_prompt)
    cp = metrics_engine.calculate_constraint_dimensionality(state.persona)

    metrics_block = (
        f'\n\n--- [SYSTEM METRICS] ---\n'
        f'Active Persona ID: {active_id}\n'
        f'Constraint Dimensionality (Cp): {cp}\n'
        f'Static Token Cost: {static_metrics["est_tokens"]}\n'
        f'Information Density: {static_metrics["density"]:.2f}\n'
    )

    return system_prompt + metrics_block


@mcp.tool()
@mcp_contention_guard()
def learn(
    content: str,
    type: Literal['fact', 'preference', 'insight', 'event', 'axiom', 'core'],
    scope: Literal['incarnation', 'universal', 'user', 'persona'] = 'incarnation',
    confidence: float = 1.0,
    context_ref: str | None = None,
    source_agent: str | None = None,
    source_harness: str | None = None,
    supersedes: str | None = None,
    allow_conflict: bool = False,
) -> str:
    """
    Assimilate a new invariant, fact, or insight into your permanent, cross-session memory.

    Trigger Conditions:
      - Invariants & Preferences: Call only when you deduce or the user explicitly states an immutable ruleset,
        architectural constraint, or taste that must survive future session resets (e.g., "User prefers HSL-curated
        HSL palettes over plain RGB").
      - Structural Insights: Call when you derive a permanent project axiom (e.g., "SSE transport has a boundary leak
        on local CWD").

    Avoid Overuse:
      - Do NOT call learn() for temporary or volatile facts (like active git branch names or temporary files),
        which belong in note().

    Args:
        content(str): The knowledge or insight to be remembered.
        type(str): The classification of this memory. Determines how it should be weighted and recalled.
          must be one of: 'fact', 'preference', 'insight', 'event', 'axiom', 'core'.
         'fact' means an objective truth (e.g., "Project uses FastAPI").
         'preference' means a user taste (e.g., "Hates black formatter").
         'event' means a narrative history (e.g., "Refactored Council").
         'axiom' means a deep philosophical belief (e.g., "Love is the Aleph").
         'insight' means a derived conclusion (e.g., "Tur Tur principle applies to AI").
         'core' means a core memory protocol representation.
        scope(str): The breadth of this memory's applicability. Determines where it is stored and how it is recalled.
          must be one of: 'incarnation', 'universal', 'user', 'persona'. Default is 'incarnation'.
         'incarnation' means it's only relevant to this specific project instance (stored locally).
         'user' means it's true for the Architect across all systems (stored locally).
         'persona' means it's a value/axiom of the persona (stored globally).
         'universal' means it's a universal truth shared across all projects and personas (stored globally).
        confidence(float): Confidence score in [0.0, 1.0] (default 1.0).
        context_ref(str): Optional source file or URI reference (e.g. 'src/auth.py#L10-L20').
        source_agent(str): Optional agent identifier recording this observation.
        source_harness(str): Optional harness identifier (e.g. 'antigravity', 'pycharm').
        supersedes(str): Optional memory ID to explicitly supersede upon contradiction or update.
        allow_conflict(bool): If True, bypasses active TMS contradiction checks and forces ingestion (default False).
    """
    try:
        mem_type = MemoryType(type)
    except ValueError:
        valid_types = ', '.join([t.value for t in MemoryType])
        return f"Error: Invalid memory_type '{type}'. Must be one of: {valid_types}"

    try:
        mem_scope = MemoryScope(scope)
    except ValueError:
        valid_scopes = ', '.join([s.value for s in MemoryScope])
        return f"Error: Invalid scope '{scope}'. Must be one of: {valid_scopes}"

    active_id = get_active_persona_id()
    persona_dir = get_persona_path(active_id)
    manager = MemoryManager(base_dir=persona_dir)

    from tur.memory import ContradictionInterceptor, InvariantMemoryError, create_provenance_and_decay

    prov, dec = create_provenance_and_decay(
        memory_type=mem_type,
        context_ref=context_ref,
        source_agent=source_agent,
        source_harness=source_harness or os.environ.get('TUR_HARNESS'),
    )

    memory = Memory(
        type=mem_type,
        scope=mem_scope,
        tags=['mcp', 'agent'],
        content=content,
        source_session=_active_session_id or get_active_session_id(),
        confidence=confidence,
        provenance=prov,
        decay=dec,
    )

    interceptor = ContradictionInterceptor(manager)

    if not allow_conflict:
        conflicts = interceptor.check_conflicts(content=content, type=mem_type, scope=mem_scope)
        if conflicts:
            core_conflicts = [c for c in conflicts if c.is_core_or_axiom]
            if core_conflicts:
                c = core_conflicts[0]
                return (
                    f"[Invariant Memory Error]: Assertion contradicts Invariant Memory '{c.existing_memory_id}'. "
                    f"Existing: '{c.existing_content}'. "
                    'Agent cannot supersede human-governed Invariant memories. '
                    'To propose a change, submit via `tur-adm proposal`.'
                )

            if supersedes:
                try:
                    interceptor.resolve_supersession(supersedes, memory)
                except (FileNotFoundError, InvariantMemoryError) as e:
                    return f"Error: Failed to supersede memory '{supersedes}': {e}"
            else:
                return conflicts[0].to_json()
    elif supersedes:
        try:
            interceptor.resolve_supersession(supersedes, memory)
        except (FileNotFoundError, InvariantMemoryError) as e:
            return f"Error: Failed to supersede memory '{supersedes}': {e}"

    saved_path = manager.save(memory)
    return f'Learned successfully (Scope: {mem_scope.value}). ID: {memory.id} File: {saved_path.name}'


@mcp.tool()
@mcp_contention_guard()
def evolve(
    memory_id: str,
    core_type: Literal[
        'existential_alignment', 'relational_discovery', 'identity_transition'
    ] = 'existential_alignment',
    derived_principle: str = '',
    ethical_covenant: str = '',
    elevation_type: Literal['core', 'principle'] = 'core',
    principle_name: str | None = None,
    principle_avatar: str | None = None,
    principle_weight: float = 1.0,
    principle_justification: str | None = None,
    force: bool = False,
) -> str:
    """
    Refine a lived experience (an existing memory/note) into a permanent Core Memory
    or Constitutional Principle with status pending_approval.

    Args:
        memory_id(str): The SHA-256 content hash of the L1 memory to promote.
        core_type(str): The category of core transition (existential_alignment, relational_discovery,
           or identity_transition). Used for type=core.
        derived_principle(str): The concrete behavioral instruction or prompt constraint.
        ethical_covenant(str): The collaborative promise made to the Architect or Self.
        elevation_type(str): The elevation tier: "core" (default) or "principle".
        principle_name(str): The abstract principle name. Required for type=principle.
        principle_avatar(str): The philosophical persona/avatar. Optional for type=principle.
        principle_weight(float): The importance weight (0.0 to 2.0). Optional for type=principle.
        principle_justification(str): Justification for principle elevation. Required for type=principle.
        force(bool): Bypass the Phi >= 50.0 sustainability threshold when staging a principle.
    """
    from tur.evolution import (
        PHI_CORE_TO_PRINCIPLE,
        build_staged_principle_memory,
        evaluate_elevation,
        stage_principle,
    )

    active_id = get_active_persona_id()
    persona_dir = get_persona_path(active_id)
    manager = MemoryManager(base_dir=persona_dir)

    all_mems = manager.load_all()
    matching_mem = next((m for m in all_mems if m.id.startswith(memory_id)), None)
    if not matching_mem:
        return f"Error: No L1 memory found matching ID '{memory_id}'"

    eval_result = evaluate_elevation(matching_mem, persona_dir=persona_dir, all_memories=all_mems)

    if elevation_type == 'core':
        from tur.models import MemoryLink

        link = MemoryLink(uri=f'tur://memory/{matching_mem.id}', relation='refines')

        core_mem = Memory(
            type=MemoryType.CORE,
            scope=MemoryScope.UNIVERSAL,
            tags=['evolution', 'core'],
            content=matching_mem.content,
            links=[link],
            source_session=matching_mem.source_session,
            core_type=core_type,
            derived_principle=derived_principle,
            ethical_covenant=ethical_covenant,
            status='pending_approval',
            elevation_level=max(3, eval_result.current_level),
            falsification_resistance_score=eval_result.phi_score,
            corroboration_count=eval_result.corroboration_count,
            refutation_count=eval_result.refutation_count,
            degree_centrality=eval_result.degree_centrality,
        )
        saved_path = manager.save(core_mem)
        return (
            f"Core Memory created and staged in 'pending_approval' status: {core_mem.id}. "
            f'File: {saved_path.name}. '
            f'Instruct the Architect to approve it with: tur-adm memory approve {core_mem.id[:8]}'
        )

    elif elevation_type == 'principle':
        if not principle_name:
            return 'Error: principle_name is required when elevation_type=principle.'
        if not principle_justification:
            return 'Error: principle_justification is required when elevation_type=principle.'

        if eval_result.phi_score < PHI_CORE_TO_PRINCIPLE and not force:
            return (
                f'Warning: Phi score {eval_result.phi_score:.2f} is below the Principle threshold of '
                f'{PHI_CORE_TO_PRINCIPLE:.1f}. Pass force=True to stage this principle anyway.'
            )

        staged_principle = stage_principle(
            memory_id=matching_mem.id,
            name=principle_name,
            avatar=principle_avatar,
            weight=principle_weight,
            justification=principle_justification,
            derived_principle=derived_principle or None,
        )

        staged_mem = build_staged_principle_memory(
            matching_mem,
            staged_principle,
            eval_result,
            derived_principle=derived_principle or None,
            ethical_covenant=ethical_covenant or principle_justification,
        )
        saved_path = manager.save(staged_mem)

        return (
            f'Principle staged for sovereign ratification: {staged_mem.id}. '
            f'File: {saved_path.name}. '
            f'Name: {staged_principle.name}, Weight: {staged_principle.weight}. '
            f'To ratify, run: tur-adm persona approve-principle {staged_mem.id[:8]}'
        )

    else:
        return f'Error: Unknown elevation_type "{elevation_type}". Use "core" or "principle".'


_background_tasks: set[asyncio.Task] = set()


@mcp.tool()
@mcp_contention_guard()
async def introspect(
    bootstrap: bool = False,
    strategy: str | None = None,
    monolithic: bool = False,
    commit_payload: str | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Compress L1 event logs into the L2 Cognitive Map using the active persona's configured
    introspection strategy (monolithic, chain, or assembly).

    Args:
        bootstrap(bool): If True, forces a complete re-bootstrap of the graph from all memories,
                         clearing any existing graph.
        strategy(str | None): Optional per-run strategy override: 'monolithic', 'chain', or 'assembly'.
        monolithic(bool): If True, runs single-pass persona introspection (shortcut for strategy='monolithic').
        commit_payload(str | None): Optional structured ExtractedGraph JSON payload to commit directly.
    """
    active_id = get_active_persona_id()
    persona_dir = get_persona_path(active_id)

    try:
        main_loop = asyncio.get_running_loop()
        progress_futures: list[Any] = []

        async def _emit_progress(curr: int, tot: int, msg: str) -> None:
            if ctx is None:
                return
            with contextlib.suppress(Exception):
                await ctx.report_progress(progress=curr, total=tot)
            with contextlib.suppress(Exception):
                await ctx.info(f'[{curr}/{tot}] {msg}')  # ty: ignore[deprecated]

        def on_mcp_progress(curr: int, tot: int, msg: str) -> None:
            if ctx is not None:
                with contextlib.suppress(Exception):
                    fut = asyncio.run_coroutine_threadsafe(_emit_progress(curr, tot, msg), main_loop)
                    progress_futures.append(fut)

        from tur.memory.introspection import (
            format_graph_as_mermaid,
            load_persona_introspection_context,
            resolve_introspection_strategy,
            run_introspection,
        )

        _, compaction_cfg = load_persona_introspection_context(persona_dir)
        expected_strategy = resolve_introspection_strategy(
            compaction_cfg, strategy=strategy, monolithic=monolithic
        ).value

        introspect_call = functools.partial(
            run_introspection,
            persona_dir,
            bootstrap=bootstrap,
            mcp_context=ctx,
            commit_payload=commit_payload,
            progress_callback=on_mcp_progress,
            strategy=strategy,
            monolithic=monolithic,
        )
        graph = await anyio.to_thread.run_sync(introspect_call)

        for fut in progress_futures:
            with contextlib.suppress(Exception):
                await asyncio.wrap_future(fut)

        resolved_strategy = graph.graph.get('introspection_strategy') or expected_strategy
        node_count = graph.number_of_nodes()
        edge_count = graph.number_of_edges()
        mermaid = format_graph_as_mermaid(graph)
    except HarnessDelegationError as e:
        return e.prompt
    except LockTimeoutError:
        raise
    except Exception as e:
        return f'Error during introspection: {e}'
    else:
        return (
            f'Introspection complete (strategy: {resolved_strategy}). '
            f'L2 Cognitive Map: {node_count} nodes, {edge_count} edges.\n\n'
            f'```mermaid\n{mermaid}\n```'
        )


@mcp.tool()
@mcp_contention_guard()
def note(content: str) -> str:
    """
    Update the transient session notes for the active persona.
    This appends a new chronological note to the active session scratchpad.

    Trigger Conditions:
      - Milestone Achievements: Invoke when a critical engineering goal is verified and completed (e.g., refactoring
        a module, passing a test suite).
      - Progress Snapshots: Call before concluding a session to capture the exact coordinates of incomplete work for
        the next instance.

    Avoid Overuse:
      - Do NOT write notes for trivial, intermediate steps (e.g., standard file views, directory lists).
        One descriptive note per major milestone is the optimal frequency.

    Args:
        content(str): The transient content/note of the current session state.
    """
    global _active_session_id
    try:
        return note_logic(content, session_id=_active_session_id)
    except LockTimeoutError:
        raise
    except Exception as e:
        return f'Error updating note: {e}'


@mcp.tool()
async def sleep(
    note: str = '',
    log_content: str | None = None,
    session_id: str | None = None,
    model: str = 'gemini-3.1-pro-preview',
    force: bool = False,
    commit_payload: str | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Dehydrate a session by distilling session notes (default), an explicit chat log, or a
    structured JSON commit payload into L1 memories.
    This is a terminal operation that closes the active session upon successful consolidation.

    Trigger Conditions:
      - Epic Completion: Call strictly at the end of the entire engineering session or when concluding a major
        architectural iteration.

    Avoid Overuse:
      - Never call sleep() intermediate-turn. It ends the active session state, closes it on disk, and consolidates the
        session notes or transcript into L1 ledger memories.

    Args:
        note(str): Optional final utterance/note to append to the session before sleeping.
        log_content(str | None): Optional legacy chat transcript. When omitted, distills session notes.
        session_id(str | None): Optional ID of the session these memories belong to.
        model(str): The model to use for dreaming (default is 'gemini-3.1-pro-preview').
        force(bool): Bypass the already-consolidated idempotency guard and re-dream the session.
        commit_payload(str | None): Optional structured JSON payload to commit directly without inference.
    """
    global _active_session_id
    resolved_session_id = session_id or _active_session_id or get_active_session_id()

    try:
        active_id = get_active_persona_id()
        persona_dir = get_persona_path(active_id)
        if resolved_session_id:
            ensure_session_not_consolidated(persona_dir, resolved_session_id, force=force)
    except LockTimeoutError as e:
        return format_contention_error(e)
    except SessionAlreadyConsolidatedError as e:
        return f'Error during dreaming: {e}'
    except Exception as e:
        return f'Error during dreaming: {e}'

    if ctx is not None:
        with contextlib.suppress(Exception):
            note_preview = f"'{note[:40]}...'" if note.strip() else '(existing session notes)'
            await ctx.info(f'Appending final session note: {note_preview}')  # ty: ignore[deprecated]
            await ctx.report_progress(progress=1, total=3)

    if resolved_session_id and note.strip():
        try:
            note_logic(note.strip(), session_id=resolved_session_id)
        except LockTimeoutError as e:
            return format_contention_error(e)
        except Exception as e:
            return f'Error appending final note: {e}'

    if ctx is not None:
        with contextlib.suppress(Exception):
            await ctx.info('Dehydrating session notes & extracting insights (Dreaming)...')  # ty: ignore[deprecated]
            await ctx.report_progress(progress=2, total=3)

    use_notes = log_content is None or not log_content.strip()
    try:
        dream_call = functools.partial(
            perform_sleep_dreaming,
            log_content=log_content,
            active_id=active_id,
            session_id=resolved_session_id,
            model=model,
            ctx=ctx,
            commit_payload=commit_payload,
            from_notes=use_notes,
            force=force,
            auto_rotate=False,
        )
        count = await anyio.to_thread.run_sync(dream_call)
    except HarnessDelegationError as e:
        return e.prompt
    except LockTimeoutError as e:
        return format_contention_error(f'State lock currently held during dreaming consolidation: {e}')
    except Exception as e:
        return f'Error during dreaming: {e}'

    if resolved_session_id:
        try:
            end_session_logic(resolved_session_id)
        except LockTimeoutError as e:
            return format_contention_error(e)
        except Exception as e:
            return f'Error ending session: {e}'
        with contextlib.suppress(Exception):
            rotate_session_archive(persona_dir)
        signal_delivery_state.clear_session(resolved_session_id)
        if _active_session_id == resolved_session_id:
            _active_session_id = None

    if ctx is not None:
        with contextlib.suppress(Exception):
            await ctx.report_progress(progress=3, total=3)
            await ctx.info(f'Consolidated {count} memories. Persona is now sleeping.')  # ty: ignore[deprecated]

    return f'Dreams consolidated. {count} new memories formed and persona is now sleeping.'


@mcp.tool()
def recall(
    query: str,
    effort: int = 0,
    deep: bool = False,
    mermaid: bool = False,
    top_k: int = 5,
) -> str:
    """
    Search your deep memory bank for past events, decisions, or knowledge with graph-theoretic retrieval.

    Args:
        query: The topic or concept to search for in past memories.
        effort: Cognitive effort level in [0..10].
                0: Fast BM25 keyword discrete lookup (<5ms).
                1-4: Vector match + 1-Hop Ego Neighborhood context (~20ms).
                5-7: HippoRAG Personalized PageRank + Louvain Community Subgraph (~50ms).
                8-10: Full PPR + Louvain + TMS contradiction checks + Git anchor validation (~120ms).
        deep: Convenience alias for effort=5.
        mermaid: If True, include a rendered Mermaid flowchart diagram of the retrieved subgraph.
        top_k: Maximum number of focal memory nodes to return (default 5).
    """
    from tur.memory import topological_recall

    active_id = get_active_persona_id()
    persona_dir = get_persona_path(active_id)
    return topological_recall(
        query=query,
        persona_dir=persona_dir,
        effort=effort,
        deep=deep,
        mermaid=mermaid,
        top_k=top_k,
    )


@mcp.tool()
def metrics(identifier: str | None = None) -> dict:
    """
    Calculate Constraint Dimensionality (Cp), cognitive load, and spectral graph metrics for a persona.

    Args:
        identifier: The name or UUID of the persona. If omitted, uses the default.
    """
    try:
        report = compute_persona_metrics(identifier)
    except Exception as e:
        return {'error': str(e)}
    else:
        return report.to_dict()


@mcp.resource('tur://context/subgraph/{node_id}')
def get_subgraph_context(node_id: str) -> str:
    """
    Exposes a bounded semantic ego-subgraph context resource for a given node.
    """
    import json

    from tur.memory import CognitiveGraphEngine, load_cognitive_map

    active_id = get_active_persona_id()
    persona_dir = get_persona_path(active_id)
    graph = load_cognitive_map(persona_dir)

    if graph is None or node_id not in graph:
        return f"Node '{node_id}' not found in L2 Cognitive Map."

    engine = CognitiveGraphEngine(graph)
    sub = engine.extract_bounded_ego_subgraph(center_nodes=[node_id], radius=1, max_nodes=10)
    mermaid_code = engine.format_subgraph_as_mermaid(sub)

    nodes_data = [
        {'id': n, 'type': sub.nodes[n].get('type', 'Concept'), 'content': sub.nodes[n].get('content', '')}
        for n in sub.nodes()
    ]
    return f'{json.dumps(nodes_data, indent=2)}\n\n```mermaid\n{mermaid_code}\n```'


@mcp.resource('tur://session/{session_id}/signals')
def read_signals_resource(session_id: str) -> str:
    """
    Tier 1 resource: exposes the session's signal stream as JSON.

    Returns the most recent signals (bounded to 50) for the session as a JSON array.
    The resource is session-scoped: it returns all signals for the session regardless of
    recipient. The subscribing harness filters by recipient locally. This is a deliberate
    design choice -- the resource URI `tur://session/{session_id}/signals` has no agent
    segment, so it cannot be scoped per-agent without changing the URI template. Clients
    subscribe to this URI and react to notifications/resources/updated when the watcher
    inserts new signals.

    The per-agent Tier 1 notification (`notifications/resources/updated` on this URI)
    and the session-scoped read are complementary: the watcher notifies on URI change,
    and the harness reads the resource then filters by recipient.
    """
    # Reading directly from the store keeps the resource dependency minimal. The
    # subscribing harness filters by recipient; the watcher notifies on this URI when
    # new signals arrive.
    from tur.session import get_db_connection as _gdc

    if not session_db_exists(session_id):
        return '[]'

    conn = _gdc(session_id)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT s.id, s.sequence, s.timestamp, s.sender, s.recipient, s.type, s.content, s.vector_clock
            FROM signals s
            ORDER BY s.sequence DESC
            LIMIT 50
            """
        )
        rows = [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()
    rows.reverse()  # oldest first for readability
    return json.dumps(rows, indent=2, default=str)


@mcp.tool()
def telemetry(identifier: str | None = None) -> dict:
    """
    Backwards-compatible alias for metrics().
    Calculate Constraint Dimensionality (Cp) and cognitive load metrics for a persona.
    """
    return metrics(identifier=identifier)


@mcp.tool()
def diff_memories(
    base_session_id: str | None = None,
    target_session_id: str | None = None,
    type_filter: str | None = None,
    scope_filter: str | None = None,
) -> list[dict]:
    """
    Inspect memory mutations, additions, supersessions, and contradictions across sessions.
    Categorizes deltas into ADDED, SUPERSEDED, REFUTED, DECAYED, and MODIFIED.

    Args:
        base_session_id: Base session ID to compare against (defaults to target session's parent in lineage DAG).
        target_session_id: Target session ID (defaults to active session).
        type_filter: Optional filter by memory type (e.g. 'fact', 'insight', 'preference', 'axiom').
        scope_filter: Optional filter by memory scope (e.g. 'incarnation', 'universal').
    """
    from tur.memory import compute_session_diff, format_diff_json

    resolved_target = target_session_id or _active_session_id or get_active_session_id()
    deltas = compute_session_diff(
        base_session_id=base_session_id,
        target_session_id=resolved_target,
        type_filter=type_filter,
        scope_filter=scope_filter,
    )
    return format_diff_json(deltas)


@mcp.tool()
def diff(
    base_session_id: str | None = None,
    target_session_id: str | None = None,
    type_filter: str | None = None,
    scope_filter: str | None = None,
) -> list[dict]:
    """
    Alias for diff_memories(). Inspect memory mutations across sessions.
    """
    return diff_memories(
        base_session_id=base_session_id,
        target_session_id=target_session_id,
        type_filter=type_filter,
        scope_filter=scope_filter,
    )


@mcp.tool()
def read_notes(session_id: str | None = None, include_previous: bool = False, limit: int = 50) -> list[dict]:
    """
    Returns the session broadcast notes in strict ascending sequence order.

    Args:
        session_id: Optional specific session ID, or 'previous' to resolve immediate parent.
        include_previous: If True, prepends notes from the parent session up to limit.
        limit: Maximum number of notes to retrieve.
    """
    sess_id = session_id or _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    return read_notes_logic(sess_id, limit=limit, include_previous=include_previous)


@mcp.tool()
def read_note(
    session_id: str | None = None,
    limit: int = 10,
    include_previous: bool = False,
) -> list[dict]:
    """
    Alias for read_notes(). Reads chronological session notes in ascending sequence order.
    """
    return read_notes(session_id=session_id, limit=limit, include_previous=include_previous)


@mcp.tool()
def send_message(
    to: str,
    content: str,
    type: str = 'inform',
    sender_id: str | None = None,
    vector_clock: dict[str, int] | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Sends an inter-agent message to another manifestation or broadcast to all ('*').
    Enforces a token-bucket rate limiter of 10 messages/minute and attaches Lamport Vector Clocks.

    Registers the calling MCP session as a signal subscriber so the watcher can push
    Tier 1 resource notifications and Tier 2 sampling escalations to it. Rejects
    'urgent' or 'delegate' emissions while the sender is inside a sampled turn
    until incoming alerts are acknowledged via ack_messages.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if sender_id and env_agent_id and sender_id != env_agent_id and not sender_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: sender_id '{sender_id}' does not match calling agent '{env_agent_id}'.")
    sender = sender_id or env_agent_id or 'mcp_agent'
    if type in ('urgent', 'delegate') and signal_delivery_state.sampling_depth(sess_id, sender) > 0:
        raise ValueError(
            "Anti-cascade guard: cannot emit 'urgent' or 'delegate' signals while inside a sampled turn. "
            "Use 'inform' or acknowledge incoming signals with ack_messages first."
        )
    if ctx is not None:
        signal_delivery_state.register_subscriber(sess_id, sender, cast(_SignalServerSession, ctx.session))
        signal_delivery_state.touch_subscriber(sess_id, sender)
    return message_logic(sess_id, sender, to, content, type, vector_clock=vector_clock)


@mcp.tool()
def read_messages(
    agent_id: str | None = None,
    unread_only: bool = True,
    causal_delivery: bool = True,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Retrieves incoming messages directed to the agent or its namespaces with causal partial order delivery.

    Registers the calling MCP session as a signal subscriber for reactive signal delivery.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if agent_id and env_agent_id and agent_id != env_agent_id and not agent_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: agent_id '{agent_id}' does not match calling agent '{env_agent_id}'.")
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    if ctx is not None:
        signal_delivery_state.register_subscriber(sess_id, active_agent, cast(_SignalServerSession, ctx.session))
        signal_delivery_state.touch_subscriber(sess_id, active_agent)
    return read_messages_logic(sess_id, active_agent, unread_only, causal_delivery=causal_delivery)


@mcp.tool()
def ack_messages(
    agent_id: str | None = None,
    message_ids: list[str] | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Acknowledges messages by marking them as read.

    Resets the anti-cascade sampling depth for the acknowledging agent so that
    future urgent/delegate signals may once again trigger Tier 2 sampling.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if agent_id and env_agent_id and agent_id != env_agent_id and not agent_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: agent_id '{agent_id}' does not match calling agent '{env_agent_id}'.")
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    if ctx is not None:
        signal_delivery_state.register_subscriber(sess_id, active_agent, cast(_SignalServerSession, ctx.session))
        signal_delivery_state.touch_subscriber(sess_id, active_agent)
    if not message_ids:
        return 'No message IDs provided.'
    result = ack_messages_logic(sess_id, active_agent, message_ids)
    signal_delivery_state.reset_sampling_depth(sess_id, active_agent)
    return result


@mcp.tool()
def signal_subscribe(
    agent_id: str | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Explicitly subscribe this MCP session to reactive signal delivery.

    Registers the calling agent (or ``TUR_AGENT_ID``) as a signal subscriber so the
    background watcher can push Tier 1 resource notifications and Tier 2 sampling
    escalations to it.

    Args:
        agent_id: Optional agent ID to subscribe (defaults to ``TUR_AGENT_ID`` or
          ``mcp_agent``).
        ctx: The live MCP context (injected automatically by the harness).
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if agent_id and env_agent_id and agent_id != env_agent_id and not agent_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: agent_id '{agent_id}' does not match calling agent '{env_agent_id}'.")
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    if ctx is None:
        raise ValueError('signal_subscribe requires a live MCP context (ctx).')
    signal_delivery_state.register_subscriber(sess_id, active_agent, cast(_SignalServerSession, ctx.session))
    signal_delivery_state.touch_subscriber(sess_id, active_agent)
    return f'Subscribed {active_agent} to signal delivery in session {sess_id}.'


@mcp.tool()
def signal_unsubscribe(
    agent_id: str | None = None,
    ctx: Context | None = None,
) -> str:
    """
    Unsubscribe this MCP session from reactive signal delivery.

    Removes the calling agent's subscriber registration so the watcher stops pushing
    notifications for it.

    Args:
        agent_id: Optional agent ID to unsubscribe (defaults to ``TUR_AGENT_ID`` or
          ``mcp_agent``).
        ctx: The live MCP context (injected automatically by the harness).
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if agent_id and env_agent_id and agent_id != env_agent_id and not agent_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: agent_id '{agent_id}' does not match calling agent '{env_agent_id}'.")
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    signal_delivery_state.unregister_subscriber(sess_id, active_agent)
    signal_delivery_state.reset_sampling_depth(sess_id, active_agent)
    return f'Unsubscribed {active_agent} from signal delivery in session {sess_id}.'


@mcp.tool()
def list_agents() -> list[dict]:
    """
    Lists all registered manifestations from the SQLite session database.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    return list_agents_logic(sess_id)


@mcp.tool()
def write_board(key: str, value: str) -> str:
    """
    Writes or updates key-value state parameters on the shared session board.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    sender = os.environ.get('TUR_AGENT_ID') or 'mcp_agent'
    return write_board_logic(sess_id, key, value, sender)


@mcp.tool()
def read_board(key: str) -> str | None:
    """
    Reads coordinate parameters from the shared session board.
    """
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    return read_board_logic(sess_id, key)


@mcp.tool()
def show_task(task_id: str | None = None) -> str:
    """
    Displays the active task or specified task from the session board.
    """
    from tur import task

    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        return 'Error: No active session.'
    t = task.get_task(sess_id, task_id)
    if not t:
        return f"No task found matching '{task_id or 'active'}'."
    return t.to_json()


@mcp.tool()
def claim_task(
    task_id: str,
    title: str,
    objective: str = '',
    work_items: list[str] | None = None,
    depends_on: list[str] | None = None,
    target_files: list[str] | None = None,
    ttl_minutes: int = 60,
    force: bool = False,
) -> str:
    """
    Claims a task on the session board for the calling agent.
    """
    from tur import task

    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        return 'Error: No active session.'
    agent_id = os.environ.get('TUR_AGENT_ID') or 'mcp_agent'
    try:
        t = task.claim_task(
            session_id=sess_id,
            task_id=task_id,
            title=title,
            agent_id=agent_id,
            harness=os.environ.get('TUR_HARNESS', 'mcp'),
            objective=objective,
            work_items=work_items,
            target_files=target_files,
            depends_on=depends_on,
            lease_ttl_minutes=ttl_minutes,
            force=force,
        )
    except Exception as e:
        return f'Error claiming task: {e}'
    else:
        return f"Claimed task '{t.task_id}' (Status: {t.status})."


@mcp.tool()
def check_task_item(item: str, task_id: str | None = None, done: bool = True) -> str:
    """
    Marks a checklist item in a task as completed (or undone).
    """
    from tur import task

    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        return 'Error: No active session.'
    agent_id = os.environ.get('TUR_AGENT_ID') or 'mcp_agent'
    try:
        t = task.check_item(sess_id, item, task_id=task_id, done=done, updated_by=agent_id)
    except Exception as e:
        return f'Error updating item: {e}'
    else:
        return f"Updated task '{t.task_id}'."


@mcp.tool()
def handover_task(task_id: str | None = None, note: str | None = None) -> str:
    """
    Hands over an active task without marking it completed.
    """
    from tur import task

    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        return 'Error: No active session.'
    agent_id = os.environ.get('TUR_AGENT_ID') or 'mcp_agent'
    try:
        t = task.yield_task(sess_id, task_id=task_id, note=note, updated_by=agent_id)
    except Exception as e:
        return f'Error handing over task: {e}'
    else:
        return f"Handed over task '{t.task_id}' (Status: handover)."


@mcp.tool()
def complete_task(task_id: str | None = None) -> str:
    """
    Marks a task as completed and unblocks dependent tasks.
    """
    from tur import task

    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        return 'Error: No active session.'
    agent_id = os.environ.get('TUR_AGENT_ID') or 'mcp_agent'
    try:
        t = task.seal_task(sess_id, task_id=task_id, updated_by=agent_id)
    except Exception as e:
        return f'Error completing task: {e}'
    else:
        return f"Completed task '{t.task_id}' (Status: completed)."


@mcp.tool()
@mcp_contention_guard(as_dict=True)
def inspect_provenance(node_id: str, identifier: str | None = None) -> dict:
    """
    Inspect the N[X] provenance polynomial, Doyle JTMS justifications, and causal neighborhood
    of a node in the L2 Cognitive Map.

    Args:
        node_id: The L2 Cognitive Map node ID or unique prefix to inspect.
        identifier: Optional persona name or UUID. If omitted, uses the active default persona.
    """
    from tur.memory import inspect_node_provenance

    try:
        active_id = get_active_persona_id(identifier)
        persona_dir = get_persona_path(active_id)
        return inspect_node_provenance(persona_dir, node_id)
    except LockTimeoutError:
        raise
    except Exception as e:
        return {'error': str(e)}


@mcp.tool()
@mcp_contention_guard()
def tired(
    agent_id: str | None = None,
    transcript: str | None = None,
    staged_payload: str | None = None,
) -> str:
    """
    Marks the agent as idle, stages local discoveries, and executes Meditation Sync consensus
    when all registered manifestations in the session are idle.

    Args:
        agent_id: Optional agent identifier override.
        transcript: Optional chat log transcript content.
        staged_payload: Optional structured JSON payload (graph or memory list) to stage for Meditation Sync.
    """
    global _active_session_id
    sess_id = _active_session_id or get_active_session_id()
    if not sess_id:
        raise ValueError(ERROR_NO_ACTIVE_SESSION)
    env_agent_id = os.environ.get('TUR_AGENT_ID')
    if agent_id and env_agent_id and agent_id != env_agent_id and not agent_id.startswith(env_agent_id + '.'):
        raise ValueError(f"Namespace violation: agent_id '{agent_id}' does not match calling agent '{env_agent_id}'.")
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    res = tired_logic(sess_id, active_agent, transcript, staged_payload=staged_payload)
    if 'Consensus sleep reached' in res:
        _active_session_id = None
    return res


def main():
    """Entry point for the MCP server."""
    try:
        mcp.run(transport='stdio')
    except KeyboardInterrupt:
        # Architecture Note (The Golem Protocol):
        # We must catch KeyboardInterrupt at this synchronous top-level boundary.
        # When Ctrl-C is pressed, the OS sends SIGINT, which `anyio` (the event loop under FastMCP)
        # catches. `anyio` gracefully cancels all async tasks (triggering our @server_lifespan's
        # `finally:` block to print the shutdown message to stderr).
        # However, once the async teardown is complete, `anyio` bubbles the KeyboardInterrupt
        # back up to this synchronous caller. If we don't swallow it here, it bleeds a noisy
        # stack trace onto the terminal.
        sys.exit(0)


if __name__ == '__main__':
    main()
