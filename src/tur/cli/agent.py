import contextlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import typer
import yaml
from rich import box
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeElapsedColumn
from rich.table import Table
from typer.core import TyperGroup

from tur import persona, session, task
from tur.cli.common import (
    cli_guard,
    console,
    get_session_status_style,
    handle_cli_error,
    make_version_callback,
    run_scaffold_cli,
)
from tur.compiler import compile_persona
from tur.memory import (
    MemoryManager,
    compute_session_diff,
    create_provenance_and_decay,
    dreaming,
    format_diff_json,
    format_diff_terminal,
    format_graph_as_mermaid,
    inspect_node_provenance,
    load_persona_introspection_context,
    resolve_introspection_strategy,
    run_introspection,
    topological_recall,
)
from tur.metrics import compute_persona_metrics
from tur.models import (
    HarnessDelegationError,
    Memory,
    MemoryLink,
    MemoryScope,
    MemoryType,
    SessionAlreadyConsolidatedError,
)
from tur.session import update_system_state

HELP_PERSONA_ARG = 'The name or UUID of the persona. If omitted, uses the default.'
HELP_SESSION_ID_OPT = 'The session ID.'
ERROR_NO_ACTIVE_SESSION_CLI = '[red]Error: No active session ID found.[/red]'


class DefaultWriteCommandGroup(TyperGroup):
    """Typer group that implicitly routes unknown first arguments to 'write'."""

    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        cmd_names = self.commands.keys()
        if args and not any(arg in cmd_names for arg in args) and not any(arg in ('--help', '-h') for arg in args):
            args = ['write', *list(args)]
        return super().parse_args(ctx, args)


class DefaultSendCommandGroup(TyperGroup):
    """Typer group that implicitly routes unknown first arguments to 'send'."""

    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        cmd_names = self.commands.keys()
        if args and not any(arg in cmd_names for arg in args) and not any(arg in ('--help', '-h') for arg in args):
            args = ['send', *list(args)]
        return super().parse_args(ctx, args)


def emit_json_error(error_type: str, message: str, code: int = 1) -> None:
    """Emits a structured JSON error envelope to stderr and exits."""
    import sys

    err_payload = {
        'status': 'error',
        'error_type': error_type,
        'message': message,
    }
    sys.stderr.write(json.dumps(err_payload, indent=2) + '\n')
    sys.stderr.flush()
    raise typer.Exit(code=code)


app = typer.Typer(
    help='Tur: Persona safe agent runtime.',
    context_settings={'help_option_names': ['-h', '--help']},
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    rich_markup_mode='rich',
)


@app.callback()
def main_callback(
    version: bool = typer.Option(
        False,
        '--version',
        '-V',
        help='Show the version and exit.',
        callback=make_version_callback('tur'),
        is_eager=True,
    ),
) -> None:
    """Tur: Persona safe agent runtime."""


@app.command()
@cli_guard('Error during wake')
def wake(
    session_id: str | None = typer.Option(
        None, help='The session ID to resume or wake under. If omitted, uses active or auto-starts one.'
    ),
    from_session: str | None = typer.Option(
        None, help='Optional ID of a previous session whose last note will seed a newly started session.'
    ),
    agent_id: str | None = typer.Option(None, help='The unique agent ID representing this manifestation.'),
    harness_conversation_id: str | None = typer.Option(None, help='The harness conversation ID.'),
    include_stale: bool = typer.Option(
        False, '--include-stale', help='Include stale/decayed memories in the compiled wake prompt.'
    ),
    token_budget: int | None = typer.Option(
        None,
        '--token-budget',
        '-b',
        help='Token budget for wake prompt compilation. Pass 0 or omit for unbounded.',
    ),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
):
    """Wake the persona and compile the prompt."""
    active_id = persona.get_active_persona_id(identifier)
    _persona_dir = persona.get_persona_path(active_id)

    resolved_session_id = session_id or session.get_active_session_id()
    is_auto_started = False

    if not resolved_session_id:
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        short_hex = uuid4().hex[:8]
        resolved_session_id = f'{ts}_{short_hex}'
        is_auto_started = True

    session.start_session_logic(
        resolved_session_id,
        identifier=active_id,
        previous_session_id=from_session,
        agent_id=agent_id,
        harness_conversation_id=harness_conversation_id,
    )

    update_system_state(active_persona_id=active_id, active_session_id=resolved_session_id)

    state = session.hydrate_session_state(
        active_id,
        session_id=resolved_session_id,
        include_stale=include_stale,
    )

    # Compile (The Awakening)
    eff_budget = None if (token_budget is None or token_budget <= 0) else token_budget
    system_prompt = compile_persona(state, token_budget=eff_budget)

    # Output
    console.print(f'[bold green]--- SYSTEM WAKE: {state.persona.name} (v{state.persona.version}) ---[/bold green]')
    console.print(f'[dim]Active Persona: {active_id} ({state.persona.name})[/dim]')
    if resolved_session_id:
        console.print(f'[dim]Session ID: {resolved_session_id}[/dim]')
    if is_auto_started:
        console.print(f'[dim]Auto-started new session: {resolved_session_id}[/dim]')

    console.print(system_prompt)
    console.print('[bold green]--- SYSTEM READY ---[/bold green]')


@app.command()
@cli_guard()
def learn(
    content: str | None = typer.Argument(None, help='The content of the memory to store.'),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    type: MemoryType = typer.Option(MemoryType.INSIGHT, help='The type of memory.'),
    scope: MemoryScope = typer.Option(MemoryScope.INCARNATION, help='The scope of the memory.'),
    session_id: str = typer.Option(None, help='The name/ID of the session this memory belongs to'),
    confidence: float = typer.Option(
        1.0, '--confidence', min=0.0, max=1.0, help='Epistemic confidence rating in [0.0, 1.0].'
    ),
    file: str | None = typer.Option(
        None, '--file', '--ref', help='Source file or context URI reference (e.g., src/auth.py#L10-L20).'
    ),
    agent: str | None = typer.Option(None, '--agent', help='Author agent ID recording this observation.'),
    harness: str | None = typer.Option(None, '--harness', help='Harness runtime identifier (e.g., antigravity).'),
    json_payload: list[str] | None = typer.Option(
        None, '--json', help='Structured JSON payload(s), file paths, or globs to commit.'
    ),
    supersedes: str | None = typer.Option(
        None, '--supersedes', '-s', help='Existing memory ID to supersede upon contradiction or update.'
    ),
    allow_conflict: bool = typer.Option(
        False, '--allow-conflict', '--force', help='Bypass active TMS contradiction checks and force ingestion.'
    ),
):
    """Create a new memory for a persona, or commit structured JSON memories."""
    if not json_payload and not content:
        console.print('[red]Error: Must provide memory content or --json payload.[/red]')
        raise typer.Exit(code=1)

    active_id = persona.get_active_persona_id(identifier)
    persona_dir = persona.get_persona_path(active_id)
    memory_manager = MemoryManager(base_dir=persona_dir)

    if json_payload:
        from tur._helpers import parse_multi_json_payloads

        payloads = parse_multi_json_payloads(json_payload)
        extracted_memories = []
        for p in payloads:
            if isinstance(p, dict):
                if 'memories' in p and isinstance(p['memories'], list):
                    extracted_memories.extend(p['memories'])
                elif 'added_memories' in p and isinstance(p['added_memories'], list):
                    extracted_memories.extend(p['added_memories'])
                elif 'type' in p and 'content' in p:
                    extracted_memories.append(p)

        count = 0
        for mem_dict in extracted_memories:
            m_type = MemoryType(mem_dict.get('type', type.value))
            m_scope = MemoryScope(mem_dict.get('scope', scope.value))
            m_content = mem_dict.get('content', '')
            m_tags = mem_dict.get('tags', ['json', 'cli'])
            m_conf = float(mem_dict.get('confidence', confidence))
            m_file = mem_dict.get('context_ref') or mem_dict.get('file') or file
            m_agent = mem_dict.get('source_agent') or agent
            m_harness = mem_dict.get('source_harness') or harness or os.environ.get('TUR_HARNESS')

            prov, dec = create_provenance_and_decay(
                memory_type=m_type,
                context_ref=m_file,
                source_agent=m_agent,
                source_harness=m_harness,
            )

            memory = Memory(
                type=m_type,
                scope=m_scope,
                tags=m_tags,
                content=m_content,
                source_session=session_id or mem_dict.get('source_session') or session.get_active_session_id(),
                confidence=m_conf,
                provenance=prov,
                decay=dec,
            )
            saved_path = memory_manager.save(memory)
            count += 1
            console.print(f'[green]Memory saved to {saved_path}[/green]')
        console.print(f'[bold green]Committed {count} memories from JSON payload(s).[/bold green]')
        return

    assert content is not None
    console.print(f"Consolidating memory for '{active_id}': '{content[:50]}...' [{scope.value}]")

    prov, dec = create_provenance_and_decay(
        memory_type=type,
        context_ref=file,
        source_agent=agent,
        source_harness=harness or os.environ.get('TUR_HARNESS'),
    )

    memory = Memory(
        type=type,
        scope=scope,
        tags=['manual', 'cli'],
        content=content,
        source_session=session_id or session.get_active_session_id(),
        confidence=confidence,
        provenance=prov,
        decay=dec,
    )

    from tur.memory.tms import ContradictionInterceptor, InvariantMemoryError

    interceptor = ContradictionInterceptor(memory_manager)

    if not allow_conflict:
        conflicts = interceptor.check_conflicts(content=content, type=type, scope=scope)
        if conflicts:
            core_conflicts = [c for c in conflicts if c.is_core_or_axiom]
            if core_conflicts:
                c = core_conflicts[0]
                console.print(
                    f'\n[bold red][Invariant Memory Error]:'
                    f" Assertion contradicts Invariant Memory '{c.existing_memory_id}'.[/bold red]\n"
                    f"[red]Existing: '{c.existing_content}'[/red]\n"
                    '[red]Agent cannot supersede human-governed Invariant memories.\n'
                    'To propose a change, submit via `tur-adm proposal`.[/red]'
                )
                raise typer.Exit(code=1)

            if supersedes:
                try:
                    interceptor.resolve_supersession(supersedes, memory)
                    console.print(f"[yellow]Superseded prior memory '{supersedes}'.[/yellow]")
                except (FileNotFoundError, InvariantMemoryError) as e:
                    console.print(f'[bold red]Error resolving supersession: {e}[/bold red]')
                    raise typer.Exit(code=1)
            else:
                c = conflicts[0]
                console.print(
                    f'\n[bold yellow]⚠️  TMS Contradiction Detected:[/bold yellow]\n'
                    f'New assertion conflicts with active memory [bold]{c.existing_memory_id}[/bold]:\n'
                    f'  [cyan]Existing:[/cyan] "{c.existing_content}"\n'
                    f'  [cyan]New:[/cyan]      "{content}"\n'
                    f'  [cyan]Reason:[/cyan]   {c.conflict_reason}\n'
                )

                import sys

                if sys.stdin.isatty():
                    choice = (
                        typer.prompt(
                            'Action required: [s] Supersede older memory, [f] Force dual existence, [a] Abort',
                            default='s',
                        )
                        .strip()
                        .lower()
                    )
                    if choice in ('s', 'supersede'):
                        interceptor.resolve_supersession(c.existing_memory_id, memory)
                        console.print(f"[yellow]Superseded memory '{c.existing_memory_id}'.[/yellow]")
                    elif choice in ('f', 'force'):
                        console.print('[yellow]Forced dual existence (--allow-conflict).[/yellow]')
                    else:
                        console.print('[red]Memory ingestion aborted.[/red]')
                        raise typer.Exit(code=1)
                else:
                    console.print(
                        '[red]Non-interactive environment. To resolve, provide `--supersedes <id>` '
                        'or `--allow-conflict`.[/red]'
                    )
                    raise typer.Exit(code=1)
    elif supersedes:
        try:
            interceptor.resolve_supersession(supersedes, memory)
            console.print(f"[yellow]Superseded prior memory '{supersedes}'.[/yellow]")
        except (FileNotFoundError, InvariantMemoryError) as e:
            console.print(f'[bold red]Error resolving supersession: {e}[/bold red]')
            raise typer.Exit(code=1)

    saved_path = memory_manager.save(memory)
    console.print(f'[green]Memory saved to {saved_path}[/green]')


@app.command()
@cli_guard()
def recall(
    query: str = typer.Argument(..., help='The topic or concept to search for in past memories.'),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    effort: int = typer.Option(
        0, '--effort', '-e', min=0, max=10, help='Cognitive effort level in [0..10] for graph retrieval.'
    ),
    deep: bool = typer.Option(
        False, '--deep', help='Convenience alias for --effort 5 (HippoRAG Personalized PageRank + Louvain clusters).'
    ),
    mermaid: bool = typer.Option(False, '--mermaid', help='Render retrieved subgraph as Mermaid flowchart.'),
    top_k: int = typer.Option(5, '--top-k', '-k', help='Maximum number of memory nodes to return.'),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output results as JSON.'),
):
    """Search your deep memory bank for past events, decisions, or knowledge with graph-theoretic retrieval."""
    active_id = persona.get_active_persona_id(identifier)
    persona_dir = persona.get_persona_path(active_id)

    result = topological_recall(
        query=query,
        persona_dir=persona_dir,
        effort=effort,
        deep=deep,
        mermaid=mermaid,
        top_k=top_k,
    )
    console.print(result)


@app.command()
@cli_guard()
def status(
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output status as raw JSON.'),
):
    """Show the current persona, session, and memory status."""
    active_id = persona.get_active_persona_id(identifier)
    persona_dir = persona.get_persona_path(active_id)
    summary = session.get_persona_status_summary(persona_dir=persona_dir, persona_id=active_id)

    if json_output:
        console.print(json.dumps(summary, indent=2, default=str))
        return

    # --- Memory stats ---
    stats = summary['memory_stats']
    active_count = stats['active']
    archived_count = stats['archived']
    subsumed_count = stats['subsumed']

    scope_parts = [f'{k}: {v}' for k, v in sorted(stats['by_scope'].items())]
    scope_str = ', '.join(scope_parts) if scope_parts else 'none'

    type_parts = [f'{k}: {v}' for k, v in sorted(stats['by_type'].items(), key=lambda x: -x[1])]
    type_str = ', '.join(type_parts) if type_parts else 'none'

    l2_info = None
    if summary['l2_stats'] and summary['l2_stats']['nodes'] > 0:
        l2_info = f'{summary["l2_stats"]["nodes"]} nodes, {summary["l2_stats"]["edges"]} edges'

    # --- Render ---
    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    table.add_column('Key', style='bold cyan', no_wrap=True)
    table.add_column('Value', style='white')

    table.add_row('Persona', f'{summary["persona_name"]} [dim](v{summary["persona_version"]})[/dim]')
    table.add_row('Persona ID', summary['persona_id'])
    table.add_row('', '')
    table.add_row('Session ID', summary['session_id'] or '[dim]none[/dim]')
    table.add_row('Status', get_session_status_style(summary['session_status']))
    table.add_row('Started', summary['session_created'])
    table.add_row('Updated', summary['session_updated'])
    table.add_row('Notes', str(summary['note_count']))
    table.add_row('Latest note', f'[dim]{summary["latest_note_snippet"]}[/dim]')
    table.add_row('', '')
    table.add_row(
        'L1 Memories',
        f'{active_count} active [dim]({archived_count} archived, {subsumed_count} subsumed)[/dim]',
    )
    if 'staleness' in stats and stats['total'] > 0:
        st = stats['staleness']
        fresh_str = f'[green]{st["fresh"]} fresh[/green]'
        stale_str = f'[yellow]{st["stale"]} stale[/yellow]'
        unanch_str = f'[dim]{st["unanchored"]} unanchored[/dim]'
        table.add_row('  Freshness', f'{fresh_str}, {stale_str}, {unanch_str}')
    if stats['by_scope']:
        table.add_row('  Scopes', f'[dim]{scope_str}[/dim]')
    if stats['by_type']:
        table.add_row('  Types', f'[dim]{type_str}[/dim]')
    if l2_info:
        table.add_row('L2 Knowledge', f'[green]{l2_info}[/green]')

    console.print(Panel(table, title='[bold]Tur Status[/bold]', border_style='cyan'))


@app.command()
@cli_guard('Error calculating metrics')
def metrics(
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    json_output: bool = typer.Option(False, '--json', help='Output metrics as raw JSON.'),
):
    """Calculate Constraint Dimensionality (C_p) and cognitive load metrics for a persona."""
    report = compute_persona_metrics(identifier)

    if json_output:
        console.print(
            json.dumps(
                report.to_dict(),
                indent=2,
            )
        )
        return

    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    table.add_column('Key', style='bold cyan', no_wrap=True)
    table.add_column('Value', style='white')

    table.add_row('Persona', f'{report.persona_name} [dim]({report.persona_id})[/dim]')
    table.add_row('Principles (N)', str(report.num_principles))
    table.add_row('Constraint Dim (Cp)', f'{report.constraint_dimensionality} [dim]({report.rating_class})[/dim]')
    table.add_row('', '')
    table.add_row('Static Token Cost', f'~{report.static_token_cost}')
    table.add_row('Information Density', f'{report.information_density}')
    table.add_row('', '')
    table.add_row('Graph Nodes / Edges', f'{report.graph_nodes} nodes / {report.graph_edges} edges')
    table.add_row('Knowledge Communities', f'{report.community_count} Louvain Clusters')
    table.add_row(
        'Algebraic Connectivity', f'{report.algebraic_connectivity} [dim]({report.connectivity_status})[/dim]'
    )
    table.add_row('Modularity Score (Q)', f'{report.modularity_score}')
    table.add_row('Betti Numbers (β₀/β₁/β₂)', f'{report.betti_0} / {report.betti_1} / {report.betti_2}')

    console.print(Panel(table, title=f'[bold]System Metrics: {report.persona_name}[/bold]', border_style='cyan'))


@app.command(name='telemetry', hidden=True)
def telemetry(
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    json_output: bool = typer.Option(False, '--json', help='Output metrics as raw JSON.'),
):
    """Backwards-compatible alias for metrics."""
    return metrics(identifier=identifier, json_output=json_output)


def _disambiguate_sleep_args(
    log_path: str | None,
    identifier: str | None,
    from_log: str | None,
) -> tuple[str | None, str | None]:
    """Disambiguates a single positional argument as a persona identifier when it is not a log file path."""
    if log_path and identifier is None and from_log is None:
        looks_like_path = (
            Path(log_path).exists()
            or '/' in log_path
            or '\\' in log_path
            or log_path.lower().endswith(('.log', '.txt', '.md', '.json', '.jsonl'))
        )
        if not looks_like_path:
            with contextlib.suppress(Exception):
                persona.get_active_persona_id(log_path)
                return None, log_path
    return from_log or log_path, identifier


def _ensure_sleep_note_if_needed(
    persona_dir: Path,
    resolved_session_id: str | None,
    note: str | None,
) -> str | None:
    if not resolved_session_id:
        console.print(
            "[red]Error: No active session found. Run 'tur wake', pass '--session-id', "
            "or provide '--from-log'.[/red]"
        )
        raise typer.Exit(code=1)
    if note is not None and note.strip():
        return note.strip()
    existing_notes = session.read_notes_logic(resolved_session_id, limit=500, persona_dir=persona_dir)
    meaningful = [n for n in existing_notes if dreaming._is_meaningful_note(n)]
    if meaningful:
        return None
    if sys.stdin.isatty() and sys.stdout.isatty():
        entered = typer.prompt('Session has no notes. Enter a final descriptive note before sleeping').strip()
        if entered:
            return entered
    console.print(
        f"[red]Error: Session '{resolved_session_id}' has no notes. "
        'Provide a descriptive note via -n / --note before sleeping.[/red]'
    )
    raise typer.Exit(code=1)


def _auto_end_sleep_session(resolved_session_id: str | None, identifier: str | None) -> None:
    if resolved_session_id:
        with contextlib.suppress(FileNotFoundError):
            res_end = session.end_session_logic(resolved_session_id, identifier=identifier)
            console.print(f'[dim]Auto-ended session: {res_end}[/dim]')


@app.command()
@cli_guard('Error during sleep')
def sleep(
    log_path: str | None = typer.Argument(None, help='Optional legacy path to the chat log file to be parsed.'),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    session_id: str | None = typer.Option(
        None, '--session-id', help='The name/ID of the session these memories belong to.'
    ),
    model: str = typer.Option('gemini-3.1-pro-preview', help='The model to use for dreaming (insight extraction).'),
    note: str | None = typer.Option(None, '-n', '--note', help='Final note/utterance to append before sleeping.'),
    commit: list[str] | None = typer.Option(
        None, '--commit', help='Structured JSON payload(s), file path(s), or glob(s) to commit directly.'
    ),
    from_notes: bool = typer.Option(
        False, '--from-notes', help='Distill memories from session notes (default).'
    ),
    from_log: str | None = typer.Option(
        None, '--from-log', help='Legacy fallback: distill memories from an external harness log file.'
    ),
    force: bool = typer.Option(
        False, '--force', help='Bypass the already-consolidated guard and re-dream the session.'
    ),
):
    """Dehydrate a session from session notes (default), a chat log, or structured JSON."""
    resolved_log_path, resolved_identifier = _disambiguate_sleep_args(log_path, identifier, from_log)
    if from_notes and resolved_log_path:
        console.print('[red]Error: Cannot combine --from-notes with --from-log or positional log_path.[/red]')
        raise typer.Exit(code=1)

    active_id = persona.get_active_persona_id(resolved_identifier)
    persona_dir = persona.get_persona_path(active_id)
    resolved_session_id = session_id or session.get_active_session_id()

    log_content: str | None = None
    if resolved_log_path and not commit:
        log_file = Path(resolved_log_path)
        if not log_file.is_file():
            console.print(f"[red]Error: Chat log file not found: '{resolved_log_path}'[/red]")
            raise typer.Exit(code=1)
        log_content = log_file.read_text(encoding='utf-8')

    if resolved_session_id:
        try:
            session.ensure_session_not_consolidated(persona_dir, resolved_session_id, force=force)
        except SessionAlreadyConsolidatedError as e:
            console.print(f'[red]SessionAlreadyConsolidatedError: {e}[/red]')
            raise typer.Exit(code=1) from e

    clean_note = note.strip() if note is not None else None
    if not commit and not resolved_log_path:
        clean_note = _ensure_sleep_note_if_needed(persona_dir, resolved_session_id, clean_note)

    if resolved_session_id and clean_note:
        session.note_logic(clean_note, session_id=resolved_session_id, identifier=resolved_identifier)
        console.print(f"[green]Final note appended to session '{resolved_session_id}'.[/green]")

    try:
        if commit:
            console.print(f"Committing dreams directly for '{active_id}'...")
            status_msg = f"[bold cyan]Committing insights & consolidating memories for '{active_id}'...[/bold cyan]"
            with console.status(status_msg, spinner='dots'):
                count = dreaming.perform_sleep_dreaming(
                    log_content='',
                    active_id=active_id,
                    session_id=resolved_session_id,
                    model=model,
                    commit_payload=commit,
                    force=force,
                    auto_rotate=False,
                )
        elif resolved_log_path:
            console.print(f"Processing session log for '{active_id}' from {resolved_log_path}...")
            status_msg = '[bold cyan]Extracting insights & consolidating session log... (Dreaming)[/bold cyan]'
            with console.status(status_msg, spinner='dots'):
                count = dreaming.perform_sleep_dreaming(
                    log_content=log_content,
                    active_id=active_id,
                    session_id=resolved_session_id,
                    model=model,
                    from_notes=False,
                    force=force,
                    auto_rotate=False,
                )
        else:
            console.print(f"Distilling session notes for '{active_id}' (session '{resolved_session_id}')...")
            status_msg = '[bold cyan]Extracting insights & consolidating session notes... (Dreaming)[/bold cyan]'
            with console.status(status_msg, spinner='dots'):
                count = dreaming.perform_sleep_dreaming(
                    log_content=None,
                    active_id=active_id,
                    session_id=resolved_session_id,
                    model=model,
                    from_notes=True,
                    force=force,
                    auto_rotate=False,
                )

        console.print(f'[bold green]Dreams consolidated. {count} new memories formed.[/bold green]')
        _auto_end_sleep_session(resolved_session_id, resolved_identifier)
        if resolved_session_id:
            session.rotate_session_archive(persona_dir)
    except HarnessDelegationError as e:
        console.print(e.prompt)
        raise typer.Exit(code=0) from None
    except SessionAlreadyConsolidatedError as e:
        console.print(f'[red]SessionAlreadyConsolidatedError: {e}[/red]')
        raise typer.Exit(code=1) from e
    except Exception as e:
        if commit:
            handle_cli_error(e, 'Error during committing dreams')
        console.print(f'[red]Error during dreaming: {e}[/red]')
        return

    console.print('[bold green]State saved. Persona is now sleeping.[/bold green]')


def resolve_cli_context(agent_id_opt: str | None, session_id_opt: str | None) -> tuple[str, str]:
    # 1. Resolve session_id
    sess_id = session_id_opt or session.get_active_session_id()
    if not sess_id:
        console.print("[red]Error: No active session ID found. Run 'wake' first or provide --session-id option.[/red]")
        raise typer.Exit(code=1)

    # 2. Resolve explicit --agent-id flag
    env_agent_id = os.getenv('TUR_AGENT_ID')
    if (
        agent_id_opt
        and env_agent_id
        and agent_id_opt != env_agent_id
        and not agent_id_opt.startswith(env_agent_id + '.')
    ):
        console.print(
            f"[red]Error: Namespace violation: agent_id '{agent_id_opt}' "
            f"does not match calling agent '{env_agent_id}'.[/red]"
        )
        raise typer.Exit(code=1)

    if agent_id_opt:
        with contextlib.suppress(Exception):
            session.register_agent_logic(
                sess_id,
                harness=os.environ.get('TUR_HARNESS', 'cli'),
                agent_id=agent_id_opt,
            )
        return agent_id_opt, sess_id

    # 3. Check $TUR_AGENT_ID set in env
    if env_agent_id:
        return env_agent_id, sess_id

    # 4. Query active session agents
    active_agents: list[dict] = []
    with contextlib.suppress(Exception):
        agents = session.list_agents_logic(sess_id)
        active_agents = [a for a in agents if a.get('status') == 'active']

    if len(active_agents) == 1:
        agent_id = active_agents[0]['id']
        os.environ['TUR_AGENT_ID'] = agent_id
        return agent_id, sess_id

    if len(active_agents) > 1:
        # Match manifestation by OS PID / harness context
        harness_env = os.environ.get('TUR_HARNESS')
        run_token_env = os.environ.get('TUR_RUN_TOKEN')
        for a in active_agents:
            if run_token_env and a.get('run_token') == run_token_env:
                agent_id = a['id']
                os.environ['TUR_AGENT_ID'] = agent_id
                return agent_id, sess_id
            if harness_env and a.get('harness') == harness_env:
                agent_id = a['id']
                os.environ['TUR_AGENT_ID'] = agent_id
                return agent_id, sess_id

    # Auto-spawn and register ephemeral agent ID (Count > 1 with no match, or Count == 0)
    model_slug = os.environ.get('TUR_MODEL_SLUG', 'agent')
    short_hex = uuid4().hex[:8]
    agent_id = f'{model_slug}_cli_{short_hex}'
    harness_name = os.environ.get('TUR_HARNESS', 'cli')

    with contextlib.suppress(Exception):
        session.register_agent_logic(
            sess_id,
            harness=harness_name,
            agent_id=agent_id,
        )

    os.environ['TUR_AGENT_ID'] = agent_id
    return agent_id, sess_id


# ============================================================================
# Tier 2: Sub-apps
# ============================================================================

note_app = typer.Typer(
    cls=DefaultWriteCommandGroup,
    help='Session scratchpad notes (Tier 2).',
    no_args_is_help=True,
)


@note_app.command('write')
@cli_guard('Error saving note')
def note_write_cmd(
    content: str = typer.Argument(..., help='The transient content/note of the current session state.'),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    session_id: str | None = typer.Option(None, help='The session ID to isolate this note to.'),
):
    """Append a chronological note to the active session."""
    res = session.note_logic(content, session_id=session_id, identifier=identifier)
    console.print(f'[green]{res}[/green]')


@note_app.command('read')
def note_read_cmd(
    limit: int = typer.Option(50, '--limit', '-l', help='Max number of notes to retrieve.'),
    session_id: str | None = typer.Option(None, help="The session ID, or 'previous' for immediate parent session."),
    include_previous: bool = typer.Option(False, '--include-previous', help='Prepend notes from the parent session.'),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output notes as JSON.'),
):
    """Read chronological notes from the active session."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_output:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        notes = session.read_notes_logic(sess_id, limit=limit, include_previous=include_previous)
        if json_output:
            console.print(json.dumps(notes, indent=2, default=str))
            return
        if not notes:
            console.print('[dim]No broadcast notes found.[/dim]')
            return
        for note_data in notes:
            console.print(f'[bold yellow][{note_data["sender"]}][/bold yellow] ({note_data["timestamp"]})')
            console.print(f'  {note_data["content"]}')
            console.print('')
    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error reading notes: {e}[/red]')
        raise typer.Exit(code=1)


board_app = typer.Typer(
    help='Shared session board parameters (Blackboard).',
    no_args_is_help=True,
)


@board_app.command('write')
def board_write_cmd(
    key: str = typer.Argument(..., help='The coordinate key.'),
    value: str = typer.Argument(..., help='The value string.'),
    agent_id: str | None = typer.Option(None, help='The modifier agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Write or update parameters on the shared session board."""
    try:
        modifier_id, sess_id = resolve_cli_context(agent_id, session_id)
        res = session.write_board_logic(sess_id, key, value, modifier_id)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error writing to board: {e}[/red]')
        raise typer.Exit(code=1)


@board_app.command('read')
def board_read_cmd(
    key: str = typer.Argument(..., help='The coordinate key.'),
    raw: bool = typer.Option(False, '--raw', help='Output raw value without decoration.'),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output as structured JSON.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Read a coordinate value from the board."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_output:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        val = session.read_board_logic(sess_id, key)
        if val is None:
            if json_output:
                emit_json_error('KeyNotFoundError', f"Key '{key}' not found on session board.")
            console.print(f"[dim]Key '{key}' not set.[/dim]")
        else:
            if json_output:
                try:
                    parsed = json.loads(val)
                except Exception:
                    parsed = val
                console.print(json.dumps({'key': key, 'value': parsed, 'session_id': sess_id}, indent=2))
            elif raw:
                print(val, end='')
            else:
                console.print(val)
    except Exception as e:
        if isinstance(e, typer.Exit):
            raise
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error reading from board: {e}[/red]')
        raise typer.Exit(code=1)


@board_app.command('list')
def board_list_cmd(
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output as structured JSON.'),
):
    """List all keys and metadata currently on the active board."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_output:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        items = session.list_board_logic(sess_id)
        if json_output:
            console.print(json.dumps(items, indent=2, default=str))
            return

        if not items:
            console.print('[dim]Session board is empty.[/dim]')
            return

        table = Table(title=f'Board Parameters for Session {sess_id}', box=box.ROUNDED)
        table.add_column('Key', style='bold cyan')
        table.add_column('Value', style='white')
        table.add_column('Updated By', style='yellow')
        table.add_column('Updated At', style='dim')

        for item in items:
            val_snippet = str(item['value'])
            if len(val_snippet) > 60:
                val_snippet = val_snippet[:57] + '...'
            table.add_row(item['key'], val_snippet, item['updated_by'], str(item['updated_at']))

        console.print(table)
    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error listing board parameters: {e}[/red]')
        raise typer.Exit(code=1)


@board_app.command('clear')
def board_clear_cmd(
    key: str | None = typer.Argument(None, help='Coordinate key to clear. If omitted, requires --all.'),
    all: bool = typer.Option(False, '--all', help='Clear all coordinates on the session board.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Remove a key or clear the session board."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    if not key and not all:
        console.print("[red]Error: Specify a key to clear or pass '--all' to clear the entire board.[/red]")
        raise typer.Exit(code=1)

    try:
        res = session.clear_board_logic(sess_id, key=key, clear_all=all)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error clearing board: {e}[/red]')
        raise typer.Exit(code=1)


message_app = typer.Typer(
    cls=DefaultSendCommandGroup,
    help='Inter-agent messaging and coordination.',
    no_args_is_help=True,
)


@message_app.command('send')
def message_send_cmd(
    target_or_content: str = typer.Argument(..., help='Recipient or content string.'),
    content: str | None = typer.Argument(None, help='Content string if first argument was recipient.'),
    recipient: str = typer.Option(
        '*', '--recipient', '-r', '--to', help='The recipient agent ID, handle, or "*" for broadcast.'
    ),
    type: str = typer.Option(
        'inform', '--type', '-t', help='The message type (inform, query, delegate, ack, warn, etc.).'
    ),
    agent_id: str | None = typer.Option(None, help='The sender agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Send a vector-clock stamped message to peer manifestations."""
    if content is not None:
        actual_recipient = target_or_content
        actual_content = content
    else:
        actual_recipient = recipient
        actual_content = target_or_content

    try:
        sender_id, sess_id = resolve_cli_context(agent_id, session_id)
        sig_id = session.message_logic(sess_id, sender_id, actual_recipient, actual_content, type)
        console.print(f'[green]Message sent successfully. ID: {sig_id}[/green]')
    except Exception as e:
        console.print(f'[red]Error sending message: {e}[/red]')
        raise typer.Exit(code=1)


@message_app.command('read')
def message_read_cmd(
    unread_only: bool = typer.Option(True, '--unread-only/--all', help='Retrieve only unread messages or all.'),
    json_mode: bool = typer.Option(False, '--json', '-j', help='Output raw JSON.'),
    agent_id: str | None = typer.Option(None, help='The reader agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Retrieve incoming coordination messages."""
    try:
        reader_id, sess_id = resolve_cli_context(agent_id, session_id)
        signals = session.read_messages_logic(sess_id, reader_id, unread_only)

        if json_mode:
            console.print(json.dumps(signals, indent=2, default=str))
        else:
            if not signals:
                console.print('[dim]No incoming messages.[/dim]')
                return
            for sig in signals:
                console.print(f'[bold cyan][{sig["sender"]} -> {sig["recipient"]}][/bold cyan] ({sig["type"]})')
                clock_str = f' | VectorClock: {sig["vector_clock"]}' if sig.get('vector_clock') else ''
                console.print(f'  Sequence: {sig["sequence"]}{clock_str} | Timestamp: {sig["timestamp"]}')
                console.print(f'  Content: {sig["content"]}')
                console.print('')
    except Exception as e:
        if json_mode:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error reading messages: {e}[/red]')
        raise typer.Exit(code=1)


@message_app.command('ack')
def message_ack_cmd(
    message_ids: str | None = typer.Argument(None, help='Comma-separated list of message IDs to acknowledge.'),
    all: bool = typer.Option(False, '--all', help='Acknowledge all unread messages for this agent.'),
    agent_id: str | None = typer.Option(None, help='The reader agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Acknowledge read messages to mark them as read."""
    if not message_ids and not all:
        console.print("[red]Error: Specify message IDs or pass '--all' to acknowledge all messages.[/red]")
        raise typer.Exit(code=1)

    try:
        reader_id, sess_id = resolve_cli_context(agent_id, session_id)
        if all:
            unread = session.read_messages_logic(sess_id, reader_id, unread_only=True)
            ids = [s['id'] for s in unread]
        else:
            ids = [mid.strip() for mid in (message_ids or '').split(',') if mid.strip()]

        if not ids:
            console.print('[dim]No messages to acknowledge.[/dim]')
            return

        res = session.ack_messages_logic(sess_id, reader_id, ids)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error acknowledging messages: {e}[/red]')
        raise typer.Exit(code=1)


agent_app_sub = typer.Typer(
    help='Manifestation and distributed manifestation coordination.',
    no_args_is_help=True,
)


@agent_app_sub.command('list')
def agent_list_cmd(
    session_id: str | None = typer.Option(None, help='Session ID. If omitted, uses active session.'),
    active_only: bool = typer.Option(False, '--active-only', help='Filter to only active manifestations.'),
    json_mode: bool = typer.Option(False, '--json', '-j', help='Output in JSON format.'),
):
    """List all active agent manifestations and heartbeats."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_mode:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        agents = session.list_agents_logic(sess_id)
        if active_only:
            agents = [a for a in agents if a.get('status') == 'active']

        if json_mode:
            console.print(json.dumps(agents, indent=2, default=str))
        else:
            table = Table(title=f'Manifestations in Session {sess_id}')
            table.add_column('Agent ID', style='cyan')
            table.add_column('Harness', style='magenta')
            table.add_column('Substrate', style='green')
            table.add_column('Status', style='yellow')
            table.add_column('Last Heartbeat', style='white')

            for agent in agents:
                table.add_row(
                    agent['id'], agent['harness'], agent['substrate'], agent['status'], str(agent['last_heartbeat'])
                )
            console.print(table)
    except Exception as e:
        if json_mode:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error listing agents: {e}[/red]')
        raise typer.Exit(code=1)


@agent_app_sub.command('whoami')
def agent_whoami_cmd(
    json_output: bool = typer.Option(False, '--json', '-j', help='Output as structured JSON.'),
    agent_id: str | None = typer.Option(None, help='The agent ID override.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Display current inferred agent identity, harness, and session context."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_output:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        resolved_id, _ = resolve_cli_context(agent_id, sess_id)
        agents = session.list_agents_logic(sess_id)
        matched = next((a for a in agents if a['id'] == resolved_id), None)

        info = {
            'agent_id': resolved_id,
            'session_id': sess_id,
            'harness': matched['harness'] if matched else os.environ.get('TUR_HARNESS', 'terminal'),
            'substrate': matched['substrate'] if matched else os.environ.get('TUR_SUBSTRATE', 'local'),
            'status': matched['status'] if matched else 'active',
            'run_token': matched.get('run_token') if matched else os.environ.get('TUR_RUN_TOKEN'),
            'last_heartbeat': str(matched['last_heartbeat']) if matched else None,
        }

        if json_output:
            console.print(json.dumps(info, indent=2))
        else:
            table = Table(title='Agent Identity (whoami)', box=box.ROUNDED)
            table.add_column('Field', style='bold cyan')
            table.add_column('Value', style='white')
            table.add_row('Agent ID', info['agent_id'])
            table.add_row('Session ID', info['session_id'])
            table.add_row('Harness', info['harness'])
            table.add_row('Substrate', info['substrate'])
            table.add_row('Status', info['status'])
            if info['run_token']:
                table.add_row('Run Token', str(info['run_token']))
            console.print(table)
    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error resolving agent identity: {e}[/red]')
        raise typer.Exit(code=1)


@agent_app_sub.command('register')
def agent_register_cmd(
    harness: str = typer.Option(..., '--harness', '-H', help='The harness name (e.g. claude, antigravity, terminal).'),
    agent_id: str | None = typer.Option(None, '--agent-id', '-a', help='Optional explicit agent ID.'),
    substrate: str = typer.Option('local', '--substrate', '-s', help='The substrate name.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output registered info as JSON.'),
):
    """Explicitly register a new manifestation."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        if json_output:
            emit_json_error('SessionNotFoundError', 'No active session ID found.')
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    try:
        registered = session.register_agent_logic(
            sess_id,
            harness=harness,
            agent_id=agent_id,
            substrate=substrate,
        )
        if json_output:
            console.print(json.dumps(registered, indent=2))
        else:
            msg = f"Registered agent '{registered['id']}' under harness '{registered['harness']}'."
            console.print(f'[bold green]{msg}[/bold green]')
    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error registering agent: {e}[/red]')
        raise typer.Exit(code=1)


@app.command()
@cli_guard('Error during diff')
def diff(
    base_session_id: str | None = typer.Argument(None, help='Base session ID (or predecessor if omitted).'),
    target_session_id: str | None = typer.Argument(None, help='Target session ID (or active session if omitted).'),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output diff as structured JSON.'),
    type_filter: str | None = typer.Option(None, '--type', help='Filter by memory type (e.g. fact, insight).'),
    scope_filter: str | None = typer.Option(
        None, '--scope', help='Filter by memory scope (e.g. incarnation, universal).'
    ),
    identifier: str | None = typer.Option(None, '--persona', help='Persona identifier (default: active persona).'),
):
    """Inspect memory mutations, additions, supersessions, and contradictions across sessions."""
    deltas = compute_session_diff(
        base_session_id=base_session_id,
        target_session_id=target_session_id,
        persona_id=identifier,
        type_filter=type_filter,
        scope_filter=scope_filter,
    )

    if json_output:
        console.print(json.dumps(format_diff_json(deltas), indent=2))
    else:
        console.print(format_diff_terminal(deltas, session_id=target_session_id))


task_app = typer.Typer(
    help='Task coordination and context preservation commands.',
    no_args_is_help=True,
)


@task_app.command('list')
def task_list_cmd(
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output as raw JSON.'),
):
    """List all tasks registered on the session board."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    tasks = task.list_tasks(sess_id)
    if json_output:
        import json

        console.print(json.dumps([t.model_dump(by_alias=True) for t in tasks], indent=2))
        return

    if not tasks:
        console.print('[dim]No tasks found on session board.[/dim]')
        return

    table = Table(title='Tasks', box=box.ROUNDED)
    table.add_column('Task ID', style='bold cyan')
    table.add_column('Title', style='white')
    table.add_column('Status', style='bold')
    table.add_column('Agent', style='yellow')
    table.add_column('Progress', style='green')

    for t in tasks:
        done_count = sum(1 for item in t.work_items if item.done)
        total_count = len(t.work_items)
        progress = f'{done_count}/{total_count}' if total_count > 0 else '-'
        status_style = 'green' if t.status == 'completed' else ('yellow' if t.status == 'in_progress' else 'red')
        agent = t.manifestation.agent_id if t.manifestation else '-'
        table.add_row(t.task_id, t.title, f'[{status_style}]{t.status}[/{status_style}]', agent, progress)

    console.print(table)


@task_app.command('show')
def task_show_cmd(
    task_id: str | None = typer.Argument(None, help='Optional task ID. If omitted, shows active task.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output as raw JSON.'),
):
    """Display details and checklist for a task."""
    sess_id = session_id or session.get_active_session_id()
    if not sess_id:
        console.print(ERROR_NO_ACTIVE_SESSION_CLI)
        raise typer.Exit(code=1)

    t = task.get_task(sess_id, task_id)
    if not t:
        target = task_id or 'active'
        console.print(f"[dim]No task found for '{target}'.[/dim]")
        raise typer.Exit(code=1)

    if json_output:
        console.print(t.to_json())
        return

    status_style = 'green' if t.status == 'completed' else ('yellow' if t.status == 'in_progress' else 'red')
    console.print(f'\n[bold cyan]Task:[/bold cyan] {t.task_id} - [bold]{t.title}[/bold]')
    console.print(f'Status: [{status_style}]{t.status}[/{status_style}]')
    if t.depends_on:
        console.print(f'Depends on: [magenta]{", ".join(t.depends_on)}[/magenta]')
    if t.manifestation:
        console.print(f'Agent: [yellow]{t.manifestation.agent_id}[/yellow] (Harness: {t.manifestation.harness or "-"})')
    if t.objective:
        console.print(f'Objective: {t.objective}')

    if t.work_items:
        console.print('\n[bold]Work Items:[/bold]')
        for idx, item in enumerate(t.work_items, 1):
            mark = '[green]✓[/green]' if item.done else '[red]✗[/red]'
            console.print(f'  {idx}. {mark} {item.title}')

    if t.target_files:
        console.print(f'\nTarget Files: [dim]{", ".join(t.target_files)}[/dim]')
    if t.recommendations:
        console.print('\n[bold]Recommendations:[/bold]')
        for r in t.recommendations:
            console.print(f'  * {r}')


@task_app.command('claim')
def task_claim_cmd(
    task_id: str = typer.Argument(..., help='The task ID (e.g. task-123).'),
    title: str = typer.Option(..., '--title', '-t', help='Human-readable title of the task.'),
    objective: str = typer.Option('', '--objective', '-o', help='Objective of the task.'),
    work_items: list[str] | None = typer.Option(None, '--item', '-i', help='Work item checklist items.'),
    depends_on: list[str] | None = typer.Option(None, '--depends-on', '-d', help='Task IDs this task depends on.'),
    target_files: list[str] | None = typer.Option(None, '--target', help='Target files.'),
    ttl: int = typer.Option(60, '--ttl', help='Lease TTL in minutes.'),
    force: bool = typer.Option(False, '--force', help='Force claim even if lease is still active.'),
    agent_id: str | None = typer.Option(None, help='The modifier agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Claim a task on the session board."""
    try:
        modifier_id, sess_id = resolve_cli_context(agent_id, session_id)
        t = task.claim_task(
            session_id=sess_id,
            task_id=task_id,
            title=title,
            agent_id=modifier_id,
            harness=os.environ.get('TUR_HARNESS', 'cli'),
            objective=objective,
            work_items=work_items,
            target_files=target_files,
            depends_on=depends_on,
            lease_ttl_minutes=ttl,
            force=force,
        )
        console.print(f"[green]Claimed task '{t.task_id}' (Status: {t.status}).[/green]")
    except Exception as e:
        console.print(f'[red]Error claiming task: {e}[/red]')
        raise typer.Exit(code=1)


@task_app.command('check')
def task_check_cmd(
    item: str = typer.Argument(..., help='Item index (1-based) or substring title to mark done.'),
    task_id: str | None = typer.Option(None, '--task', help='Optional task ID.'),
    done: bool = typer.Option(True, '--done/--undone', help='Whether the item is marked completed or pending.'),
    agent_id: str | None = typer.Option(None, help='The modifier agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Mark a checklist item in a task as completed or undone."""
    try:
        modifier_id, sess_id = resolve_cli_context(agent_id, session_id)
        t = task.check_item(sess_id, item, task_id=task_id, done=done, updated_by=modifier_id)
        console.print(f"[green]Updated task '{t.task_id}'.[/green]")
    except Exception as e:
        console.print(f'[red]Error checking item: {e}[/red]')
        raise typer.Exit(code=1)


@task_app.command('handover')
def task_handover_cmd(
    task_id: str | None = typer.Argument(
        None, help='Optional task ID to handover. If omitted, hands over active task.'
    ),
    note: str | None = typer.Option(None, '--note', '-n', help='Optional handover note.'),
    agent_id: str | None = typer.Option(None, help='The modifier agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Hand over an active task (sets status to 'handover')."""
    try:
        modifier_id, sess_id = resolve_cli_context(agent_id, session_id)
        t = task.yield_task(sess_id, task_id=task_id, note=note, updated_by=modifier_id)
        console.print(f"[yellow]Handed over task '{t.task_id}' (Status: handover).[/yellow]")
    except Exception as e:
        console.print(f'[red]Error handing over task: {e}[/red]')
        raise typer.Exit(code=1)


@task_app.command('complete')
def task_complete_cmd(
    task_id: str | None = typer.Argument(None, help='Optional task ID to complete. If omitted, completes active task.'),
    agent_id: str | None = typer.Option(None, help='The modifier agent ID.'),
    session_id: str | None = typer.Option(None, help=HELP_SESSION_ID_OPT),
):
    """Complete a task (sets status to 'completed' and unblocks dependents)."""
    try:
        modifier_id, sess_id = resolve_cli_context(agent_id, session_id)
        t = task.seal_task(sess_id, task_id=task_id, updated_by=modifier_id)
        console.print(f"[green]Completed task '{t.task_id}' (Status: completed).[/green]")
    except Exception as e:
        console.print(f'[red]Error completing task: {e}[/red]')
        raise typer.Exit(code=1)


app.add_typer(task_app, name='task')


@app.command()
def tired(
    agent_id: Annotated[str | None, typer.Option(help='The agent ID.')] = None,
    session_id: Annotated[str | None, typer.Option(help=HELP_SESSION_ID_OPT)] = None,
    transcript: Annotated[str | None, typer.Option(help='Optional chat log transcript content.')] = None,
    staged_payload: Annotated[
        str | None,
        typer.Option(
            '--staged-payload',
            '--commit',
            help='Optional structured JSON payload (graph or memory list) to stage for Meditation Sync.',
        ),
    ] = None,
):
    """Transition agent to idle, stage discoveries, and execute Meditation Sync on sleep consensus."""
    try:
        active_agent, sess_id = resolve_cli_context(agent_id, session_id)
        res = session.tired_logic(sess_id, active_agent, transcript, staged_payload=staged_payload)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error executing tired command: {e}[/red]')
        raise typer.Exit(code=1)


@app.command()
def verify(
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
    strict: bool = typer.Option(
        False, '--strict', help='Fail with non-zero exit code if any stale memories are detected.'
    ),
    json_output: bool = typer.Option(False, '--json', '-j', help='Output verification result as structured JSON.'),
):
    """Verify the cryptographic integrity and epistemic staleness of all memory files."""
    failures = None
    stale_memories = []
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)

        if not json_output:
            console.print(f"Verifying memory integrity for persona '{active_id}'...")
        failures = memory_manager.verify_integrity()
        if not json_output:
            if failures:
                console.print('[bold red]TAMPERED STATE: Cryptographic verification failed![/bold red]')
                for path, error in failures:
                    console.print(f'  [red]File:[/red] {path}')
                    console.print(f'  [red]Reason:[/red] {error}')
            else:
                console.print('[bold green]All memory banks verified successfully. Integrity conserved.[/bold green]')

        # Epistemic staleness checks
        stale_memories = memory_manager.get_stale_memories()
        if not json_output and stale_memories:
            console.print(
                f'[yellow]Detected {len(stale_memories)} stale/unanchored/refuted memories:[/yellow]'
            )
            for mem, st, reason in stale_memories:
                status_color = 'red' if st in ('stale', 'refuted') else 'dim'
                console.print(f'  [{status_color}]• [{st.upper()}][/] {mem.id[:8]} ({mem.type.value}): {reason}')

    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[bold red]TAMPERED STATE: {e}[/bold red]')
        raise typer.Exit(code=1)

    has_err = bool(failures or (strict and any(st == 'stale' for _, st, _ in stale_memories)))
    if json_output:
        payload = {
            'status': 'error' if has_err else 'ok',
            'failures': [{'file': str(path), 'reason': str(error)} for path, error in (failures or [])],
            'stale_memories': [
                {'id': mem.id, 'type': mem.type.value, 'staleness': st, 'reason': reason}
                for mem, st, reason in stale_memories
            ],
        }
        console.print(json.dumps(payload, indent=2))
        if has_err:
            raise typer.Exit(code=1)
        return

    if has_err:
        raise typer.Exit(code=1)


@app.command()
def introspect(
    identifier: Annotated[str | None, typer.Argument(help=HELP_PERSONA_ARG)] = None,
    all: Annotated[
        bool,
        typer.Option('--all', help='Force bootstrap compilation from scratch (loads active and subsumed).'),
    ] = False,
    visualize: Annotated[
        bool,
        typer.Option('--visualize', help='Output a Mermaid representation of the Knowledge Graph.'),
    ] = False,
    model: Annotated[
        str,
        typer.Option(help='The model to use for extraction (MCP sampling emulator).'),
    ] = 'gemini-3.1-pro-preview',
    commit: Annotated[
        list[str] | None,
        typer.Option(
            '--commit',
            help='Structured JSON payload(s), file path(s), or glob(s) containing ExtractedGraph(s) to commit.',
        ),
    ] = None,
    monolithic: Annotated[
        bool,
        typer.Option(
            '--monolithic',
            help='Run single-pass persona introspection (shortcut for --strategy monolithic).',
        ),
    ] = False,
    strategy: Annotated[
        str | None,
        typer.Option('--strategy', help='Override introspection strategy: monolithic, chain, or assembly.'),
    ] = None,
    test_mode: Annotated[
        bool,
        typer.Option('--test-mode', hidden=True, help='Enable mock mode for testing without GenAI key.'),
    ] = False,
):
    """
    Compress L1 memories into the L2 Cognitive Map using the persona's configured introspection strategy.
    """

    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        persona_obj, compaction_cfg = load_persona_introspection_context(persona_dir)
        resolved_strategy = resolve_introspection_strategy(
            compaction_cfg, strategy=strategy, monolithic=monolithic
        ).value
        persona_label = persona_obj.name if persona_obj is not None else active_id

        console.print(f"Running introspection for persona '{persona_label}' (strategy: {resolved_strategy})...")
        with Progress(
            SpinnerColumn(),
            TextColumn('[progress.description]{task.description}'),
            BarColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            console=console,
            transient=False,
        ) as progress:
            task_handle = progress.add_task('[cyan]Introspecting L2 Cognitive Map...[/cyan]', total=None)
            last_total = 1

            def on_progress(current: int, total: int, description: str) -> None:
                nonlocal last_total
                last_total = max(total, 1)
                progress.update(
                    task_handle,
                    total=last_total,
                    completed=current - 1,
                    description=f'[cyan][{current}/{total}] {description}[/cyan]',
                )

            graph = run_introspection(
                persona_dir,
                bootstrap=all,
                model=model,
                test_mode=test_mode,
                commit_payload=commit,
                progress_callback=on_progress,
                strategy=strategy,
                monolithic=monolithic,
            )
            progress.update(
                task_handle,
                total=last_total,
                completed=last_total,
                description='[bold green]✓ Introspection complete.[/bold green]',
            )

        final_strategy = graph.graph.get('introspection_strategy') or resolved_strategy
        console.print(
            f'[bold green]Introspection ({final_strategy}) completed successfully. '
            'L2 Cognitive Map updated.[/bold green]'
        )

        if visualize:
            console.print('\n[bold cyan]--- Mermaid L2 Graph ---[/bold cyan]')
            console.print(format_graph_as_mermaid(graph))
            console.print('[bold cyan]------------------------[/bold cyan]')

    except HarnessDelegationError as e:
        console.print(e.prompt)
        raise typer.Exit(code=0)
    except Exception as e:
        console.print(f'[red]Error during introspection: {e}[/red]')
        raise typer.Exit(code=1)


@app.command()
@cli_guard('Error evolving memory')
def evolve(
    memory_id: str = typer.Argument(..., help='The SHA-256 hash or part of the L1 memory ID to promote/refine.'),
    core_type: str = typer.Option(
        'existential_alignment',
        '--core-type',
        help='The core transition category: existential_alignment, relational_discovery, or identity_transition.',
    ),
    principle: str = typer.Option(
        '',
        '--principle',
        '--derived-principle',
        help='The concrete behavioral constraint/instruction (derived principle).',
    ),
    covenant: str = typer.Option(
        '',
        '--covenant',
        '--ethical-covenant',
        help='The ethical commitment/promise to the user or self.',
    ),
    elevation_type: str = typer.Option(
        'core',
        '--type',
        '--elevation-type',
        help='Elevation tier: "core" (Core Memory) or "principle" (Constitutional Principle).',
    ),
    principle_name: str | None = typer.Option(
        None,
        '--principle-name',
        help='The abstract principle name (e.g., "Epistemic Provenance"). Required for --type principle.',
    ),
    principle_avatar: str | None = typer.Option(
        None,
        '--principle-avatar',
        help='The philosophical persona/avatar (e.g., "Spinoza"). Optional for --type principle.',
    ),
    principle_weight: float = typer.Option(
        1.0,
        '--principle-weight',
        help='The importance weight (0.0 to 2.0). Optional for --type principle.',
    ),
    principle_justification: str | None = typer.Option(
        None,
        '--principle-justification',
        help='Justification for principle elevation. Required for --type principle.',
    ),
    force: bool = typer.Option(
        False,
        '--force',
        '-f',
        help='Proceed even if the Falsification Resistance Score (Phi) is below the threshold.',
    ),
    identifier: str | None = typer.Argument(None, help=HELP_PERSONA_ARG),
):
    """Refine a lived experience (an existing memory or note) into a Core Memory or Constitutional Principle.

    By default (--type core), promotes a memory to Core Memory with 'pending_approval' status.
    With --type principle, stages a Constitutional Principle for sovereign human ratification
    via 'tur-adm persona approve-principle'.
    """
    from tur.evolution import (
        PHI_CORE_TO_PRINCIPLE,
        build_staged_principle_memory,
        evaluate_elevation,
        stage_principle,
    )

    active_id = persona.get_active_persona_id(identifier)
    persona_dir = persona.get_persona_path(active_id)
    memory_manager = MemoryManager(base_dir=persona_dir)
    all_mems = memory_manager.load_all()

    matching_mem = next((m for m in all_mems if m.id.startswith(memory_id)), None)
    if not matching_mem:
        console.print(f"[red]Error: No memory found matching ID '{memory_id}'[/red]")
        raise typer.Exit(code=1)

    eval_result = evaluate_elevation(matching_mem, persona_dir=persona_dir, all_memories=all_mems)
    console.print(f'[dim]Phi score: {eval_result.phi_score:.2f} - {eval_result.reason}[/dim]')

    if elevation_type == 'core':
        if not principle or not covenant:
            console.print(
                '[red]Error: --principle/--derived-principle and --covenant/--ethical-covenant '
                'are required when --type core.[/red]'
            )
            raise typer.Exit(code=1)

        link = MemoryLink(uri=f'tur://memory/{matching_mem.id}', relation='refines')
        core_mem = Memory(
            type=MemoryType.CORE,
            scope=MemoryScope.UNIVERSAL,
            tags=['evolution', 'core'],
            content=matching_mem.content,
            links=[link],
            source_session=matching_mem.source_session,
            core_type=core_type,
            derived_principle=principle,
            ethical_covenant=covenant,
            status='pending_approval',
            elevation_level=max(3, eval_result.current_level),
            falsification_resistance_score=eval_result.phi_score,
            corroboration_count=eval_result.corroboration_count,
            refutation_count=eval_result.refutation_count,
            degree_centrality=eval_result.degree_centrality,
        )

        saved_path = memory_manager.save(core_mem)
        console.print(f"[green]Core Memory created and staged in 'pending_approval' status: {saved_path}[/green]")
        console.print(
            f'To approve and activate this axiom, run: [bold]tur-adm memory approve {core_mem.id[:8]}[/bold]'
        )

    elif elevation_type == 'principle':
        if not principle_name:
            console.print('[red]Error: --principle-name is required when --type principle.[/red]')
            raise typer.Exit(code=1)
        if not principle_justification:
            console.print('[red]Error: --principle-justification is required when --type principle.[/red]')
            raise typer.Exit(code=1)

        if eval_result.phi_score < PHI_CORE_TO_PRINCIPLE and not force:
            console.print(
                f'[yellow]Warning: Phi score {eval_result.phi_score:.2f} is below the '
                f'Principle threshold of {PHI_CORE_TO_PRINCIPLE:.1f}. Elevation may not be sustainable.[/yellow]'
            )
            if not typer.confirm('Proceed anyway?'):
                raise typer.Exit(code=0)

        staged_principle = stage_principle(
            memory_id=matching_mem.id,
            name=principle_name,
            avatar=principle_avatar,
            weight=principle_weight,
            justification=principle_justification,
            derived_principle=principle or None,
        )

        staged_mem = build_staged_principle_memory(
            matching_mem,
            staged_principle,
            eval_result,
            derived_principle=principle or None,
            ethical_covenant=covenant or principle_justification,
        )
        saved_path = memory_manager.save(staged_mem)

        console.print(f'[green]Principle staged for sovereign ratification: {saved_path}[/green]')
        console.print(f'  Staged ID: {staged_mem.id[:8]}')
        console.print(f'  Name: {staged_principle.name}')
        console.print(f'  Weight: {staged_principle.weight}')
        console.print(f'  Justification: {principle_justification}')
        console.print()
        console.print('To ratify this principle into the persona constitution, run:')
        console.print(f'  [bold]tur-adm persona approve-principle {staged_mem.id[:8]}[/bold]')
    else:
        console.print(f'[red]Error: Unknown elevation type "{elevation_type}". Use "core" or "principle".[/red]')
        raise typer.Exit(code=1)


@app.command(name='scaffold', help='Generate repository-level AI agent scaffolding (AGENTS.md or CLAUDE.md).')
def scaffold_cmd(
    format: str = typer.Option('aaif', '--format', '-f', help='Scaffold format: "aaif" (default) or "claude"'),
    output: Path | None = typer.Option(
        None, '--output', '-o', help='Target output filepath (defaults to AGENTS.md or CLAUDE.md)'
    ),
    force: bool = typer.Option(False, '--force', help='Overwrite existing scaffold file without error'),
) -> None:
    """Generates repository-level AI agent guidelines conforming to AAIF or Claude Code standards."""
    run_scaffold_cli(format=format, output=output, force=force)


def _render_provenance_panel(info: dict) -> Panel:
    """Build a Rich Panel displaying an L2 node's N[X] provenance and JTMS metadata."""
    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
    table.add_column('Field', style='bold cyan', no_wrap=True)
    table.add_column('Value', style='white')

    table.add_row('Node ID', str(info['node_id']))
    table.add_row('Type / Status', f"{info['type']} [dim]({info['status']})[/dim]")
    table.add_row('Confidence', f"{info['confidence']:.4f}")
    table.add_row('Pinned', 'yes' if info['pinned'] else 'no')
    decay_val = info.get('decay_rate')
    decay_str = f'{decay_val}' if decay_val is not None else 'default'
    boundary_str = 'yes (decay_rate=0.0)' if info['is_apophatic_boundary'] else f'no (decay_rate={decay_str})'
    table.add_row('Apophatic Boundary', boundary_str)
    table.add_row('Content', str(info['content']))
    table.add_row('', '')
    table.add_row('Provenance N[X]', f"[bold green]{info['provenance']}[/bold green]")
    manifestations = ', '.join(info['manifestations']) if info['manifestations'] else 'none'
    table.add_row('Manifestations', manifestations)
    table.add_row('Support / Degree', f"{info['total_support']} / {info['degree']}")
    if info.get('historical_provenance'):
        table.add_row('Historical N[X]', f"[yellow]{info['historical_provenance']}[/yellow]")
    if info.get('source_confidences'):
        conf_pairs = ', '.join(f'{k}={v:.3f}' for k, v in sorted(info['source_confidences'].items()))
        table.add_row('Source Confidences', conf_pairs)

    justifications = info.get('jtms_justifications') or []
    if justifications:
        j_lines = [
            f"{j.get('assertion_id')}: IN={j.get('in_list', [])} OUT={j.get('out_list', [])} ({j.get('status', 'IN')})"
            for j in justifications
        ]
        table.add_row('JTMS Justifications', '\n'.join(j_lines))

    if info.get('related_dilemmas'):
        table.add_row('Related Dilemmas', ', '.join(info['related_dilemmas']))
    if info.get('incoming_relations'):
        inc = ', '.join(f"{r['source']} -[{r['type']}]->" for r in info['incoming_relations'])
        table.add_row('Incoming', inc)
    if info.get('outgoing_relations'):
        out = ', '.join(f"-[{r['type']}]-> {r['target']}" for r in info['outgoing_relations'])
        table.add_row('Outgoing', out)

    return Panel(table, title=f"[bold]Provenance Inspection: {info['node_id']}[/bold]", border_style='cyan')


def inspect_provenance_cmd(
    node_id: Annotated[str, typer.Argument(help='The L2 Cognitive Map node ID or unique prefix to inspect.')],
    identifier: Annotated[str | None, typer.Argument(help=HELP_PERSONA_ARG)] = None,
    json_output: Annotated[
        bool, typer.Option('--json', '-j', help='Output provenance inspection as structured JSON.')
    ] = False,
) -> None:
    """Inspect the N[X] provenance polynomial and JTMS justifications of an L2 node."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        info = inspect_node_provenance(persona_dir, node_id)
    except Exception as e:
        if json_output:
            emit_json_error(type(e).__name__, str(e))
        console.print(f'[red]Error inspecting provenance: {e}[/red]')
        raise typer.Exit(code=1) from e

    if json_output:
        console.print(json.dumps(info, indent=2, default=str))
        return
    console.print(_render_provenance_panel(info))


memory_app = typer.Typer(
    help='Epistemic memory ledger and cognitive graph (Tier 2).',
    no_args_is_help=True,
)
memory_app.command('recall')(recall)
memory_app.command('learn')(learn)
memory_app.command('diff')(diff)
memory_app.command('introspect')(introspect)
memory_app.command('verify')(verify)
memory_app.command('provenance')(inspect_provenance_cmd)

# Domain Sub-app Registrations
app.add_typer(note_app, name='note')
app.add_typer(board_app, name='board')
app.add_typer(message_app, name='message')
app.add_typer(agent_app_sub, name='agent')
app.add_typer(memory_app, name='memory')

# Top-level diagnostic alias per EP-0122
app.command('inspect-provenance')(inspect_provenance_cmd)

# Shortcuts
app.command('read-notes', hidden=True)(note_read_cmd)
app.command('list-agents', hidden=True)(agent_list_cmd)


def main():
    app()


if __name__ == '__main__':
    main()
