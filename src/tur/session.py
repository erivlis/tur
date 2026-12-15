import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict, TypeVar, cast
from uuid import UUID

import yaml

from tur._helpers import yaml_safe_load
from tur.locking import (
    FAST_LOCK_TIMEOUT_SECONDS,
    HEAVY_LOCK_TIMEOUT_SECONDS,
    ensure_no_active_migration,
    resolve_store_root,
    state_lock,
)
from tur.memory import MemoryManager
from tur.models import (
    MemoryLink,
    MemoryScope,
    MemoryType,
    Note,
    Persona,
    SessionAlreadyConsolidatedError,
    SessionConsolidationInfo,
    SessionEntry,
    SessionIndex,
    SessionNotes,
    SessionState,
    SystemState,
)
from tur.paths import is_global_path, resolve_workspace_dir
from tur.persona import get_active_persona_id, get_persona_path, load_persona
from tur.text import (
    SAFE_IDENTIFIER_RE,
    SESSION_ID_RE,
    is_safe_identifier,
    is_session_identifier,
)
from tur.user import get_user_profile
from tur.vector_clock import VectorClock

STATE_FILENAME = 'state.yaml'
SESSION_LOCK_FILENAME = 'session.lock'
LOCKS_DIRNAME = '.locks'
DEFAULT_SESSION_RETENTION_HORIZON = 20
ALEPH_CONSERVED_MSG = 'Status: Conserved. Aleph: Restored. Carry on, Lion.'
SAFE_IDENTIFIER_REGEX = SAFE_IDENTIFIER_RE
logger = logging.getLogger('tur.session')


class SignalRecord(TypedDict):
    """Typed shape of a signal row projected by ``get_signals_since``.

    Mirrors the columns of the SQLite ``signals`` table used by the EP-0123
    reactive signal watcher.
    """

    id: str
    sequence: int
    timestamp: str
    sender: str
    recipient: str
    type: str
    content: str
    vector_clock: str


def _to_naive_timestamp(dt: datetime) -> datetime:
    """Normalizes naive or timezone-aware datetimes to naive UTC for safe comparison."""
    if dt.tzinfo is not None:
        return dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def get_local_persona_dir(persona_dir: Path, workspace_dir: Path | None = None) -> Path:
    """
    Returns the project-local persona directory path for runtime state (sessions, notes).

    When *persona_dir* is a global path (~/.tur/...) the corresponding local mirror
    under the resolved workspace directory is returned. This function is a pure query —
    it does NOT create directories. Call ensure_local_persona_dir() when you need
    the directory to actually exist on disk.
    """
    if is_global_path(persona_dir):
        ws = workspace_dir or resolve_workspace_dir() or Path.cwd()
        return ws / '.tur' / 'personas' / persona_dir.name
    return persona_dir


def ensure_local_persona_dir(persona_dir: Path, workspace_dir: Path | None = None) -> Path:
    """
    Returns the project-local persona directory, creating it on disk if necessary.

    Use this instead of get_local_persona_dir() when you are about to write files
    into the directory. Callers that only *read* should use the pure getter.
    """
    local_dir = get_local_persona_dir(persona_dir, workspace_dir)
    local_dir.mkdir(parents=True, exist_ok=True)

    # Ensure .tur/.gitignore ignores lock files
    with contextlib.suppress(Exception):
        ws = workspace_dir or resolve_workspace_dir() or Path.cwd()
        tur_dir = ws / '.tur'
        if tur_dir.exists() and tur_dir.is_dir():
            gitignore = tur_dir / '.gitignore'
            content = gitignore.read_text(encoding='utf-8') if gitignore.exists() else ''
            rules = [r.strip() for r in content.splitlines() if r.strip()]
            needed = ['.locks/', '*.lock']
            added = False
            for n in needed:
                if n not in rules:
                    rules.append(n)
                    added = True
            if added:
                gitignore.write_text('\n'.join(rules) + '\n', encoding='utf-8')

    return local_dir


def load_session_index(persona_dir: Path, workspace_dir: Path | None = None) -> SessionIndex:
    """Loads the session index from sessions.yaml or returns an empty index."""
    index_path = get_local_persona_dir(persona_dir, workspace_dir) / 'sessions.yaml'  # read-only path query
    if index_path.exists():
        with contextlib.suppress(Exception), open(index_path, encoding='utf-8') as f:
            data: dict = yaml_safe_load(f) or {}
            return SessionIndex(**data)
    return SessionIndex(active_session_id=None, sessions=[])


def atomic_yaml_write(target_path: Path, data: Any) -> None:
    """Atomically write YAML data to target_path using tempfile and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = target_path.with_name(f'.tmp_{uuid.uuid4().hex}_{target_path.name}')
    try:
        with open(temp_file, 'w', encoding='utf-8') as f:
            yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
        os.replace(temp_file, target_path)
    finally:
        with contextlib.suppress(OSError):
            if temp_file.exists():
                temp_file.unlink()


def save_session_index(persona_dir: Path, index: SessionIndex, workspace_dir: Path | None = None):
    """Saves the session index to sessions.yaml atomically."""
    index_path = ensure_local_persona_dir(persona_dir, workspace_dir) / 'sessions.yaml'
    atomic_yaml_write(index_path, index.model_dump(mode='json'))


SESSION_ID_REGEX = SESSION_ID_RE


def validate_session_id(session_id: str) -> None:
    """Validates that a session_id conforms to safe alphanumeric format and prevents path traversal."""
    if not is_session_identifier(session_id):
        raise ValueError(f"Invalid session_id format: '{session_id}'. Must match ^[a-zA-Z0-9_-]+$")


def get_parent_session_id(session_id: str | None, persona_dir: Path | None = None) -> str | None:
    """
    Returns the parent session ID in the lineage DAG for the given session ID.
    Checks both the session flat YAML file (primary or archive) and sessions.yaml index.
    """
    if not session_id:
        return None
    validate_session_id(session_id)
    if persona_dir is None:
        active_id = get_active_persona_id()
        persona_dir = get_persona_path(active_id)

    # Check session YAML first (primary or archive)
    session_file = _resolve_session_notes_file(persona_dir, session_id)
    if session_file.exists():
        with contextlib.suppress(Exception), open(session_file, encoding='utf-8') as f:
            notes_data = yaml_safe_load(f)
            if notes_data and isinstance(notes_data, dict):
                parent_id = notes_data.get('parent_session_id')
                if parent_id:
                    return str(parent_id)

    # Fallback to session index
    index = load_session_index(persona_dir)
    for entry in index.sessions:
        if entry.id == session_id and entry.parent_session_id:
            return entry.parent_session_id

    return None


def get_session_lineage(session_id: str, persona_dir: Path | None = None, max_depth: int = 10) -> list[str]:
    """
    Traverses parent_session_id pointers up the DAG to return the lineage sequence:
    [session_id, parent_id, grandparent_id, ...] up to max_depth.
    Guards against cyclic loops via a visited set.
    """
    validate_session_id(session_id)
    if persona_dir is None:
        active_id = get_active_persona_id()
        persona_dir = get_persona_path(active_id)

    lineage: list[str] = [session_id]
    visited: set[str] = {session_id}
    curr = session_id

    while len(lineage) < max_depth:
        parent = get_parent_session_id(curr, persona_dir)
        if not parent or parent in visited:
            break
        visited.add(parent)
        lineage.append(parent)
        curr = parent

    return lineage


def get_session_file(persona_dir: Path, session_id: str, workspace_dir: Path | None = None) -> Path:
    """Returns the flat YAML file path for a session: sessions/<session_id>.yaml"""
    validate_session_id(session_id)
    return get_local_persona_dir(persona_dir, workspace_dir) / 'sessions' / f'{session_id}.yaml'  # read-only path query


def get_session_archive_dir(persona_dir: Path, workspace_dir: Path | None = None) -> Path:
    """Returns the archive directory for consolidated sessions: sessions/archive/"""
    return get_local_persona_dir(persona_dir, workspace_dir) / 'sessions' / 'archive'


def get_archived_session_file(
    persona_dir: Path,
    session_id: str,
    workspace_dir: Path | None = None,
) -> Path:
    """Returns the archived flat YAML file path: sessions/archive/<session_id>.yaml"""
    validate_session_id(session_id)
    return get_session_archive_dir(persona_dir, workspace_dir) / f'{session_id}.yaml'


def _resolve_session_notes_file(persona_dir: Path, session_id: str, workspace_dir: Path | None = None) -> Path:
    """Resolves active/primary session YAML path, falling back to archive if moved."""
    primary = get_session_file(persona_dir, session_id, workspace_dir=workspace_dir)
    if primary.exists():
        return primary
    archived = get_archived_session_file(persona_dir, session_id, workspace_dir=workspace_dir)
    if archived.exists():
        return archived
    return primary


def get_session_consolidation_info(
    persona_dir: Path,
    session_id: str,
    workspace_dir: Path | None = None,
) -> SessionConsolidationInfo:
    """Loads consolidation metadata for a session from YAML or index."""
    validate_session_id(session_id)
    session_file = _resolve_session_notes_file(persona_dir, session_id, workspace_dir=workspace_dir)
    if session_file.exists():
        with contextlib.suppress(Exception), open(session_file, encoding='utf-8') as f:
            notes_data = yaml_safe_load(f) or {}
            session_notes = SessionNotes(**notes_data)
            if session_notes.consolidation.consolidated:
                return session_notes.consolidation

    index = load_session_index(persona_dir, workspace_dir=workspace_dir)
    entry = next((s for s in index.sessions if s.id == session_id), None)
    if entry and entry.consolidation.consolidated:
        return entry.consolidation
    return SessionConsolidationInfo()


def ensure_session_not_consolidated(
    persona_dir: Path,
    session_id: str,
    force: bool = False,
    workspace_dir: Path | None = None,
) -> None:
    """Raises SessionAlreadyConsolidatedError if the session was already consolidated and force is False."""
    validate_session_id(session_id)
    if force:
        return
    info = get_session_consolidation_info(persona_dir, session_id, workspace_dir=workspace_dir)
    if info.consolidated:
        raise SessionAlreadyConsolidatedError(
            session_id,
            consolidated_at=info.consolidated_at,
            memory_count=len(info.derived_memory_ids),
        )


def mark_session_consolidated(
    persona_dir: Path,
    session_id: str,
    derived_memory_ids: list[str],
    model: str | None = None,
    note_count: int = 0,
    workspace_dir: Path | None = None,
) -> SessionConsolidationInfo:
    """
    Records consolidation provenance onto both session YAML and sessions.yaml index.
    Preserves and unions any previously derived_memory_ids on --force re-dreaming.
    """
    validate_session_id(session_id)

    session_lock = ensure_local_persona_dir(persona_dir, workspace_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
    with state_lock(session_lock, timeout=FAST_LOCK_TIMEOUT_SECONDS):
        session_file = _resolve_session_notes_file(persona_dir, session_id, workspace_dir=workspace_dir)
        index = load_session_index(persona_dir, workspace_dir=workspace_dir)
        existing_entry = next((s for s in index.sessions if s.id == session_id), None)

        session_notes: SessionNotes | None = None
        if session_file.exists():
            with open(session_file, encoding='utf-8') as f:
                raw_data = yaml_safe_load(f)
            if isinstance(raw_data, dict):
                session_notes = SessionNotes(**raw_data)
                session_notes.session_id = session_notes.session_id or session_id

        prior_ids: list[str] = []
        if session_notes and session_notes.consolidation.derived_memory_ids:
            prior_ids.extend(session_notes.consolidation.derived_memory_ids)
        if existing_entry and existing_entry.consolidation.derived_memory_ids:
            prior_ids.extend(existing_entry.consolidation.derived_memory_ids)
        merged_ids = list(dict.fromkeys([*prior_ids, *derived_memory_ids]))

        resolved_note_count = note_count
        if resolved_note_count == 0 and session_notes is not None:
            resolved_note_count = sum(
                1 for n in session_notes.notes if not n.is_seed and n.content.strip() != 'Session started.'
            )

        consolidation_info = SessionConsolidationInfo(
            consolidated=True,
            consolidated_at=datetime.now(),
            derived_memory_ids=merged_ids,
            consolidation_model=model,
            note_count_at_consolidation=resolved_note_count,
        )

        if session_notes is not None:
            session_notes.consolidation = consolidation_info
            atomic_yaml_write(session_file, session_notes.model_dump(mode='json'))

        if existing_entry:
            existing_entry.consolidation = consolidation_info
            existing_entry.updated_at = datetime.now()
        else:
            index.sessions.append(
                SessionEntry(
                    id=session_id,
                    status='ended',
                    consolidation=consolidation_info,
                )
            )
        save_session_index(persona_dir, index, workspace_dir=workspace_dir)

    return consolidation_info


def load_system_state(workspace_dir: Path | None = None) -> SystemState:
    """Load SystemState from .tur/state.yaml or return a default empty SystemState."""
    from tur.migrations.base import ensure_storage_compatible

    ws = workspace_dir or resolve_workspace_dir()
    state_path = (ws / '.tur' / STATE_FILENAME) if ws is not None else Path(f'.tur/{STATE_FILENAME}')
    if state_path.parent.exists():
        ensure_storage_compatible(state_path.parent)
    if state_path.exists():
        with contextlib.suppress(Exception), open(state_path, encoding='utf-8') as f:
            data = yaml_safe_load(f)
            if data:
                return SystemState(**data)
    return SystemState()


def save_system_state(state: SystemState, workspace_dir: Path | None = None):
    """Save SystemState atomically to .tur/state.yaml."""
    ws = workspace_dir or resolve_workspace_dir()
    if ws is None:
        return
    state_path = ws / '.tur' / STATE_FILENAME
    atomic_yaml_write(state_path, state.model_dump(mode='json'))


def update_system_state(
    active_persona_id: UUID | str | None = None,
    active_session_id: str | None = None,
    reset_session: bool = False,
    workspace_dir: Path | None = None,
) -> SystemState:
    """Atomically update and save SystemState."""
    state = load_system_state(workspace_dir)
    if active_persona_id is not None:
        state.active_persona_id = UUID(str(active_persona_id))
    if reset_session:
        state.active_session_id = None
    elif active_session_id is not None:
        state.active_session_id = active_session_id
    save_system_state(state, workspace_dir)
    return state


def get_active_session_id(workspace_dir: Path | None = None) -> str | None:
    """
    Resolves the active session ID.
    - Checks env var `TUR_ACTIVE_SESSION_ID`.
    - Checks `active_session_id` in `.tur/state.yaml`.
    """
    env_id = os.environ.get('TUR_ACTIVE_SESSION_ID')
    if env_id:
        return env_id
    return load_system_state(workspace_dir).active_session_id


def compile_session_notes(persona_dir: Path, session_id: str | None) -> str:
    """
    Returns the content of the most recent note in the session's flat YAML file,
    or the default axiom if no notes are found.
    """
    if not session_id:
        return ALEPH_CONSERVED_MSG

    session_file = _resolve_session_notes_file(persona_dir, session_id)

    if session_file.exists():
        with contextlib.suppress(Exception), open(session_file, encoding='utf-8') as f:
            notes_data = yaml_safe_load(f)
            session_notes = SessionNotes(**notes_data)
            if session_notes.notes:
                sorted_notes = sorted(
                    session_notes.notes,
                    key=lambda x: _to_naive_timestamp(x.timestamp),
                    reverse=True,
                )
                return sorted_notes[0].content.strip()

    return ALEPH_CONSERVED_MSG


def hydrate_session_state(
    active_id: str,
    session_id: str | None = None,
    include_stale: bool = False,
) -> SessionState:
    """Hydrates the full SessionState (Persona, User, Memories, Epilogue) from the filesystem."""
    persona_dir = get_persona_path(active_id)
    persona = load_persona(persona_dir)
    user = get_user_profile()
    memory_manager = MemoryManager(base_dir=persona_dir)
    all_memories = memory_manager.load_all()
    cores = [m for m in all_memories if m.type == MemoryType.CORE and m.status == 'active']

    if include_stale:
        memories = [m for m in all_memories if m.type != MemoryType.CORE]
    else:
        from tur.memory import evaluate_staleness

        memories = []
        for m in all_memories:
            if m.type == MemoryType.CORE:
                continue
            st, _ = evaluate_staleness(m)
            if st != 'stale' and st != 'refuted':
                memories.append(m)

    resolved_session_id = session_id or get_active_session_id()

    if resolved_session_id:
        epilogue_content = compile_session_notes(persona_dir, resolved_session_id)
    else:
        # Fall back to resolving the most recently updated session
        index = load_session_index(persona_dir)
        if index.sessions:
            sorted_sessions = sorted(index.sessions, key=lambda s: s.updated_at, reverse=True)
            epilogue_content = compile_session_notes(persona_dir, sorted_sessions[0].id)
        else:
            epilogue_content = compile_session_notes(persona_dir, None)

    kg_path = persona_dir / 'knowledge_graph.yaml'
    kg_data = None
    if kg_path.exists():
        with contextlib.suppress(Exception), open(kg_path, encoding='utf-8') as f:
            kg_data = yaml_safe_load(f)

    task_data = None
    if resolved_session_id:
        with contextlib.suppress(Exception):
            from tur.task import get_task

            active_task = get_task(resolved_session_id)
            if active_task and active_task.status == 'in_progress':
                task_data = active_task.model_dump(by_alias=True)

    return SessionState(
        persona=persona,
        user=user,
        memories=memories,
        cores=cores,
        epilogue=epilogue_content,
        knowledge_graph=kg_data,
        task=task_data,
    )


F = TypeVar('F', bound=Callable[..., Any])


def db_retry(max_retries: int = 5, initial_delay: float = 0.05, backoff_factor: float = 2.0) -> Callable[[F], F]:
    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            delay = initial_delay
            last_err = None
            for _ in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except sqlite3.OperationalError as e:
                    if 'locked' in str(e).lower() or 'busy' in str(e).lower():
                        last_err = e
                        time.sleep(delay)
                        delay *= backoff_factor
                    else:
                        raise
            raise last_err or sqlite3.OperationalError('Database busy timeout exceeded.')

        return cast(F, wrapper)

    return decorator


def get_session_db_path(session_id: str) -> Path:
    """Resolves the SQLite session database path without creating directories."""
    validate_session_id(session_id)
    ws = resolve_workspace_dir() or Path.cwd()
    return ws / '.tur' / 'sessions' / session_id / 'session.db'


def session_db_exists(session_id: str) -> bool:
    """Returns True if the SQLite database for ``session_id`` already exists on disk."""
    return get_session_db_path(session_id).is_file()


def get_session_db(session_id: str) -> Path:
    """Resolves and returns the path to the SQLite session database, ensuring parent dirs exist."""
    db_path = get_session_db_path(session_id)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def get_db_connection(session_id: str) -> sqlite3.Connection:
    db_path = get_session_db(session_id)
    store_root = resolve_store_root(db_path)
    if store_root is not None:
        ensure_no_active_migration(store_root)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL;')
    conn.execute('PRAGMA foreign_keys=ON;')
    conn.execute('PRAGMA busy_timeout = 5000;')
    return conn


def init_db(conn: sqlite3.Connection):
    conn.execute("""
                 CREATE TABLE IF NOT EXISTS agents
                 (
                     id
                     TEXT
                     PRIMARY
                     KEY,
                     harness
                     TEXT
                     NOT
                     NULL,
                     substrate
                     TEXT
                     NOT
                     NULL,
                     status
                     TEXT
                     NOT
                     NULL
                     CHECK (
                     status
                     IN
                 (
                     'active',
                     'idle',
                     'sleeping',
                     'stale'
                 )),
                     last_heartbeat TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                     run_token TEXT NOT NULL,
                     joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                     vector_clock TEXT NOT NULL DEFAULT '{}'
                     );
                 """)
    conn.execute("""
                 CREATE TABLE IF NOT EXISTS signals
                 (
                     id
                     TEXT
                     NOT
                     NULL
                     UNIQUE,
                     sequence
                     INTEGER
                     PRIMARY
                     KEY
                     AUTOINCREMENT,
                     timestamp
                     TIMESTAMP
                     DEFAULT
                     CURRENT_TIMESTAMP,
                     sender
                     TEXT
                     NOT
                     NULL,
                     recipient
                     TEXT
                     NOT
                     NULL,
                     type
                     TEXT
                     NOT
                     NULL
                     CHECK (
                     type
                     IN
                 (
                     'inform',
                     'query',
                     'delegate',
                     'urgent',
                     'ack',
                     'warn',
                     'sleep_event',
                     'sleep_request'
                 )
                     ),
                     content TEXT NOT NULL,
                     vector_clock TEXT NOT NULL DEFAULT '{}'
                     );
                 """)

    # Schema migration checks
    with contextlib.suppress(Exception):
        cursor = conn.cursor()
        cursor.execute('PRAGMA table_info(agents);')
        agent_cols = [row[1] for row in cursor.fetchall()]
        if agent_cols and 'vector_clock' not in agent_cols:
            conn.execute("ALTER TABLE agents ADD COLUMN vector_clock TEXT NOT NULL DEFAULT '{}';")

        cursor.execute('PRAGMA table_info(signals);')
        signal_cols = [row[1] for row in cursor.fetchall()]
        if signal_cols and 'vector_clock' not in signal_cols:
            conn.execute("ALTER TABLE signals ADD COLUMN vector_clock TEXT NOT NULL DEFAULT '{}';")
    conn.execute("""
                 CREATE TABLE IF NOT EXISTS signal_reads
                 (
                     signal_id
                     TEXT
                     NOT
                     NULL,
                     agent_id
                     TEXT
                     NOT
                     NULL,
                     read_at
                     TIMESTAMP
                     DEFAULT
                     CURRENT_TIMESTAMP,
                     PRIMARY
                     KEY
                 (
                     signal_id,
                     agent_id
                 ),
                     FOREIGN KEY
                 (
                     signal_id
                 ) REFERENCES signals
                 (
                     id
                 ) ON DELETE CASCADE,
                     FOREIGN KEY
                 (
                     agent_id
                 ) REFERENCES agents
                 (
                     id
                 )
                   ON DELETE CASCADE
                     );
                 """)
    conn.execute("""
                 CREATE TABLE IF NOT EXISTS session_state
                 (
                     key
                     TEXT
                     PRIMARY
                     KEY,
                     value
                     TEXT
                     NOT
                     NULL,
                     updated_by
                     TEXT
                     NOT
                     NULL,
                     updated_at
                     TIMESTAMP
                     DEFAULT
                     CURRENT_TIMESTAMP
                 );
                 """)
    conn.execute("""
                 CREATE TABLE IF NOT EXISTS staged_memories
                 (
                     id
                     TEXT
                     PRIMARY
                     KEY,
                     agent_id
                     TEXT
                     NOT
                     NULL,
                     memory_data
                     TEXT
                     NOT
                     NULL,
                     created_at
                     TIMESTAMP
                     DEFAULT
                     CURRENT_TIMESTAMP
                 );
                 """)


@db_retry()
def update_heartbeat(session_id: str, agent_id: str):
    """Refreshes the last_heartbeat timestamp for the agent in the registry."""
    run_token = os.environ.get('TUR_RUN_TOKEN', 'ambient_cli')
    conn = get_db_connection(session_id)
    with conn:
        conn.execute(
            """
            UPDATE agents
            SET last_heartbeat = CURRENT_TIMESTAMP
            WHERE id = ?
              AND (run_token = ? OR status != 'active')
            """,
            (agent_id, run_token),
        )
    conn.close()


def get_agent_vector_clock(conn: sqlite3.Connection, agent_id: str) -> VectorClock:
    """Retrieves the Lamport Vector Clock for a specific agent."""
    cursor = conn.cursor()
    cursor.execute('SELECT vector_clock FROM agents WHERE id = ?', (agent_id,))
    row = cursor.fetchone()
    if row and row['vector_clock']:
        return VectorClock(row['vector_clock'])
    return VectorClock()


def update_agent_vector_clock(conn: sqlite3.Connection, agent_id: str, clock: dict[str, int]) -> None:
    """Updates the Lamport Vector Clock for an agent."""
    clock_json = json.dumps(clock)
    conn.execute(
        'UPDATE agents SET vector_clock = ? WHERE id = ?',
        (clock_json, agent_id),
    )


def start_session_logic(
    session_id: str,
    agent_id: str | None = None,
    harness_conversation_id: str | None = None,
    identifier: str | None = None,
    previous_session_id: str | None = None,
) -> str:
    """
    Creates the flat session YAML file and sets up/registers the manifestation
    in the session SQLite database.
    """
    validate_session_id(session_id)
    if previous_session_id:
        validate_session_id(previous_session_id)

    active_id = get_active_persona_id(identifier)
    persona_dir = get_persona_path(active_id)

    # Backwards compatibility flat file setup
    session_lock = ensure_local_persona_dir(persona_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
    with state_lock(session_lock, timeout=FAST_LOCK_TIMEOUT_SECONDS):
        sessions_dir = ensure_local_persona_dir(persona_dir) / 'sessions'
        sessions_dir.mkdir(parents=True, exist_ok=True)
        session_file = get_session_file(persona_dir, session_id)

        index = load_session_index(persona_dir)

        # Resolve parent session ID
        parent_id = previous_session_id
        if not parent_id and index.sessions:
            prior_sessions = [s for s in index.sessions if s.id != session_id]
            if prior_sessions:
                sorted_prior = sorted(
                    prior_sessions,
                    key=lambda s: (s.updated_at, s.created_at, s.id),
                    reverse=True,
                )
                parent_id = sorted_prior[0].id

        if not session_file.exists():
            seed_content = 'Session started.'
            if parent_id:
                # Continuity Staleness TTL: only auto-seed if parent was updated within 48h (or explicitly passed)
                parent_entry = next((s for s in index.sessions if s.id == parent_id), None)
                is_fresh = True
                if parent_entry and previous_session_id is None:
                    is_fresh = (
                        datetime.now() - _to_naive_timestamp(parent_entry.updated_at)
                    ).total_seconds() <= 48 * 3600

                if is_fresh:
                    prev_content = compile_session_notes(persona_dir, parent_id)
                    if prev_content and prev_content != ALEPH_CONSERVED_MSG:
                        # Clamp auto-seeded spark to 256 characters
                        seed_content = prev_content[:256].strip()

            session_notes = SessionNotes(
                session_id=session_id,
                parent_session_id=parent_id,
                notes=[Note(timestamp=datetime.now(), content=seed_content, is_seed=True)],
            )
            atomic_yaml_write(session_file, session_notes.model_dump(mode='json'))

        index.active_session_id = session_id

        existing_entry = next((s for s in index.sessions if s.id == session_id), None)
        if existing_entry:
            existing_entry.updated_at = datetime.now()
            existing_entry.status = 'active'
            if parent_id and not existing_entry.parent_session_id:
                existing_entry.parent_session_id = parent_id
        else:
            new_entry = SessionEntry(id=session_id, parent_session_id=parent_id, status='active')
            index.sessions.append(new_entry)

        save_session_index(persona_dir, index)

        update_system_state(active_persona_id=active_id, active_session_id=session_id)

    # SQLite Database Multi-manifestation initialization
    model_slug = os.environ.get('TUR_MODEL_SLUG', 'agent')
    resolved_harness_conv_id = harness_conversation_id or os.environ.get('TUR_HARNESS_CONVERSATION_ID')
    if not resolved_harness_conv_id:
        resolved_harness_conv_id = str(uuid.uuid4())

    if not agent_id:
        conv_hash = hashlib.sha256(resolved_harness_conv_id.encode()).hexdigest()[:8]
        random_hex = uuid.uuid4().hex[:4]
        agent_id = f'{model_slug}_{conv_hash}_{random_hex}'

    # Sanitization validation
    if not is_safe_identifier(agent_id):
        raise ValueError(f"Invalid agent_id format: '{agent_id}'. Must match ^[a-zA-Z0-9_.-]+$")

    run_token = os.environ.get('TUR_RUN_TOKEN') or str(uuid.uuid4())
    os.environ['TUR_AGENT_ID'] = agent_id
    os.environ['TUR_RUN_TOKEN'] = run_token

    harness_name = os.environ.get('TUR_HARNESS', 'terminal')
    substrate_name = os.environ.get('TUR_SUBSTRATE', 'local')

    conn = get_db_connection(session_id)
    init_db(conn)

    with conn:
        cursor = conn.cursor()
        cursor.execute('SELECT status, last_heartbeat, run_token FROM agents WHERE id = ?', (agent_id,))
        row = cursor.fetchone()
        if row:
            status, _last_heartbeat, stored_token = row['status'], row['last_heartbeat'], row['run_token']
            if status == 'active':
                if stored_token == run_token:
                    cursor.execute(
                        """
                        UPDATE agents
                        SET last_heartbeat = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (agent_id,),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT (strftime('%s', 'now') - strftime('%s', last_heartbeat)) as diff
                        FROM agents
                        WHERE id = ?
                        """,
                        (agent_id,),
                    )
                    diff_row = cursor.fetchone()
                    diff = diff_row['diff'] if diff_row else 9999

                    if diff > 15:
                        cursor.execute(
                            """
                            UPDATE agents
                            SET status         = 'active',
                                last_heartbeat = CURRENT_TIMESTAMP,
                                run_token      = ?
                            WHERE id = ?
                            """,
                            (run_token, agent_id),
                        )
                    else:
                        raise ValueError(f"ConflictError: Agent '{agent_id}' is already active in this session.")
            else:
                cursor.execute(
                    """
                    UPDATE agents
                    SET status         = 'active',
                        last_heartbeat = CURRENT_TIMESTAMP,
                        run_token      = ?
                    WHERE id = ?
                    """,
                    (run_token, agent_id),
                )
        else:
            cursor.execute(
                """
                INSERT INTO agents (id, harness, substrate, status, run_token, vector_clock)
                VALUES (?, ?, ?, 'active', ?, '{}')
                """,
                (agent_id, harness_name, substrate_name, run_token),
            )

    conn.close()
    return f"Session '{session_id}' started successfully for agent '{agent_id}'."


def end_session_logic(session_id: str, identifier: str | None = None) -> str:
    """
    Marks the session as ended and updates index and state.yaml.
    """
    active_id = get_active_persona_id(identifier)
    persona_dir = get_persona_path(active_id)

    session_file = _resolve_session_notes_file(persona_dir, session_id)

    if not session_file.exists():
        raise FileNotFoundError(f"Session '{session_id}' not found.")

    is_archived = session_file.parent.name == 'archive'

    session_lock = ensure_local_persona_dir(persona_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
    with state_lock(session_lock, timeout=FAST_LOCK_TIMEOUT_SECONDS):
        index = load_session_index(persona_dir)
        if index.active_session_id == session_id:
            index.active_session_id = None

        existing_entry = next((s for s in index.sessions if s.id == session_id), None)
        if existing_entry:
            if existing_entry.status != 'archived' and not is_archived:
                existing_entry.status = 'ended'
            elif is_archived:
                existing_entry.status = 'archived'
            existing_entry.updated_at = datetime.now()

        save_session_index(persona_dir, index)

        ws = resolve_workspace_dir() or Path.cwd()
        state_path = ws / '.tur' / 'state.yaml'
        if state_path.exists():
            with contextlib.suppress(Exception):
                with open(state_path, encoding='utf-8') as f:
                    state_obj = SystemState(**yaml_safe_load(f))
                if state_obj.active_session_id == session_id:
                    state_obj.active_session_id = None
                    atomic_yaml_write(state_path, state_obj.model_dump(mode='json'))

    return f"Session '{session_id}' ended successfully."


@db_retry()
def message_logic(
    session_id: str,
    sender: str,
    recipient: str,
    content: str,
    type_: str = 'inform',
    vector_clock: dict[str, int] | None = None,
) -> str:
    """Sends an inter-agent message transactionally with Lamport Vector Clock ticking."""
    if not is_safe_identifier(sender):
        raise ValueError(f"Invalid sender ID: '{sender}'")
    if recipient != '*' and not is_safe_identifier(recipient):
        raise ValueError(f"Invalid recipient ID: '{recipient}'")

    conn = get_db_connection(session_id)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT COUNT(*) as count
        FROM signals
        WHERE sender = ? AND timestamp > datetime('now', '-60 seconds')
        """,
        (sender,),
    )
    count_row = cursor.fetchone()
    if count_row and count_row['count'] >= 10:
        conn.close()
        raise ValueError(f"RateLimitError: Agent '{sender}' exceeded rate limit of 10 messages per minute.")

    payload = f'{sender}|{recipient}|{type_}|{content}'
    timestamp_str = datetime.now(UTC).isoformat()
    signal_id = hashlib.sha256(f'{payload}|{timestamp_str}|{uuid.uuid4().hex}'.encode()).hexdigest()

    # Vector Clock local emission ticking (Rule 1)
    sender_clock = get_agent_vector_clock(conn, sender)
    if vector_clock:
        sender_clock = sender_clock | VectorClock(vector_clock)
    sender_clock = sender_clock.tick(sender)
    clock_json = json.dumps(sender_clock)

    with conn:
        conn.execute(
            """
            INSERT INTO signals (id, sender, recipient, type, content, vector_clock)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (signal_id, sender, recipient, type_, content, clock_json),
        )
        conn.execute(
            """
            UPDATE agents
            SET last_heartbeat = CURRENT_TIMESTAMP, vector_clock = ?
            WHERE id = ?
            """,
            (clock_json, sender),
        )

    conn.close()
    return signal_id


signal_logic = message_logic


def sort_messages_causally(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sorts incoming message dictionaries in causal delivery order using VectorClock."""
    return VectorClock.sort(messages, key=lambda s: s.get('vector_clock', {}))


sort_signals_causally = sort_messages_causally


@db_retry()
def read_messages_logic(
    session_id: str,
    agent_id: str,
    unread_only: bool = True,
    causal_delivery: bool = True,
) -> list[dict]:
    """Peeks incoming messages matching caller handle or dot subagent namespaces with causal ordering."""
    conn = get_db_connection(session_id)
    cursor = conn.cursor()

    query = """
            SELECT s.id, s.sequence, s.timestamp, s.sender, s.recipient, s.type, s.content, s.vector_clock
            FROM signals s
            WHERE (s.recipient = :agent_id OR s.recipient = '*' OR s.recipient LIKE :sub_pattern) \
            """

    if unread_only:
        query += """
            AND NOT EXISTS (
                SELECT 1 FROM signal_reads r
                WHERE r.signal_id = s.id AND r.agent_id = :agent_id
            )
        """

    query += ' ORDER BY s.sequence ASC'

    cursor.execute(query, {'agent_id': agent_id, 'sub_pattern': f'{agent_id}.%'})

    rows = cursor.fetchall()
    results = []
    for row in rows:
        d = dict(row)
        d['vector_clock'] = VectorClock(d.get('vector_clock'))
        results.append(d)

    if causal_delivery and results:
        results = sort_messages_causally(results)

    with conn:
        conn.execute(
            """
            UPDATE agents
            SET last_heartbeat = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (agent_id,),
        )

    conn.close()
    return results


read_signals_logic = read_messages_logic


@db_retry()
def get_signals_since(
    session_id: str,
    agent_id: str,
    since_sequence: int = 0,
    unread_only: bool = True,
    limit: int = 50,
) -> list[SignalRecord]:
    """
    Returns signals with sequence strictly greater than ``since_sequence`` for the given session.

    Signals are scoped to the calling agent: a signal matches if its recipient is the agent,
    the wildcard broadcast '*' , or a dotted sub-agent namespace of the agent (e.g. 'agent.B').
    When ``unread_only`` is True, signals already acknowledged by the agent (present in
    ``signal_reads``) are excluded. Results are ordered by sequence ascending and capped at
    ``limit``. Intended for reactive watchers that need to poll for newly arrived signals.
    """
    if not is_safe_identifier(agent_id):
        raise ValueError(f"Invalid agent ID: '{agent_id}'")

    if since_sequence < 0:
        raise ValueError(f'since_sequence must be non-negative, got {since_sequence}')
    if limit < 1 or limit > 500:
        raise ValueError(f'limit must be between 1 and 500, got {limit}')

    if not session_db_exists(session_id):
        return []

    conn = get_db_connection(session_id)
    try:
        cursor = conn.cursor()

        query = """
            SELECT s.id, s.sequence, s.timestamp, s.sender, s.recipient, s.type, s.content, s.vector_clock
            FROM signals s
            WHERE s.sequence > :since_sequence
              AND (s.recipient = :agent_id OR s.recipient = '*' OR s.recipient LIKE :sub_pattern)
        """
        params: dict[str, Any] = {
            'since_sequence': since_sequence,
            'agent_id': agent_id,
            'sub_pattern': f'{agent_id}.%',
        }

        if unread_only:
            query += """
                AND NOT EXISTS (
                    SELECT 1 FROM signal_reads r
                    WHERE r.signal_id = s.id AND r.agent_id = :agent_id
                )
            """

        query += ' ORDER BY s.sequence ASC LIMIT :limit'
        params['limit'] = limit

        cursor.execute(query, params)
        rows = cursor.fetchall()
        return cast(list[SignalRecord], [dict(row) for row in rows])
    finally:
        conn.close()


@db_retry()
def ack_messages_logic(
    session_id: str,
    agent_id: str,
    message_ids: list[str] | None = None,
    signal_ids: list[str] | None = None,
) -> str:
    """
    Acknowledges messages by registering read entries in the signal_reads table
    and merging vector clocks.
    """
    target_ids = message_ids if message_ids is not None else (signal_ids or [])
    conn = get_db_connection(session_id)
    agent_clock = get_agent_vector_clock(conn, agent_id)
    merged = False

    with conn:
        for sig_id in target_ids:
            conn.execute(
                """
                INSERT OR IGNORE INTO signal_reads (signal_id, agent_id)
                VALUES (?, ?)
                """,
                (sig_id, agent_id),
            )
            cursor = conn.cursor()
            cursor.execute('SELECT vector_clock FROM signals WHERE id = ?', (sig_id,))
            sig_row = cursor.fetchone()
            if sig_row and sig_row['vector_clock']:
                sig_clock = VectorClock(sig_row['vector_clock'])
                agent_clock = agent_clock | sig_clock
                merged = True

        if merged:
            # Rule 2: Agent increments own local logical counter on receive & merge
            agent_clock = agent_clock.tick(agent_id)

        conn.execute(
            """
            UPDATE agents
            SET last_heartbeat = CURRENT_TIMESTAMP, vector_clock = ?
            WHERE id = ?
            """,
            (json.dumps(agent_clock), agent_id),
        )
    conn.close()
    return f'Acknowledged {len(target_ids)} messages.'


ack_signals_logic = ack_messages_logic


@db_retry()
def write_board_logic(
    session_id: str,
    key: str,
    value: str,
    updated_by: str,
) -> str:
    """Writes key-value state parameters to the shared session board."""
    conn = get_db_connection(session_id)
    with conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO session_state (key, value, updated_by, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        """,
            (key, value, updated_by),
        )
        conn.execute(
            """
            UPDATE agents
            SET last_heartbeat = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (updated_by,),
        )
    conn.close()
    return f"Board coordinate '{key}' updated."


write_whiteboard_logic = write_board_logic


@db_retry()
def read_board_logic(
    session_id: str,
    key: str,
) -> str | None:
    """Reads state parameters from the shared session board."""
    conn = get_db_connection(session_id)
    cursor = conn.cursor()
    cursor.execute('SELECT value FROM session_state WHERE key = ?', (key,))
    row = cursor.fetchone()
    conn.close()
    return row['value'] if row else None


read_whiteboard_logic = read_board_logic


@db_retry()
def list_board_logic(session_id: str) -> list[dict[str, Any]]:
    """Lists all state parameters stored on the shared session board."""
    conn = get_db_connection(session_id)
    cursor = conn.cursor()
    cursor.execute('SELECT key, value, updated_by, updated_at FROM session_state ORDER BY key ASC')
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


list_whiteboard_logic = list_board_logic


@db_retry()
def clear_board_logic(session_id: str, key: str | None = None, clear_all: bool = False) -> str:
    """Removes a coordinate key or clears all keys from the session board."""
    conn = get_db_connection(session_id)
    with conn:
        if clear_all or (key is None):
            conn.execute('DELETE FROM session_state')
            msg = 'Session board cleared.'
        else:
            conn.execute('DELETE FROM session_state WHERE key = ?', (key,))
            msg = f"Board coordinate '{key}' cleared."
    conn.close()
    return msg


clear_whiteboard_logic = clear_board_logic


@db_retry()
def register_agent_logic(
    session_id: str,
    harness: str = 'terminal',
    agent_id: str | None = None,
    substrate: str = 'local',
) -> dict[str, Any]:
    """Registers or updates a manifestation in the session SQLite database."""
    model_slug = os.environ.get('TUR_MODEL_SLUG', 'agent')
    if not agent_id:
        random_hex = uuid.uuid4().hex[:8]
        agent_id = f'{model_slug}_cli_{random_hex}'

    if not is_safe_identifier(agent_id):
        raise ValueError(f"Invalid agent_id format: '{agent_id}'. Must match ^[a-zA-Z0-9_.-]+$")

    run_token = os.environ.get('TUR_RUN_TOKEN') or str(uuid.uuid4())
    conn = get_db_connection(session_id)
    init_db(conn)
    with conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id, status FROM agents WHERE id = ?', (agent_id,))
        row = cursor.fetchone()
        if row:
            cursor.execute(
                """
                UPDATE agents
                SET harness = ?, substrate = ?, status = 'active', run_token = ?, last_heartbeat = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (harness, substrate, run_token, agent_id),
            )
        else:
            cursor.execute(
                """
                INSERT INTO agents (id, harness, substrate, status, run_token, last_heartbeat)
                VALUES (?, ?, ?, 'active', ?, CURRENT_TIMESTAMP)
                """,
                (agent_id, harness, substrate, run_token),
            )
    conn.close()
    return {
        'id': agent_id,
        'harness': harness,
        'substrate': substrate,
        'status': 'active',
        'run_token': run_token,
    }


@db_retry()
def list_agents_logic(session_id: str) -> list[dict]:
    """Lists all registered manifestations from the SQLite session database."""
    conn = get_db_connection(session_id)
    cursor = conn.cursor()
    cursor.execute('SELECT id, harness, substrate, status, last_heartbeat, run_token, joined_at FROM agents')
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def _fetch_single_session_notes(sess_id: str, fetch_limit: int, p_dir: Path) -> list[dict]:
    validate_session_id(sess_id)
    if fetch_limit <= 0:
        return []

    # 1. Read SQLite 'inform' broadcasts if database already exists (never create empty DBs on read)
    sqlite_results: list[dict] = []
    ws = resolve_workspace_dir() or Path.cwd()
    db_path = ws / '.tur' / 'sessions' / sess_id / 'session.db'
    if db_path.exists():
        with contextlib.suppress(Exception):
            conn = get_db_connection(sess_id)
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT id, sender, recipient, type, content, timestamp, sequence, vector_clock
                    FROM signals
                    WHERE recipient = '*' AND type = 'inform'
                    ORDER BY sequence ASC
                    """
                )
                rows = cursor.fetchall()
            finally:
                conn.close()
            for row in rows:
                d = dict(row)
                d['vector_clock'] = VectorClock(d.get('vector_clock'))
                d['is_seed'] = False
                sqlite_results.append(d)

    # 2. Read flat YAML sessions/<session_id>.yaml (or sessions/archive/<session_id>.yaml)
    yaml_results: list[dict] = []
    session_file = _resolve_session_notes_file(p_dir, sess_id)
    if session_file.exists():
        with contextlib.suppress(Exception):
            with open(session_file, encoding='utf-8') as f:
                data: dict[str, Any] = yaml_safe_load(f) or {}
            s_notes = SessionNotes(**data)
            for idx, n in enumerate(s_notes.notes):
                ts_str = n.timestamp.isoformat() if hasattr(n.timestamp, 'isoformat') else str(n.timestamp)
                sig_id = hashlib.sha256(f'{ts_str}|{n.content}'.encode()).hexdigest()
                yaml_results.append(
                    {
                        'id': sig_id,
                        'sender': 'system',
                        'recipient': '*',
                        'type': 'inform',
                        'content': n.content,
                        'timestamp': ts_str,
                        'sequence': idx + 1,
                        'is_seed': n.is_seed,
                    }
                )

    if not yaml_results:
        return sqlite_results[-fetch_limit:]
    if not sqlite_results:
        return yaml_results[-fetch_limit:]

    # 3. Merge YAML and SQLite: preserve every YAML note (including pre-SQLite or rate-limited notes),
    # enrich matching non-seed entries with SQLite sender/vector_clock, and append SQLite-only broadcasts.
    consumed_sqlite: set[int] = set()
    merged: list[dict] = []
    for y_note in yaml_results:
        entry = dict(y_note)
        if not entry.get('is_seed', False):
            y_content = str(entry.get('content', '')).strip()
            for s_idx, s_note in enumerate(sqlite_results):
                if s_idx in consumed_sqlite:
                    continue
                if str(s_note.get('content', '')).strip() == y_content:
                    entry['id'] = s_note['id']
                    entry['sender'] = s_note['sender']
                    entry['vector_clock'] = s_note['vector_clock']
                    consumed_sqlite.add(s_idx)
                    break
        merged.append(entry)

    for s_idx, s_note in enumerate(sqlite_results):
        if s_idx not in consumed_sqlite:
            merged.append(s_note)

    for seq_idx, item in enumerate(merged, start=1):
        item['sequence'] = seq_idx

    return merged[-fetch_limit:]


def read_notes_logic(
    session_id: str,
    limit: int = 50,
    include_previous: bool = False,
    identifier: str | None = None,
    persona_dir: Path | None = None,
) -> list[dict]:
    """
    Returns broadcast notes in ascending sequence order with dual-backend fallback (SQLite + YAML)
    and cross-session lineage support.
    """
    if persona_dir is None:
        active_id = get_active_persona_id(identifier)
        persona_dir = get_persona_path(active_id)

    target_session_id = session_id

    if target_session_id == 'previous':
        active_sess = get_active_session_id()
        parent_id = get_parent_session_id(active_sess, persona_dir) if active_sess else None
        if not parent_id:
            index = load_session_index(persona_dir)
            priors = [s for s in index.sessions if s.id != active_sess]
            if priors:
                sorted_priors = sorted(priors, key=lambda s: (s.updated_at, s.created_at, s.id), reverse=True)
                parent_id = sorted_priors[0].id
        if not parent_id:
            return []
        target_session_id = parent_id

    validate_session_id(target_session_id)

    if include_previous:
        parent_id = get_parent_session_id(target_session_id, persona_dir)
        parent_notes = _fetch_single_session_notes(parent_id, limit, persona_dir) if parent_id else []
        curr_notes = _fetch_single_session_notes(target_session_id, limit, persona_dir)
        combined = parent_notes + curr_notes
        if len(combined) > limit:
            combined = combined[-limit:]
        return combined

    return _fetch_single_session_notes(target_session_id, limit, persona_dir)


@db_retry()
def stage_memories_logic(session_id: str, agent_id: str, memories_json: str):
    """Stages extracted memories to the staged_memories table."""
    conn = get_db_connection(session_id)
    with conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO staged_memories (id, agent_id, memory_data)
            VALUES (?, ?, ?)
        """,
            (str(uuid.uuid4()), agent_id, memories_json),
        )
    conn.close()


@db_retry()
def _claim_consensus_sleep(
    session_id: str,
    agent_id: str,
    staged_memories_json: str | None,
) -> tuple[str, str | None, list[tuple[str, str, str]]]:
    """Atomically marks agent idle, stages memories, and claims consensus sleep if all agents are idle.

    Uses ``BEGIN IMMEDIATE`` so concurrent manifestations cannot both observe zero active
    siblings and race into duplicate consolidation. Releases the SQLite write lock before
    any file locking or disk I/O takes place.
    """
    conn = get_db_connection(session_id)
    conn.isolation_level = None
    try:
        conn.execute('BEGIN IMMEDIATE')
        try:
            conn.execute(
                "UPDATE agents SET status = 'idle', last_heartbeat = CURRENT_TIMESTAMP WHERE id = ?",
                (agent_id,),
            )
            if staged_memories_json:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO staged_memories (id, agent_id, memory_data)
                    VALUES (?, ?, ?)
                    """,
                    (str(uuid.uuid4()), agent_id, staged_memories_json),
                )

            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) AS count FROM signals WHERE type = 'sleep_event'")
            sleep_row = cursor.fetchone()
            if sleep_row and sleep_row['count'] > 0:
                conn.execute('COMMIT')
                return 'already_claimed', None, []

            cursor.execute(
                """
                SELECT COUNT(*) as count
                FROM agents
                WHERE id != ? AND status = 'active' AND last_heartbeat > datetime('now', '-300 seconds')
                """,
                (agent_id,),
            )
            count_row = cursor.fetchone()
            other_active_count = count_row['count'] if count_row else 0
            if other_active_count > 0:
                conn.execute('COMMIT')
                return 'standby', None, []

            payload = f'{agent_id}|*|sleep_event|Consensus reached. Manifestations entering standby.'
            sig_id = hashlib.sha256(
                f'{payload}|{datetime.now(UTC).isoformat()}|{uuid.uuid4().hex}'.encode()
            ).hexdigest()

            agent_clock = get_agent_vector_clock(conn, agent_id).tick(agent_id)
            clock_json = json.dumps(agent_clock)

            conn.execute(
                """
                INSERT INTO signals (id, sender, recipient, type, content, vector_clock)
                VALUES (?, ?, '*', 'sleep_event', 'Consensus reached. Manifestations entering standby.', ?)
                """,
                (sig_id, agent_id, clock_json),
            )
            # Update only the coordinating agent's vector clock; preserve siblings' clocks.
            conn.execute(
                "UPDATE agents SET status = 'sleeping', vector_clock = ? WHERE id = ?",
                (clock_json, agent_id),
            )
            conn.execute("UPDATE agents SET status = 'sleeping' WHERE id != ?", (agent_id,))

            cursor.execute('SELECT id, agent_id, memory_data FROM staged_memories ORDER BY agent_id, created_at, id')
            staged_rows = [(str(r['id']), str(r['agent_id']), str(r['memory_data'])) for r in cursor.fetchall()]
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        else:
            return 'claimed', sig_id, staged_rows
    finally:
        conn.close()


@db_retry()
def _rollback_consensus_claim(session_id: str, agent_id: str, sig_id: str | None) -> None:
    """Reverts a claimed consensus sleep signal if disk consolidation fails."""
    conn = get_db_connection(session_id)
    try:
        with conn:
            if sig_id:
                conn.execute('DELETE FROM signals WHERE id = ?', (sig_id,))
            conn.execute("UPDATE agents SET status = 'idle' WHERE id = ?", (agent_id,))
    finally:
        conn.close()


@db_retry()
def _clear_processed_staged_memories(session_id: str, row_ids: list[str]) -> None:
    """Deletes only the specific staged_memories rows that were successfully consolidated."""
    if not row_ids:
        return
    conn = get_db_connection(session_id)
    try:
        with conn:
            conn.executemany('DELETE FROM staged_memories WHERE id = ?', [(rid,) for rid in row_ids])
    finally:
        conn.close()


def _parse_staged_rows(
    staged_rows: list[tuple[str, str, str]],
) -> tuple[list[tuple[str, Any]], list[tuple[str, dict[str, Any]]]]:
    """Parses JSON staged payloads into raw graph entries and L1 memory candidates."""
    staged_entries: list[tuple[str, Any]] = []
    l1_candidates: list[tuple[str, dict[str, Any]]] = []
    for row_id, row_agent, raw_json in staged_rows:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as e:
            logger.warning('Skipping malformed staged memory row %s from %s: %s', row_id, row_agent, e)
            continue
        staged_entries.append((row_agent, data))
        if isinstance(data, dict) and 'nodes' in data and 'memories' not in data:
            continue
        mems = data.get('memories', data.get('added_memories', [])) if isinstance(data, dict) else data
        if isinstance(mems, list):
            for item in mems:
                if isinstance(item, dict):
                    l1_candidates.append((row_agent, item))
    return staged_entries, l1_candidates


def _consolidate_staged_memories(
    persona_dir: Path,
    session_id: str,
    staged_rows: list[tuple[str, str, str]],
) -> tuple[list[str], int]:
    """Saves consolidated L1 memories and runs Algebraic Meditation Sync under session.lock."""
    from tur.memory import MemoryManager, create_provenance_and_decay, run_meditation_sync
    from tur.models import Memory

    session_lock = ensure_local_persona_dir(persona_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
    staged_entries, l1_candidates = _parse_staged_rows(staged_rows)

    unique_contents: set[str] = set()
    content_to_mem_id: dict[str, str] = {}
    derived_ids: list[str] = []
    dilemma_count = 0
    session_links = [MemoryLink(uri=f'tur://session/{session_id}', relation='consolidated_from')]

    with state_lock(session_lock, timeout=FAST_LOCK_TIMEOUT_SECONDS):
        memory_manager = MemoryManager(base_dir=persona_dir)
        for row_agent, mem_data in l1_candidates:
            content = str(mem_data.get('content', '')).strip()
            if not content or content in unique_contents:
                continue
            unique_contents.add(content)
            raw_tags = mem_data.get('tags', [])
            m_type = MemoryType(mem_data.get('type', 'fact'))
            m_scope = MemoryScope(mem_data.get('scope', MemoryScope.INCARNATION))
            m_conf = float(mem_data.get('confidence', 1.0))
            prov, dec = create_provenance_and_decay(
                memory_type=m_type,
                source_agent=row_agent,
            )
            memory = Memory(
                type=m_type,
                scope=m_scope,
                tags=list(dict.fromkeys([*raw_tags, 'dreaming', 'consolidated'])),
                content=content,
                links=list(session_links),
                source_session=session_id,
                confidence=m_conf,
                provenance=prov,
                decay=dec,
            )
            memory_manager.save(memory)
            derived_ids.append(memory.id)
            content_to_mem_id[content] = memory.id

        has_staged_graph_work = any(
            (isinstance(d, dict) and (d.get('nodes') or d.get('memories') or d.get('added_memories')))
            or (isinstance(d, list) and len(d) > 0)
            for _, d in staged_entries
        )
        if has_staged_graph_work:
            _, consensus_report = run_meditation_sync(
                persona_dir=persona_dir,
                staged_entries=staged_entries,
                memory_id_map=content_to_mem_id,
                verify_integrity=True,
                persist=True,
            )
            dilemma_count = len(consensus_report.dilemmas_created)

    return derived_ids, dilemma_count


def tired_logic(
    session_id: str,
    agent_id: str,
    transcript: str | None = None,
    staged_payload: str | None = None,
) -> str:
    """Marks agent as idle, runs staged dreaming, and executes Meditation Sync when all agents are idle."""
    active_id = get_active_persona_id()

    staged_memories_json: str | None = None
    if staged_payload:
        staged_memories_json = staged_payload
    elif transcript:
        try:
            from tur.memory.dreaming import stage_sleep_dreaming

            staged_memories_json = stage_sleep_dreaming(transcript)
        except Exception as e:
            logger.warning('Error during stage dreaming for agent %s: %s', agent_id, e)

    outcome, sig_id, staged_rows = _claim_consensus_sleep(session_id, agent_id, staged_memories_json)
    if outcome == 'standby':
        return f"Agent '{agent_id}' is ready to sleep. Standby mode active (postponed until other processes idle)."
    if outcome == 'already_claimed':
        return f"Consensus sleep already initiated by another manifestation; agent '{agent_id}' entering standby."

    persona_dir = get_persona_path(active_id)
    try:
        derived_ids, dilemma_count = _consolidate_staged_memories(persona_dir, session_id, staged_rows)
    except Exception:
        with contextlib.suppress(Exception):
            _rollback_consensus_claim(session_id, agent_id, sig_id)
        raise

    _clear_processed_staged_memories(session_id, [row_id for row_id, _, _ in staged_rows])

    mark_session_consolidated(
        persona_dir,
        session_id,
        derived_memory_ids=derived_ids,
        model='algebraic-meditation-consensus',
    )
    end_session_logic(session_id, identifier=active_id)
    rotate_session_archive(persona_dir)
    dilemma_suffix = f' ({dilemma_count} JTMS dilemma(s) flagged for empirical resolution.)' if dilemma_count else ''
    return (
        f'Consensus sleep reached. Consolidated {len(derived_ids)} memories across manifestations.'
        f'{dilemma_suffix} Session ended.'
    )


def note_logic(content: str, session_id: str | None = None, identifier: str | None = None) -> str:
    """
    Common business logic for appending a note to a session's YAML file and the SQLite db.
    """
    active_id = get_active_persona_id(identifier)
    persona_dir = get_persona_path(active_id)

    resolved_session_id = session_id or get_active_session_id()

    if resolved_session_id:
        is_archived = False
        session_lock = ensure_local_persona_dir(persona_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
        with state_lock(session_lock, timeout=FAST_LOCK_TIMEOUT_SECONDS):
            session_file = _resolve_session_notes_file(persona_dir, resolved_session_id)
            is_archived = session_file.parent.name == 'archive'
            session_file.parent.mkdir(parents=True, exist_ok=True)

            notes_list = []
            parent_id = None
            consolidation_info = SessionConsolidationInfo()
            if session_file.exists():
                with contextlib.suppress(Exception), open(session_file, encoding='utf-8') as f:
                    notes_data = yaml_safe_load(f)
                    session_notes = SessionNotes(**notes_data)
                    notes_list = session_notes.notes
                    parent_id = session_notes.parent_session_id
                    consolidation_info = session_notes.consolidation

            note_item = Note(timestamp=datetime.now(), content=content.strip())
            notes_list.append(note_item)
            session_notes = SessionNotes(
                session_id=resolved_session_id,
                parent_session_id=parent_id,
                consolidation=consolidation_info,
                notes=notes_list,
            )
            atomic_yaml_write(session_file, session_notes.model_dump(mode='json'))

            index = load_session_index(persona_dir)
            existing_entry = next((s for s in index.sessions if s.id == resolved_session_id), None)
            if existing_entry:
                existing_entry.updated_at = datetime.now()
                if parent_id and not existing_entry.parent_session_id:
                    existing_entry.parent_session_id = parent_id
            else:
                new_entry = SessionEntry(
                    id=resolved_session_id,
                    parent_session_id=parent_id,
                    status='archived' if is_archived else 'active',
                )
                index.sessions.append(new_entry)
            save_session_index(persona_dir, index)

        # Mirror note to SQLite database only for non-archived sessions (avoid resurrecting pruned DBs)
        if not is_archived:
            with contextlib.suppress(Exception):
                message_logic(
                    session_id=resolved_session_id,
                    sender=os.environ.get('TUR_AGENT_ID') or 'legacy_agent',
                    recipient='*',
                    content=note_item.content,
                    type_='inform',
                )

        return f"Note successfully saved for '{active_id}' in session '{resolved_session_id}'"

    else:
        index = load_session_index(persona_dir)
        if index.sessions:
            sorted_sessions = sorted(index.sessions, key=lambda s: _to_naive_timestamp(s.updated_at), reverse=True)
            return note_logic(content, session_id=sorted_sessions[0].id, identifier=identifier)
        else:
            raise ValueError(f"No active session found for persona '{active_id}'. Run 'wake' first.")


def _unlink_session_db(session_id: str, workspace_dir: Path | None = None) -> bool:
    """Removes the SQLite database (and WAL/SHM sidecars only after main DB removal) if present."""
    validate_session_id(session_id)
    ws = workspace_dir or resolve_workspace_dir() or Path.cwd()
    sess_dir = ws / '.tur' / 'sessions' / session_id
    db_path = sess_dir / 'session.db'
    removed = False
    if db_path.exists():
        with contextlib.suppress(OSError):
            db_path.unlink()
            removed = True
    # Only remove WAL/SHM sidecars if the main DB file is gone (prevents WAL corruption when DB is open)
    if not db_path.exists():
        for suffix in ('-wal', '-shm'):
            sidecar = Path(f'{db_path}{suffix}')
            if sidecar.exists():
                with contextlib.suppress(OSError):
                    sidecar.unlink()
    if sess_dir.exists() and sess_dir.is_dir():
        with contextlib.suppress(OSError):
            if not any(sess_dir.iterdir()):
                sess_dir.rmdir()
    return removed


def rotate_session_archive(
    persona_dir: Path,
    retention_horizon: int = DEFAULT_SESSION_RETENTION_HORIZON,
    workspace_dir: Path | None = None,
) -> list[str]:
    """
    Enforces a bounded horizon of consolidated sessions in the primary sessions directory.
    Older consolidated YAML manifests are moved to sessions/archive/ and their SQLite DBs unlinked.
    Returns the list of rotated session IDs.
    """
    if retention_horizon < 0:
        raise ValueError(f'retention_horizon must be >= 0, got {retention_horizon}')

    sessions_dir = get_local_persona_dir(persona_dir, workspace_dir) / 'sessions'
    if not sessions_dir.exists():
        return []

    archive_dir = get_session_archive_dir(persona_dir, workspace_dir)
    session_lock = ensure_local_persona_dir(persona_dir, workspace_dir) / LOCKS_DIRNAME / SESSION_LOCK_FILENAME
    with state_lock(session_lock, timeout=HEAVY_LOCK_TIMEOUT_SECONDS):
        index = load_session_index(persona_dir, workspace_dir=workspace_dir)
        entry_map = {s.id: s for s in index.sessions}
        active_ids = {x for x in (index.active_session_id, get_active_session_id(workspace_dir)) if x}
        candidates: list[tuple[datetime, str, Path]] = []

        for yaml_path in sessions_dir.glob('*.yaml'):
            sess_id = yaml_path.stem
            if not is_session_identifier(sess_id):
                continue
            entry = entry_map.get(sess_id)
            if sess_id in active_ids or (entry and entry.status == 'active'):
                continue

            notes_obj: SessionNotes | None = None
            with contextlib.suppress(Exception), open(yaml_path, encoding='utf-8') as f:
                data = yaml_safe_load(f) or {}
                notes_obj = SessionNotes(**data)

            is_cons = bool(
                (notes_obj and notes_obj.consolidation.consolidated) or (entry and entry.consolidation.consolidated)
            )
            if not is_cons:
                continue

            sort_ts = _to_naive_timestamp(
                (notes_obj.consolidation.consolidated_at if notes_obj else None)
                or (entry.consolidation.consolidated_at if entry else None)
                or (entry.updated_at if entry else datetime.fromtimestamp(yaml_path.stat().st_mtime))
            )
            candidates.append((sort_ts, sess_id, yaml_path))

        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        overflow = candidates[retention_horizon:]
        if not overflow:
            return []

        archive_dir.mkdir(parents=True, exist_ok=True)
        rotated: list[str] = []
        try:
            for _ts, sess_id, yaml_path in overflow:
                dest_path = archive_dir / yaml_path.name
                os.replace(yaml_path, dest_path)
                _unlink_session_db(sess_id, workspace_dir=workspace_dir)
                entry = entry_map.get(sess_id)
                if entry:
                    entry.status = 'archived'
                rotated.append(sess_id)
        finally:
            if rotated:
                save_session_index(persona_dir, index, workspace_dir=workspace_dir)

        return rotated


def _collect_prune_candidates(
    sessions_dir: Path,
    archive_dir: Path,
    entry_map: dict[str, SessionEntry],
    active_ids: set[str],
) -> dict[str, tuple[datetime, Path | None, Path | None]]:
    records: dict[str, tuple[datetime, Path | None, Path | None]] = {}

    def _scan(folder: Path, is_archive: bool) -> None:
        if not folder.exists():
            return
        for yaml_path in folder.glob('*.yaml'):
            sess_id = yaml_path.stem
            if not is_session_identifier(sess_id):
                continue
            entry = entry_map.get(sess_id)
            if sess_id in active_ids or (entry and entry.status == 'active'):
                continue
            if sess_id in records:
                existing_ts, existing_prim, existing_arch = records[sess_id]
                records[sess_id] = (
                    existing_ts,
                    existing_prim or (None if is_archive else yaml_path),
                    existing_arch or (yaml_path if is_archive else None),
                )
                continue
            notes_obj: SessionNotes | None = None
            with contextlib.suppress(Exception), open(yaml_path, encoding='utf-8') as f:
                notes_obj = SessionNotes(**(yaml_safe_load(f) or {}))
            is_cons = is_archive or bool(
                (notes_obj and notes_obj.consolidation.consolidated) or (entry and entry.consolidation.consolidated)
            )
            if not is_cons:
                continue
            ref_ts = _to_naive_timestamp(
                (notes_obj.consolidation.consolidated_at if notes_obj else None)
                or (entry.consolidation.consolidated_at if entry else None)
                or (entry.updated_at if entry else datetime.fromtimestamp(yaml_path.stat().st_mtime))
            )
            records[sess_id] = (ref_ts, None if is_archive else yaml_path, yaml_path if is_archive else None)

    _scan(sessions_dir, is_archive=False)
    _scan(archive_dir, is_archive=True)
    return records


def _vacuum_session_dbs(
    ws: Path,
    dry_run: bool,
    allowed_session_ids: set[str],
    active_ids: set[str],
) -> list[str]:
    dbs_vacuumed: list[str] = []
    db_root = ws / '.tur' / 'sessions'
    if not db_root.exists():
        return dbs_vacuumed
    for sess_dir in sorted(db_root.iterdir()):
        if not sess_dir.is_dir() or sess_dir.is_symlink():
            continue
        sess_id = sess_dir.name
        if not is_session_identifier(sess_id) or sess_id in active_ids or sess_id not in allowed_session_ids:
            continue
        db_path = sess_dir / 'session.db'
        if not db_path.exists() or db_path.is_symlink():
            continue
        if dry_run:
            dbs_vacuumed.append(sess_id)
            continue
        with contextlib.suppress(sqlite3.Error):
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                conn.execute('VACUUM;')
            finally:
                conn.close()
            dbs_vacuumed.append(sess_id)
    return dbs_vacuumed


def _apply_prune_targets(
    ordered: list[tuple[str, tuple[datetime, Path | None, Path | None]]],
    prune_targets: set[str],
    ws: Path,
    archive_dir: Path,
    index: SessionIndex,
    entry_map: dict[str, SessionEntry],
    delete: bool,
    dry_run: bool,
) -> tuple[list[str], list[str], list[str]]:
    archived_ids: list[str] = []
    deleted_ids: list[str] = []
    dbs_unlinked: list[str] = []

    for sess_id, (_ref_ts, primary_path, arch_path) in ordered:
        if sess_id not in prune_targets:
            continue

        if (ws / '.tur' / 'sessions' / sess_id / 'session.db').exists() and (
            dry_run or _unlink_session_db(sess_id, workspace_dir=ws)
        ):
            dbs_unlinked.append(sess_id)

        if delete:
            if not dry_run:
                if primary_path and primary_path.exists():
                    primary_path.unlink()
                if arch_path and arch_path.exists():
                    arch_path.unlink()
                index.sessions = [s for s in index.sessions if s.id != sess_id]
            deleted_ids.append(sess_id)
        elif primary_path and primary_path.exists():
            if not dry_run:
                archive_dir.mkdir(parents=True, exist_ok=True)
                os.replace(primary_path, archive_dir / primary_path.name)
                if entry := entry_map.get(sess_id):
                    entry.status = 'archived'
            archived_ids.append(sess_id)

    return archived_ids, deleted_ids, dbs_unlinked


def prune_sessions_logic(
    identifier: str | None = None,
    keep: int | None = None,
    max_age_days: int | None = None,
    vacuum: bool = False,
    delete: bool = False,
    dry_run: bool = False,
    workspace_dir: Path | None = None,
) -> dict[str, list[str]]:
    """
    Prunes historical consolidated sessions according to retention count (--keep)
    and/or age (--max-age-days), unlinking old SQLite databases and optionally running VACUUM.
    """
    if keep is not None and keep < 0:
        raise ValueError(f'keep must be >= 0, got {keep}')
    if max_age_days is not None and max_age_days < 0:
        raise ValueError(f'max_age_days must be >= 0, got {max_age_days}')

    active_id = get_active_persona_id(identifier)
    persona_dir = get_persona_path(active_id)
    local_dir = (
        get_local_persona_dir(persona_dir, workspace_dir)
        if dry_run
        else ensure_local_persona_dir(persona_dir, workspace_dir)
    )
    sessions_dir = local_dir / 'sessions'
    archive_dir = get_session_archive_dir(persona_dir, workspace_dir)
    ws = workspace_dir or resolve_workspace_dir() or Path.cwd()

    no_retention_bounds = keep is None and max_age_days is None and not vacuum
    effective_keep = DEFAULT_SESSION_RETENTION_HORIZON if no_retention_bounds else keep

    archived_ids: list[str] = []
    deleted_ids: list[str] = []
    dbs_unlinked: list[str] = []
    persona_session_ids: set[str] = set()
    active_ids: set[str] = set()

    lock_cm = (
        contextlib.nullcontext()
        if dry_run
        else state_lock(local_dir / LOCKS_DIRNAME / SESSION_LOCK_FILENAME, timeout=HEAVY_LOCK_TIMEOUT_SECONDS)
    )
    with lock_cm:
        index = load_session_index(persona_dir, workspace_dir=workspace_dir)
        entry_map = {s.id: s for s in index.sessions}
        active_ids = {x for x in (index.active_session_id, get_active_session_id(ws)) if x}
        records = _collect_prune_candidates(sessions_dir, archive_dir, entry_map, active_ids)

        ordered = sorted(records.items(), key=lambda item: (item[1][0], item[0]), reverse=True)
        prune_targets: set[str] = set()

        if effective_keep is not None:
            prune_targets.update(sess_id for sess_id, _ in ordered[effective_keep:])

        if max_age_days is not None:
            cutoff = datetime.now() - timedelta(days=max_age_days)
            prune_targets.update(sess_id for sess_id, (ref_ts, _prim, _arch) in ordered if ref_ts < cutoff)

        try:
            archived_ids, deleted_ids, dbs_unlinked = _apply_prune_targets(
                ordered=ordered,
                prune_targets=prune_targets,
                ws=ws,
                archive_dir=archive_dir,
                index=index,
                entry_map=entry_map,
                delete=delete,
                dry_run=dry_run,
            )
        finally:
            if not dry_run and (archived_ids or deleted_ids):
                save_session_index(persona_dir, index, workspace_dir=workspace_dir)

        persona_session_ids.update(s.id for s in index.sessions)
        for folder in (sessions_dir, archive_dir):
            if folder.exists():
                persona_session_ids.update(p.stem for p in folder.glob('*.yaml') if is_session_identifier(p.stem))

    dbs_vacuumed = (
        _vacuum_session_dbs(ws, dry_run=dry_run, allowed_session_ids=persona_session_ids, active_ids=active_ids)
        if vacuum
        else []
    )

    return {
        'archived': archived_ids,
        'deleted': deleted_ids,
        'dbs_unlinked': dbs_unlinked,
        'dbs_vacuumed': dbs_vacuumed,
    }


def get_persona_status_summary(
    persona_dir: Path,
    session_id: str | None = None,
    persona_id: str | None = None,
) -> dict[str, Any]:
    """
    Computes a comprehensive status summary dictionary for a persona and active/recent session.

    Unifies status inspection between the CLI (tur status) and MCP server (status() tool).
    """
    from tur import __version__
    from tur.memory import load_cognitive_map

    active_id = persona_id or persona_dir.name

    # Persona info
    persona_name = active_id
    persona_version = 'unknown'
    persona_yaml_path = persona_dir / 'persona.yaml'
    if persona_yaml_path.exists():
        with contextlib.suppress(Exception), open(persona_yaml_path, encoding='utf-8') as f:
            pdata = yaml_safe_load(f)
            persona_name = pdata.get('name', active_id)
            persona_version = pdata.get('version', 'unknown')

    # Session info
    target_session_id = session_id or get_active_session_id()
    session_status = 'none'
    session_created = '-'
    session_updated = '-'
    note_count = 0
    latest_note = None
    latest_note_snippet = '-'
    session_consolidated = False
    derived_memory_count = 0

    index = load_session_index(persona_dir)
    if target_session_id:
        entry = next((s for s in index.sessions if s.id == target_session_id), None)
        if entry:
            session_status = entry.status
            if hasattr(entry, 'created_at') and entry.created_at:
                session_created = entry.created_at.strftime('%Y-%m-%d %H:%M:%S')
            if hasattr(entry, 'updated_at') and entry.updated_at:
                session_updated = entry.updated_at.strftime('%Y-%m-%d %H:%M:%S')

        notes_yaml_path = _resolve_session_notes_file(persona_dir, target_session_id)
        if notes_yaml_path.exists():
            with contextlib.suppress(Exception), open(notes_yaml_path, encoding='utf-8') as f:
                notes_data = yaml_safe_load(f)
                session_notes = SessionNotes(**notes_data)
                note_count = len(session_notes.notes)
                if session_notes.notes:
                    last = max(session_notes.notes, key=lambda n: _to_naive_timestamp(n.timestamp))
                    latest_note = last.content[:200]
                    snippet = last.content[:80].replace('\n', ' ')
                    if len(last.content) > 80:
                        snippet += '…'
                    latest_note_snippet = snippet
    elif index.sessions:
        most_recent = max(index.sessions, key=lambda s: _to_naive_timestamp(s.updated_at))
        target_session_id = most_recent.id
        session_status = most_recent.status + ' (last)'
        if hasattr(most_recent, 'updated_at') and most_recent.updated_at:
            session_updated = most_recent.updated_at.strftime('%Y-%m-%d %H:%M:%S')

    if target_session_id:
        with contextlib.suppress(Exception):
            cons_info = get_session_consolidation_info(persona_dir, target_session_id)
            session_consolidated = cons_info.consolidated
            derived_memory_count = len(cons_info.derived_memory_ids)

    # Memory stats
    memory_manager = MemoryManager(base_dir=persona_dir)
    memory_stats = memory_manager.get_stats()
    memory_count = memory_stats['total']

    # L2 Knowledge Graph
    l2_graph = load_cognitive_map(persona_dir)
    l2_stats = None
    if l2_graph is not None:
        l2_stats = {
            'nodes': l2_graph.number_of_nodes(),
            'edges': l2_graph.number_of_edges(),
        }

    return {
        'tur_version': __version__,
        'persona_name': persona_name,
        'persona_id': active_id,
        'persona_version': persona_version,
        'session_id': target_session_id,
        'session_status': session_status,
        'session_created': session_created,
        'session_updated': session_updated,
        'session_consolidated': session_consolidated,
        'derived_memory_count': derived_memory_count,
        'note_count': note_count,
        'latest_note': latest_note,
        'latest_note_snippet': latest_note_snippet,
        'memory_count': memory_count,
        'memory_stats': memory_stats,
        'l2_stats': l2_stats,
    }
