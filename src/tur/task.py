"""
src/tur/task.py - Task Coordination, Preservation Protocol, and Distributed Manifestation Coordination.

Provides structured task handover, in-flight milestone synchronization,
namespaced board storage (task:<task_id>), dependency resolution (depends_on),
and lease TTL expiration handling.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from tur.session import (
    db_retry,
    get_db_connection,
    init_db,
    read_board_logic,
    session_db_exists,
    write_board_logic,
)

logger = logging.getLogger('tur.task')


def _parse_utc_timestamp(raw: str) -> datetime:
    """Parse an ISO-8601 or SQLite UTC timestamp string into a timezone-aware UTC datetime."""
    dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class WorkItem(BaseModel):
    title: str
    done: bool = False


class ManifestationInfo(BaseModel):
    agent_id: str
    harness: str | None = None
    claimed_at: str | None = None
    completed_at: str | None = None
    lease_ttl_minutes: int = 60


class Task(BaseModel):
    schema_: str = Field(default='https://tur.dev/schemas/task.v1.json', alias='$schema')
    task_id: str
    title: str
    status: Literal['in_progress', 'completed', 'handover', 'blocked', 'abandoned'] = 'in_progress'
    depends_on: list[str] = Field(default_factory=list)
    manifestation: ManifestationInfo | None = None
    objective: str = ''
    work_items: list[WorkItem] = Field(default_factory=list)
    target_files: list[str] = Field(default_factory=list)
    verification_baseline: dict[str, Any] | None = None
    context_breadcrumbs: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.model_dump(by_alias=True, exclude_none=True), indent=indent)


def get_task_key(task_id: str | None) -> str:
    """Returns the board key for a given task ID."""
    if not task_id or task_id in ('task', 'default'):
        return 'task'
    if task_id.startswith('task:'):
        return task_id
    return f'task:{task_id}'


def get_task(session_id: str, task_id: str | None = None) -> Task | None:
    """Retrieves a Task from the session board."""
    key = get_task_key(task_id)
    raw_val = read_board_logic(session_id, key)

    if not raw_val and key != 'task':
        # Fallback: check if the default task matches the requested task_id
        default_val = read_board_logic(session_id, 'task')
        if default_val:
            try:
                data = json.loads(default_val)
                if data.get('task_id') == task_id:
                    return Task.model_validate(data)
            except Exception:
                pass
        return None

    if not raw_val and key == 'task':
        # Fallback: check if there is an active namespaced task
        tasks = list_tasks(session_id)
        active = [t for t in tasks if t.status == 'in_progress']
        return active[0] if active else (tasks[0] if tasks else None)

    if not raw_val:
        return None

    try:
        data = json.loads(raw_val)
        return Task.model_validate(data)
    except Exception:
        return None


@db_retry()
def list_tasks(session_id: str) -> list[Task]:
    """Discovers all tasks registered on the session board."""
    if not session_db_exists(session_id):
        return []

    conn = get_db_connection(session_id)
    try:
        init_db(conn)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT key, value
            FROM session_state
            WHERE key = 'task' OR key LIKE 'task:%'
            ORDER BY updated_at DESC
            """
        )
        rows = cursor.fetchall()
    finally:
        conn.close()

    seen_ids: set[str] = set()
    tasks: list[Task] = []

    for row in rows:
        val = row['value']
        try:
            data = json.loads(val)
            task = Task.model_validate(data)
            if task.task_id not in seen_ids:
                seen_ids.add(task.task_id)
                tasks.append(task)
        except Exception:
            continue

    return tasks


def _is_lease_expired_on_conn(task: Task, conn: Any) -> bool:
    """Checks whether a task's lease has expired using an open SQLite connection."""
    if task.status != 'in_progress' or not task.manifestation or not task.manifestation.claimed_at:
        return False

    try:
        claimed_dt = _parse_utc_timestamp(task.manifestation.claimed_at)
    except Exception as e:
        logger.warning(
            "Failed to parse claimed_at '%s' for task '%s': %s",
            task.manifestation.claimed_at,
            task.task_id,
            e,
        )
        return False

    ttl_minutes = task.manifestation.lease_ttl_minutes or 60
    now_utc = datetime.now(UTC)
    if now_utc <= claimed_dt + timedelta(minutes=ttl_minutes):
        return False

    cursor = conn.cursor()
    cursor.execute('SELECT last_heartbeat FROM agents WHERE id = ?', (task.manifestation.agent_id,))
    row = cursor.fetchone()
    if row and row['last_heartbeat']:
        try:
            hb_dt = _parse_utc_timestamp(str(row['last_heartbeat']))
            if now_utc <= hb_dt + timedelta(minutes=ttl_minutes):
                return False
        except Exception as e:
            logger.warning(
                "Failed to parse last_heartbeat '%s' for agent '%s': %s",
                row['last_heartbeat'],
                task.manifestation.agent_id,
                e,
            )

    return True


@db_retry()
def is_lease_expired(task: Task, session_id: str) -> bool:
    """Checks if the task's manifestation lease has expired."""
    if task.status != 'in_progress' or not task.manifestation or not task.manifestation.claimed_at:
        return False

    try:
        claimed_dt = _parse_utc_timestamp(task.manifestation.claimed_at)
    except Exception as e:
        logger.warning(
            "Failed to parse claimed_at '%s' for task '%s': %s",
            task.manifestation.claimed_at,
            task.task_id,
            e,
        )
        return False

    ttl_minutes = task.manifestation.lease_ttl_minutes or 60
    if datetime.now(UTC) <= claimed_dt + timedelta(minutes=ttl_minutes):
        return False

    if not session_db_exists(session_id):
        return True

    conn = get_db_connection(session_id)
    try:
        init_db(conn)
        return _is_lease_expired_on_conn(task, conn)
    finally:
        conn.close()


def check_dependencies(depends_on: list[str], session_id: str) -> tuple[bool, list[str]]:
    """
    Checks whether all prerequisite task IDs are in 'completed' status.
    Returns (all_met, list_of_unmet_ids).
    """
    if not depends_on:
        return True, []

    tasks = list_tasks(session_id)
    completed_ids = {t.task_id for t in tasks if t.status == 'completed'}
    unmet = [dep for dep in depends_on if dep not in completed_ids]
    return len(unmet) == 0, unmet


def _should_mirror_default(current_default: str | None, task: Task) -> bool:
    """Returns True when ``task`` should mirror into ``'task'`` without clobbering another active task."""
    if not current_default:
        return True
    try:
        def_data = json.loads(current_default)
        def_task_id = def_data.get('task_id')
        if def_task_id and def_task_id != task.task_id and def_data.get('status') == 'in_progress':
            return False
    except Exception:
        return True
    return True


def save_task(session_id: str, task: Task, updated_by: str) -> None:
    """Persists a Task to the session board under namespaced and default keys."""
    namespaced_key = get_task_key(task.task_id)
    payload = task.to_json()

    # Always write to the namespaced coordinate
    write_board_logic(session_id, namespaced_key, payload, updated_by)

    # Mirror to default task key only when empty, same task, or prior default is no longer active
    current_default = read_board_logic(session_id, 'task')
    if _should_mirror_default(current_default, task):
        write_board_logic(session_id, 'task', payload, updated_by)


def _ensure_claim_allowed(
    existing: Task | None,
    task_id: str,
    agent_id: str,
    force: bool,
    conn: Any,
) -> None:
    """Raises TaskConflictError when another manifestation holds an active lease."""
    if (
        existing
        and existing.status == 'in_progress'
        and not force
        and existing.manifestation
        and existing.manifestation.agent_id != agent_id
        and not _is_lease_expired_on_conn(existing, conn)
    ):
        raise ValueError(
            f"TaskConflictError: Task '{task_id}' is currently claimed by "
            f"'{existing.manifestation.agent_id}' (lease active). Pass force=True to reclaim."
        )


@db_retry()
def claim_task(
    session_id: str,
    task_id: str,
    title: str,
    agent_id: str,
    harness: str | None = None,
    objective: str = '',
    work_items: list[str] | None = None,
    target_files: list[str] | None = None,
    depends_on: list[str] | None = None,
    lease_ttl_minutes: int = 60,
    force: bool = False,
) -> Task:
    """Atomically claims a task for a manifestation inside a single SQLite write transaction."""
    namespaced_key = get_task_key(task_id)
    conn = get_db_connection(session_id)
    try:
        init_db(conn)
        conn.isolation_level = None
        conn.execute('BEGIN IMMEDIATE')
        try:
            cursor = conn.cursor()

            # Load existing task atomically under the write lock
            cursor.execute('SELECT value FROM session_state WHERE key = ?', (namespaced_key,))
            row = cursor.fetchone()
            existing: Task | None = None
            if row:
                with_data = json.loads(row['value'])
                existing = Task.model_validate(with_data)
            elif namespaced_key != 'task':
                cursor.execute("SELECT value FROM session_state WHERE key = 'task'")
                def_row = cursor.fetchone()
                if def_row:
                    try:
                        def_data = json.loads(def_row['value'])
                        if def_data.get('task_id') == task_id:
                            existing = Task.model_validate(def_data)
                    except Exception:
                        pass

            _ensure_claim_allowed(existing, task_id, agent_id, force, conn)

            deps = depends_on if depends_on is not None else (existing.depends_on if existing else [])
            if deps:
                cursor.execute("SELECT value FROM session_state WHERE key = 'task' OR key LIKE 'task:%'")
                completed_ids: set[str] = set()
                for t_row in cursor.fetchall():
                    try:
                        t_obj = Task.model_validate(json.loads(t_row['value']))
                        if t_obj.status == 'completed':
                            completed_ids.add(t_obj.task_id)
                    except Exception:
                        continue
                all_met = all(dep in completed_ids for dep in deps)
            else:
                all_met = True
            initial_status: Literal['in_progress', 'blocked'] = 'in_progress' if all_met else 'blocked'

            items: list[WorkItem] = []
            if work_items:
                items = [WorkItem(title=w, done=False) for w in work_items]
            elif existing and existing.work_items:
                items = existing.work_items

            now_iso = datetime.now(UTC).isoformat()
            manifestation = ManifestationInfo(
                agent_id=agent_id,
                harness=harness,
                claimed_at=now_iso,
                lease_ttl_minutes=lease_ttl_minutes,
            )

            task = Task(
                task_id=task_id,
                title=title or (existing.title if existing else task_id),
                status=initial_status,
                depends_on=deps,
                manifestation=manifestation,
                objective=objective or (existing.objective if existing else ''),
                work_items=items,
                target_files=target_files if target_files is not None else (existing.target_files if existing else []),
                verification_baseline=existing.verification_baseline if existing else None,
                context_breadcrumbs=existing.context_breadcrumbs if existing else [],
                recommendations=existing.recommendations if existing else [],
            )

            payload = task.to_json()
            cursor.execute(
                """
                INSERT INTO session_state (key, value, updated_by, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_by = excluded.updated_by,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (namespaced_key, payload, agent_id),
            )

            cursor.execute("SELECT value FROM session_state WHERE key = 'task'")
            def_row = cursor.fetchone()
            current_default = def_row['value'] if def_row else None
            if _should_mirror_default(current_default, task):
                cursor.execute(
                    """
                    INSERT INTO session_state (key, value, updated_by, updated_at)
                    VALUES ('task', ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_by = excluded.updated_by,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (payload, agent_id),
                )

            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        else:
            return task
    finally:
        conn.close()


def check_item(
    session_id: str,
    item_identifier: int | str,
    task_id: str | None = None,
    done: bool = True,
    updated_by: str = 'agent',
) -> Task:
    """Marks a checklist item as completed (done=True) or undone."""
    task = get_task(session_id, task_id)
    if not task:
        raise FileNotFoundError(f"No task found matching '{task_id or 'default'}'")

    matched = False
    # Strict 1-based indexing when an integer/numeric string is supplied
    if isinstance(item_identifier, int) or (isinstance(item_identifier, str) and item_identifier.isdigit()):
        idx = int(item_identifier)
        if 1 <= idx <= len(task.work_items):
            task.work_items[idx - 1].done = done
            matched = True
    else:
        # String match by substring / exact match
        target_lower = str(item_identifier).lower()
        for item in task.work_items:
            if target_lower in item.title.lower():
                item.done = done
                matched = True
                break

    if not matched:
        raise ValueError(f"Work item '{item_identifier}' not found in task '{task.task_id}'")

    save_task(session_id, task, updated_by=updated_by)
    return task


def yield_task(
    session_id: str,
    task_id: str | None = None,
    note: str | None = None,
    updated_by: str = 'agent',
) -> Task:
    """Hands over an active task without marking it completed."""
    task = get_task(session_id, task_id)
    if not task:
        raise FileNotFoundError(f"No task found matching '{task_id or 'default'}'")

    task.status = 'handover'
    if note:
        task.context_breadcrumbs.append(f'Handover note ({datetime.now(UTC).strftime("%Y-%m-%d %H:%M")}): {note}')

    save_task(session_id, task, updated_by=updated_by)
    return task


# Canonical alias
handover_task = yield_task


def seal_task(
    session_id: str,
    task_id: str | None = None,
    updated_by: str = 'agent',
) -> Task:
    """Marks a task as completed and unblocks dependent tasks."""
    task = get_task(session_id, task_id)
    if not task:
        raise FileNotFoundError(f"No task found matching '{task_id or 'default'}'")

    task.status = 'completed'
    if task.manifestation:
        task.manifestation.completed_at = datetime.now(UTC).isoformat()

    save_task(session_id, task, updated_by=updated_by)

    # Check and unblock dependent tasks in the session
    all_tasks = list_tasks(session_id)
    for other in all_tasks:
        if other.status == 'blocked' and task.task_id in other.depends_on:
            all_met, _ = check_dependencies(other.depends_on, session_id)
            if all_met:
                other.status = 'in_progress'
                save_task(session_id, other, updated_by=updated_by)

    return task


# Canonical alias
complete_task = seal_task
