import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import typer
import yaml
from rich import box
from rich.panel import Panel
from rich.table import Table

from tur import persona, session
from tur._helpers import yaml_safe_load
from tur.cli import wizards
from tur.cli.common import (
    console,
    get_memory_status_style,
    get_session_status_style,
    handle_cli_error,
    make_version_callback,
    require_human,
    run_scaffold_cli,
)
from tur.memory import (
    DEFAULT_ASSEMBLY_STAGES,
    DEFAULT_EMBEDDING_MODEL,
    MODEL_ALIASES,
    RECOMMENDED_MODELS,
    IntrospectionAssembly,
    MemoryManager,
    VectorEngine,
    is_model_compatible,
    load_persona_introspection_context,
    parse_compaction_config,
)
from tur.models import (
    CompactionConfig,
    IntrospectionStrategy,
    MemoryType,
    OntologyConfig,
    PersonaIndex,
    SessionNotes,
)
from tur.paths import (
    PERSONA_FILENAME,
    PERSONAS_FILENAME,
    get_global_tur_dir,
    resolve_backups_dir,
    resolve_models_dir,
    resolve_personas_base_dir,
    resolve_workspace_dir,
)
from tur.session import load_system_state, update_system_state

STYLE_BOLD_CYAN = 'bold cyan'
NO_PERSONAS_FOUND_MSG = '[yellow]No registered personas found. Run `tur-adm persona init` to bootstrap one.[/yellow]'
HELP_ADMIN_PERSONA_ARG = 'The name or UUID of the persona. If omitted, uses default.'

app = typer.Typer(
    help='Tur: Administrative persona management CLI.',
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
        callback=make_version_callback('tur-adm'),
        is_eager=True,
    ),
) -> None:
    """Tur: Administrative persona management CLI."""


persona_app = typer.Typer(help='Manage persona configurations and identities.')
memory_app = typer.Typer(help='Query, inspect, and manage memories in the ledger.')
session_app = typer.Typer(help='Start, end, inspect, and prune session state and notes.')
message_app = typer.Typer(help='Inspect inter-agent messages and Lamport Vector Clocks.')
model_app = typer.Typer(help='Manage ONNX embedding models and tokenizers.')
contract_app = typer.Typer(help='Inspect and validate cognitive skill contracts.')
backups_app = typer.Typer(help='List and prune pre-migration storage snapshots.')
signal_app = typer.Typer(help='Manage EP-0123 reactive signal delivery subscriptions.')

app.add_typer(persona_app, name='persona')
app.add_typer(memory_app, name='memory')
app.add_typer(session_app, name='session')
app.add_typer(message_app, name='message')
app.add_typer(signal_app, name='signal')
app.add_typer(model_app, name='model')
app.add_typer(contract_app, name='contract')
app.add_typer(backups_app, name='backups')



# -----------------------------------------------------------------------------
# ARCHIVE EXTRACTION SECURITY HELPERS (CWE-22 / Tar Slip Prevention)
# -----------------------------------------------------------------------------


def is_within_directory(directory: Path, target: Path) -> bool:
    """Verify that target is strictly contained within directory."""
    try:
        target.resolve().relative_to(directory.resolve())
    except ValueError:
        return False
    else:
        return True


def safe_extract(tar: tarfile.TarFile, path: Path) -> None:
    """
    Safely extract tar archive members preventing Arbitrary File Write (Tar Slip / CWE-22).
    Validates against symlinks, hardlinks, path traversal, and uses PEP 706 data filters.
    """
    resolved_path = path.resolve()
    safe_members = []
    for member in tar.getmembers():
        if member.issym() or member.islnk():
            raise PermissionError(
                f"Archive contains a symlink or hardlink which is not allowed for security reasons: '{member.name}'"
            )
        try:
            member_path = (resolved_path / member.name).resolve()
        except Exception as e:
            raise PermissionError(f"Path traversal detected or invalid path: '{member.name}'") from e

        if not is_within_directory(resolved_path, member_path):
            raise PermissionError(f"Archive contains a path traversal entry and cannot be trusted: '{member.name}'")

        safe_members.append(member)

    if hasattr(tarfile, 'data_filter'):
        tar.extractall(path=resolved_path, members=safe_members, filter='data')
    else:
        tar.extractall(path=resolved_path, members=safe_members)


# -----------------------------------------------------------------------------
# PERSONA COMMANDS GROUP
# -----------------------------------------------------------------------------


@persona_app.command('init')
@require_human
def persona_init(
    commit: list[str] | None = typer.Option(
        None,
        '--commit',
        help='Structured JSON payload(s), file path(s), or glob(s) conforming to PersonaForgeOutput.',
    ),
    skill: str | None = typer.Option(
        None,
        '--skill',
        help='Custom external command or skill script to execute for interactive persona generation.',
    ),
) -> None:
    """Bootstrap a new persona via interactive prompts or commit a PersonaForgeOutput contract."""
    from tur._helpers import parse_multi_json_payloads
    from tur.contracts.executor import apply_forge_output, execute_external_skill_command
    from tur.contracts.forge import PersonaForgeInput, PersonaForgeOutput

    if commit:
        payloads = parse_multi_json_payloads(commit)
        if not payloads:
            console.print('[red]Error: Empty or unparseable --commit payload.[/red]')
            raise typer.Exit(code=1)
        for p in payloads:
            forge_output = PersonaForgeOutput.model_validate(p)
            pid, pname = apply_forge_output(forge_output)
            console.print(
                f"[bold green]Persona '{pname}' ({pid})"
                f" successfully created via PersonaForgeOutput contract.[/bold green]"
            )
        return

    if skill:
        ws = resolve_workspace_dir() or Path.cwd()
        forge_input = PersonaForgeInput(
            project_name=ws.name,
            project_root=str(ws),
            target_harnesses=['claude-code', 'antigravity', 'pycharm'],
        )
        try:
            raw_output = execute_external_skill_command(skill, forge_input)
            forge_output = PersonaForgeOutput.model_validate(json.loads(raw_output))
            pid, pname = apply_forge_output(forge_output)
            console.print(
                f"[bold green]Persona '{pname}' ({pid}) successfully created via skill '{skill}'.[/bold green]"
            )
        except Exception as e:
            handle_cli_error(e, f"Error executing persona forge skill '{skill}'")
        else:
            return

    wizards.init_wizard()


@persona_app.command('list')
@require_human
def persona_list() -> None:
    """List all globally and locally registered personas in the registry."""
    try:
        base_dir = resolve_personas_base_dir()
        index_path = base_dir / PERSONAS_FILENAME
        if not index_path.exists():
            console.print(NO_PERSONAS_FOUND_MSG)
            return
        with open(index_path, encoding='utf-8') as f:
            index_data: dict = yaml_safe_load(f) or {'personas': []}
        index = PersonaIndex(**index_data)

        table = Table(title='Persona Registry', box=box.SIMPLE)
        table.add_column('UUID', style='dim', no_wrap=True)
        table.add_column('Name', style='cyan bold')
        table.add_column('Version', style='magenta')

        for p in index.personas:
            table.add_row(str(p.id), p.name, p.version)
        console.print(table)
    except Exception as e:
        console.print(f'[red]Error listing personas: {e}[/red]')
        raise typer.Exit(code=1)


@persona_app.command('view')
@require_human
def persona_view(
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona to view. If omitted, prompts with a persona selector.'
    ),
) -> None:
    """View the detailed DNA/configuration of a specific persona."""
    try:
        if not identifier:
            base_dir = resolve_personas_base_dir()
            index_path = base_dir / PERSONAS_FILENAME
            if not index_path.exists():
                console.print(NO_PERSONAS_FOUND_MSG)
                return
            with open(index_path, encoding='utf-8') as f:
                index_data: dict[str, Any] = yaml_safe_load(f) or {'personas': []}
            index = PersonaIndex(**index_data)
            if not index.personas:
                console.print(NO_PERSONAS_FOUND_MSG)
                return
            identifier = wizards.select_persona_wizard(index)
            if not identifier:
                console.print('[yellow]View cancelled.[/yellow]')
                return

        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        constitution_md = persona_dir / 'CONSTITUTION.md'
        persona_yaml = persona_dir / PERSONA_FILENAME
        if constitution_md.exists():
            pdata: dict[str, Any] = persona.parse_constitution_markdown(constitution_md.read_text(encoding='utf-8'))
        elif persona_yaml.exists():
            with open(persona_yaml, encoding='utf-8') as f:
                pdata = yaml_safe_load(f) or {}
        else:
            console.print(f"[red]Error: CONSTITUTION.md / persona.yaml not found for '{active_id}'[/red]")
            return

        table = Table(box=box.SIMPLE, show_header=False)
        table.add_column('Key', style=STYLE_BOLD_CYAN)
        table.add_column('Value')

        table.add_row('Name', pdata.get('name', active_id))
        table.add_row('Version', pdata.get('version', 'unknown'))
        table.add_row('Description', pdata.get('description', '-'))

        compaction_cfg = parse_compaction_config(pdata.get('compaction'))
        introspection_summary = compaction_cfg.strategy.value
        if compaction_cfg.stages:
            introspection_summary += f' (stages: {", ".join(compaction_cfg.stages)})'
        elif compaction_cfg.subagents:
            introspection_summary += f' ({len(compaction_cfg.subagents)} custom subagents)'
        elif compaction_cfg.steps:
            introspection_summary += f' ({len(compaction_cfg.steps)} chain steps)'
        table.add_row('Introspection', introspection_summary)

        principles = pdata.get('principles', [])
        if principles:
            principles_table = Table(box=box.MINIMAL, show_header=False)
            principles_table.add_column('Principle')
            for pr in principles:
                principles_table.add_row(f'- {pr}')
            table.add_row('Principles', principles_table)
        else:
            table.add_row('Principles', 'none')

        directives = pdata.get('directives', [])
        if directives:
            directives_table = Table(box=box.MINIMAL, show_header=False)
            directives_table.add_column('Directive')
            for dr in directives:
                directives_table.add_row(f'- {dr}')
            table.add_row('Directives', directives_table)
        else:
            table.add_row('Directives', 'none')

        console.print(Panel(table, title=f'[bold]Persona DNA: {active_id}[/bold]', border_style='cyan'))
    except Exception as e:
        console.print(f'[red]Error viewing persona: {e}[/red]')
        raise typer.Exit(code=1)


def _persist_persona_compaction(persona_dir: Path, compaction_cfg: CompactionConfig | None) -> Path:
    """Persist updated compaction config to CONSTITUTION.md (preferred) and sync legacy persona.yaml if present."""
    constitution_path = persona_dir / 'CONSTITUTION.md'
    persona_yaml_path = persona_dir / PERSONA_FILENAME

    try:
        persona_obj = persona.load_persona(persona_dir)
    except Exception:
        persona_obj = None

    saved_path = constitution_path
    if persona_obj is not None and (constitution_path.exists() or not persona_yaml_path.exists()):
        updated_persona = persona_obj.model_copy(update={'compaction': compaction_cfg})
        saved_path = persona.save_constitution(persona_dir, updated_persona)
    elif constitution_path.exists():
        raw_data = persona.parse_constitution_markdown(constitution_path.read_text(encoding='utf-8'))
        if compaction_cfg is None:
            raw_data.pop('compaction', None)
        else:
            raw_data['compaction'] = compaction_cfg.to_yaml_dict()
        updated_persona = persona.Persona(**raw_data)
        saved_path = persona.save_constitution(persona_dir, updated_persona)

    if persona_yaml_path.exists():
        with open(persona_yaml_path, encoding='utf-8') as f:
            pdata: dict[str, Any] = yaml_safe_load(f) or {}
        if compaction_cfg is None:
            pdata.pop('compaction', None)
        else:
            pdata['compaction'] = compaction_cfg.to_yaml_dict()
        with open(persona_yaml_path, 'w', encoding='utf-8') as f:
            yaml.dump(pdata, f, sort_keys=False)
        if not constitution_path.exists():
            saved_path = persona_yaml_path

    return saved_path


def _render_introspection_config_panel(label: str, cfg: CompactionConfig) -> None:
    table = Table(box=box.SIMPLE, show_header=False)
    table.add_column('Key', style=STYLE_BOLD_CYAN)
    table.add_column('Value')
    table.add_row('Strategy', cfg.strategy.value)
    table.add_row('Prompt', cfg.prompt or '(default)')
    table.add_row(
        'Reflection Criteria',
        '\n'.join(f'- {c}' for c in cfg.reflection_criteria) if cfg.reflection_criteria else '(none)',
    )
    if cfg.stages:
        table.add_row('Assembly Stages', ', '.join(cfg.stages))
    elif cfg.subagents:
        table.add_row('Assembly Subagents', ', '.join(sa.get('name') or sa.get('class', '?') for sa in cfg.subagents))
    else:
        table.add_row('Assembly Stages', f'default ({len(DEFAULT_ASSEMBLY_STAGES)} built-in stages)')
    if cfg.steps:
        table.add_row('Chain Steps', ', '.join(step.name for step in cfg.steps))
    if cfg.ontology.custom_edge_types:
        table.add_row('Custom Edge Types', ', '.join(cfg.ontology.custom_edge_types))
    if cfg.ontology.custom_node_types:
        table.add_row('Custom Node Types', ', '.join(cfg.ontology.custom_node_types))
    console.print(Panel(table, title=f'[bold]Persona Introspection: {label}[/bold]', border_style='cyan'))


@persona_app.command('introspection')
@require_human
def persona_introspection(
    identifier: Annotated[str | None, typer.Argument(help=HELP_ADMIN_PERSONA_ARG)] = None,
    strategy: Annotated[
        str | None,
        typer.Option('--strategy', help='Set introspection strategy: monolithic, chain, or assembly.'),
    ] = None,
    stages: Annotated[
        list[str] | None,
        typer.Option('--stage', help='Opt-in built-in assembly stage name (repeatable).'),
    ] = None,
    prompt: Annotated[
        str | None,
        typer.Option('--prompt', help='Custom persona-owned introspection instructions.'),
    ] = None,
    criteria: Annotated[
        list[str] | None,
        typer.Option('--criterion', help='Persona reflection criterion (repeatable).'),
    ] = None,
    custom_edge_types: Annotated[
        list[str] | None,
        typer.Option('--custom-edge-type', help='Custom snake_case ontology edge type (repeatable).'),
    ] = None,
    custom_node_types: Annotated[
        list[str] | None,
        typer.Option('--custom-node-type', help='Custom ontology node type (repeatable).'),
    ] = None,
    reset: Annotated[
        bool,
        typer.Option('--reset', help='Clear custom introspection config and restore defaults.'),
    ] = False,
) -> None:
    """Inspect or configure a persona's L2 introspection strategy, stages, prompts, and ontology extensions."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        persona_obj, current_cfg = load_persona_introspection_context(persona_dir)
        label = persona_obj.name if persona_obj is not None else active_id

        has_updates = any(
            x is not None for x in (strategy, stages, prompt, criteria, custom_edge_types, custom_node_types)
        )
        if not reset and not has_updates:
            _render_introspection_config_panel(label, current_cfg)
            console.print(f'[dim]Built-in stages: {", ".join(DEFAULT_ASSEMBLY_STAGES)}[/dim]')
            return

        if reset:
            saved_path = _persist_persona_compaction(persona_dir, None)
            console.print(f"[green]Reset introspection configuration for '{label}' ({saved_path.name}).[/green]")
            _render_introspection_config_panel(label, CompactionConfig())
            return

        new_strategy = current_cfg.strategy
        if strategy is not None:
            try:
                new_strategy = IntrospectionStrategy(strategy.strip().lower())
            except ValueError as exc:
                valid = ', '.join(s.value for s in IntrospectionStrategy)
                raise ValueError(f"Invalid strategy '{strategy}'. Expected one of: {valid}.") from exc

        resolved_edge_types = (
            list(custom_edge_types)
            if custom_edge_types is not None
            else list(current_cfg.ontology.custom_edge_types)
        )
        resolved_node_types = (
            list(custom_node_types)
            if custom_node_types is not None
            else list(current_cfg.ontology.custom_node_types)
        )
        new_ontology = OntologyConfig(
            custom_edge_types=resolved_edge_types,
            custom_node_types=resolved_node_types,
        )
        new_cfg = CompactionConfig(
            strategy=new_strategy,
            prompt=prompt if prompt is not None else current_cfg.prompt,
            reflection_criteria=list(criteria) if criteria is not None else list(current_cfg.reflection_criteria),
            steps=list(current_cfg.steps),
            stages=list(stages) if stages is not None else list(current_cfg.stages),
            subagents=[] if stages is not None else list(current_cfg.subagents),
            ontology=new_ontology,
        )

        # Validate pipeline construction before persisting
        IntrospectionAssembly(new_cfg)

        saved_path = _persist_persona_compaction(persona_dir, new_cfg)
        console.print(
            f"[green]Updated introspection configuration for '{label}' ({saved_path.name}).[/green]"
        )
        _render_introspection_config_panel(label, new_cfg)
    except Exception as e:
        handle_cli_error(e, 'Error configuring persona introspection')


@persona_app.command('get')
@require_human
def persona_get() -> None:
    """Get the active persona configured for this workspace in .tur/state.yaml."""
    try:
        state_obj = load_system_state()
        active_uuid = str(state_obj.active_persona_id) if state_obj.active_persona_id else None

        if not active_uuid:
            console.print('[yellow]No active persona configured for this workspace (.tur/state.yaml).[/yellow]')
            console.print('Run `tur-adm persona set` to select one.')
            return

        base_dir = resolve_personas_base_dir()
        index_path = base_dir / PERSONAS_FILENAME
        persona_name = active_uuid
        version = 'unknown'
        if index_path.exists():
            with open(index_path, encoding='utf-8') as f:
                index_data: dict[str, Any] = yaml_safe_load(f) or {'personas': []}
            index = PersonaIndex(**index_data)
            matched = next((p for p in index.personas if str(p.id) == active_uuid), None)
            if matched:
                persona_name = matched.name
                version = matched.version

        ws = resolve_workspace_dir() or Path.cwd()
        state_path = ws / '.tur' / 'state.yaml'
        console.print(f'[bold green]Active Persona:[/bold green] {persona_name} (v{version}) [{active_uuid}]')
        console.print(f'[dim]Source: {state_path}[/dim]')
    except Exception as e:
        handle_cli_error(e, 'Error getting active persona')


@persona_app.command('set')
@require_human
def persona_set(
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona to set. If omitted, prompts with a persona selector.'
    ),
) -> None:
    """Set the active persona for this workspace in .tur/state.yaml."""
    try:
        base_dir = resolve_personas_base_dir()
        index_path = base_dir / PERSONAS_FILENAME
        if not index_path.exists():
            console.print('[red]No personas found. Please run `tur-adm persona init` to create one.[/red]')
            raise ValueError('No personas found. Please run `tur-adm persona init` to create one.')  # noqa: TRY301
        with open(index_path, encoding='utf-8') as f:
            index_data = yaml_safe_load(f)
        index = PersonaIndex(**index_data)
        if not index.personas:
            console.print('[red]No personas available to select. Please run `tur-adm persona init`.[/red]')
            raise ValueError('No personas available to select. Please run `tur-adm persona init`.')  # noqa: TRY301

        selected_id = persona.get_active_persona_id(identifier) if identifier else wizards.select_persona_wizard(index)

        if selected_id:
            matched = next((p for p in index.personas if str(p.id) == selected_id), None)
            persona_name = matched.name if matched else selected_id

            update_system_state(active_persona_id=selected_id)

            console.print(f"[green]Active workspace persona set to: '{persona_name}' ({selected_id})[/green]")
        else:
            console.print('[yellow]Action cancelled.[/yellow]')
    except Exception as e:
        handle_cli_error(e, 'Error setting persona')


def _collect_export_memory_dirs(memory_manager: MemoryManager) -> list[tuple[Path, str]]:
    """Builds the list of candidate memory directories and archive prefixes for export."""
    search_dirs: list[tuple[Path, str]] = []
    if memory_manager.global_dir:
        search_dirs.append((memory_manager.global_dir, 'memories/active'))
        if memory_manager.global_archive_dir:
            search_dirs.append((memory_manager.global_archive_dir, 'memories/archive'))
        if memory_manager.global_subsumed_dir:
            search_dirs.append((memory_manager.global_subsumed_dir, 'memories/subsumed'))
        search_dirs.append((memory_manager.global_dir.parent, 'memories'))

    if memory_manager.local_dir:
        search_dirs.append((memory_manager.local_dir, 'memories/active'))
        if memory_manager.local_archive_dir:
            search_dirs.append((memory_manager.local_archive_dir, 'memories/archive'))
        if memory_manager.local_subsumed_dir:
            search_dirs.append((memory_manager.local_subsumed_dir, 'memories/subsumed'))
        search_dirs.append((memory_manager.local_dir.parent, 'memories'))
    return search_dirs


@persona_app.command('export')
@require_human
def persona_export(
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona to export. If omitted, prompts with a persona selector.'
    ),
    output: Path | None = typer.Option(
        None,
        '--output',
        '-o',
        help='The target filepath for the export archive (e.g., ariel.tur). Defaults to <persona_name>.tur.',
    ),
) -> None:
    """Package a global persona's core config and universal memories into a portable .tur archive."""
    try:
        if not identifier:
            base_dir = resolve_personas_base_dir()
            index_path = base_dir / PERSONAS_FILENAME
            if not index_path.exists():
                console.print(NO_PERSONAS_FOUND_MSG)
                return
            with open(index_path, encoding='utf-8') as f:
                index_data: dict[str, Any] = yaml_safe_load(f) or {'personas': []}
            index = PersonaIndex(**index_data)
            if not index.personas:
                console.print(NO_PERSONAS_FOUND_MSG)
                return
            identifier = wizards.select_persona_wizard(index)
            if not identifier:
                console.print('[yellow]Export cancelled.[/yellow]')
                return

        persona_dir = persona.get_persona_path(identifier)
        persona_uuid = persona_dir.name

        if output is None:
            persona_yaml_path = persona_dir / PERSONA_FILENAME
            target_name = persona_uuid
            if persona_yaml_path.exists():
                with contextlib.suppress(Exception), open(persona_yaml_path, encoding='utf-8') as f:
                    target_name = (yaml_safe_load(f) or {}).get('name', persona_uuid).lower()
            output = Path(f'{target_name}.tur')

        output_path = output.resolve()

        with tarfile.open(output_path, 'w:gz') as tar:
            # Add persona.yaml, injecting the index entry UUID
            persona_yaml_path = persona_dir / PERSONA_FILENAME
            if not persona_yaml_path.exists():
                raise FileNotFoundError(f"persona.yaml not found in '{persona_dir}'")  # noqa: TRY301

            with open(persona_yaml_path, encoding='utf-8') as f:
                persona_data: dict = yaml_safe_load(f) or {}

            persona_data['id'] = str(persona_uuid)
            yaml_str = yaml.dump(persona_data, sort_keys=False)
            if not isinstance(yaml_str, str):
                raise TypeError('Persona data cannot be deserilized')  # noqa: TRY301
            yaml_bytes = yaml_str.encode('utf-8')
            info = tarfile.TarInfo(name=PERSONA_FILENAME)
            info.size = len(yaml_bytes)
            tar.addfile(info, io.BytesIO(yaml_bytes))

            # Add only universal/user/persona scoped memories. Exclude incarnation memories, sessions, and notes.
            from tur.models import MemoryScope

            memory_manager = MemoryManager(base_dir=persona_dir)
            search_dirs = _collect_export_memory_dirs(memory_manager)

            seen_memories = set()
            for directory, arc_prefix in search_dirs:
                if not directory.exists():
                    continue
                for file_path in list(directory.glob('*.md')) + list(directory.glob('*.yaml')):
                    if not file_path.is_file():
                        continue
                    parent_name = file_path.parent.name
                    is_legacy = parent_name == 'memories' and file_path.suffix == '.yaml'
                    if parent_name not in ['active', 'archive', 'subsumed'] and not is_legacy:
                        continue

                    mem = memory_manager._load_file(file_path)
                    # _load_file may return None for invalid/unsupported files; guard before attribute access
                    if mem is None:
                        continue

                    in_scope = mem.scope in (MemoryScope.UNIVERSAL, MemoryScope.USER, MemoryScope.PERSONA)
                    if in_scope and mem.id not in seen_memories:
                        seen_memories.add(mem.id)
                        arcname = f'{arc_prefix}/{file_path.name}'
                        tar.add(file_path, arcname=arcname)

        console.print(f"[green]Persona '{identifier}' successfully exported to '{output_path}'[/green]")
    except Exception as e:
        console.print(f'[red]Error exporting persona: {e}[/red]')
        raise typer.Exit(code=1) from e


@persona_app.command('import')
@require_human
def persona_import(
    archive_path: Path = typer.Argument(..., help='The filepath to the .tur archive to import'),
    set_active: bool = typer.Option(
        False,
        '--set-active',
        '--set-default',
        help='Set the imported persona as the active default in state.yaml.',
    ),
    force: bool = typer.Option(
        False,
        '--force',
        '-f',
        help='Force overwrite of an existing persona with the same UUID.',
    ),
) -> None:
    """Unpack a .tur archive and register the global persona on this machine."""
    try:
        from tur.models import PersonaIndexEntry, SystemState

        archive_path = archive_path.resolve()
        if not archive_path.exists():
            raise FileNotFoundError(f'Archive file not found: {archive_path}')  # noqa: TRY301

        # 1. Inspect archive in temp directory
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            with tarfile.open(archive_path, 'r:gz') as tar:
                safe_extract(tar, tmp_path)

            persona_yaml = tmp_path / PERSONA_FILENAME
            if not persona_yaml.exists():
                raise ValueError('Invalid archive: persona.yaml is missing.')  # noqa: TRY301

            with open(persona_yaml, encoding='utf-8') as f:
                persona_data = yaml_safe_load(f)

            if not persona_data or not isinstance(persona_data, dict):
                raise ValueError('Invalid archive: persona.yaml is empty or invalid.')  # noqa: TRY301

            persona_id = persona_data.get('id')
            persona_name = persona_data.get('name', 'Unnamed Import')
            persona_version = persona_data.get('version', '1.0.0')

            if not persona_id:
                raise ValueError(  # noqa: TRY301
                    "Registry Failure: Exported archive is missing its canonical 'id' identity parameter."
                )

            # Validate that the ID is a valid UUID
            try:
                UUID(persona_id)
            except ValueError as e:
                raise ValueError(f"Registry Failure: Imported ID '{persona_id}' is not a valid UUID.") from e

            # 2. Reconstruct the global home
            global_home = Path.home() / '.tur'
            if not (global_home / PERSONAS_FILENAME).exists():
                global_home.mkdir(parents=True, exist_ok=True)
                with open(global_home / PERSONAS_FILENAME, 'w', encoding='utf-8') as f:
                    yaml.dump({'personas': []}, f)
                console.print(
                    '[yellow]Warning: ~/.tur/personas.yaml not found — initialized a new global registry.[/yellow]'
                )

            dest_dir = global_home / 'personas' / str(persona_id)

            # Check index
            index_path = global_home / PERSONAS_FILENAME
            with open(index_path, encoding='utf-8') as f:
                index_data: dict = yaml_safe_load(f) or {'personas': []}
            index = PersonaIndex(**index_data)

            exists_on_disk = dest_dir.exists()
            exists_in_index = any(str(p.id) == str(persona_id) for p in index.personas)

            if exists_on_disk or exists_in_index:
                if not force:
                    raise ValueError(  # noqa: TRY301
                        f"Registry Failure: Persona '{persona_id}' already exists. Use --force to overwrite."
                    )
                else:
                    if exists_on_disk:
                        if dest_dir.is_dir():
                            shutil.rmtree(dest_dir)
                        else:
                            dest_dir.unlink()

            dest_dir.mkdir(parents=True, exist_ok=True)

            # Copy extracted files
            shutil.copytree(tmp_path, dest_dir, dirs_exist_ok=True)

            # 3. Register/update in master index
            existing_idx = None
            for idx, p in enumerate(index.personas):
                if str(p.id) == str(persona_id):
                    existing_idx = idx
                    break

            entry = PersonaIndexEntry(id=UUID(persona_id), name=persona_name, version=persona_version)

            if existing_idx is not None:
                index.personas[existing_idx] = entry
            else:
                index.personas.append(entry)

            with open(index_path, 'w', encoding='utf-8') as f:
                yaml.dump(index.model_dump(mode='json'), f, sort_keys=False)

            # 4. Optionally set active default in .tur/state.yaml
            if set_active:
                update_system_state(active_persona_id=persona_id, reset_session=True)
                console.print(f"[green]Set active persona default to: '{persona_name}' ({persona_id})[/green]")

        console.print(
            f"[green]Persona '{persona_name}' ({persona_id}) successfully imported from '{archive_path}'[/green]"
        )
    except Exception as e:
        handle_cli_error(e, 'Error importing persona')


# -----------------------------------------------------------------------------
# EP-0138: Principle Crystallization Commands
# -----------------------------------------------------------------------------


@persona_app.command('pending-principles')
@require_human
def persona_pending_principles(
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona. If omitted, uses the default.'
    ),
) -> None:
    """List Core Memories staged as Constitutional Principles awaiting ratification."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        all_mems = memory_manager.load_all()

        pending = [
            m
            for m in all_mems
            if getattr(m, 'status', None) == 'pending_approval'
            and getattr(m, 'elevation_level', 0) >= 4
        ]

        if not pending:
            console.print(f"[yellow]No pending principles for persona '{active_id}'.[/yellow]")
            return

        table = Table(title=f'Pending Principles ({active_id})', show_lines=True)
        table.add_column('ID', style='dim')
        table.add_column('Name', style='cyan')
        table.add_column('Weight', style='green')
        table.add_column('Justification', style='white')

        for m in pending:
            table.add_row(
                str(m.id),
                m.derived_principle or '(unnamed)',
                f'{getattr(m, "falsification_resistance_score", 0.0):.1f}',
                (m.ethical_covenant or '-')[:60],
            )

        console.print(table)
        console.print()
        console.print(
            'To ratify a principle into the persona constitution, run:'
        )
        console.print('  [bold]tur-adm persona approve-principle <id>[/bold]')
    except Exception as e:
        handle_cli_error(e, 'Error listing pending principles')


@persona_app.command('approve-principle')
@require_human
def persona_approve_principle(
    memory_id: str = typer.Argument(
        ..., help='The ID (hash) of the staged Core Memory principle to ratify.'
    ),
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona. If omitted, uses the default.'
    ),
) -> None:
    """Ratify a staged Core Memory as a Constitutional Principle into CONSTITUTION.md.

    Requires sovereign human approval (Golem Protocol boundary).
    """
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)

        all_mems = memory_manager.load_all()
        matching_mem = next(
            (
                m
                for m in all_mems
                if m.id.startswith(memory_id)
                and getattr(m, 'elevation_level', 0) >= 4
                and getattr(m, 'status', None) == 'pending_approval'
            ),
            None,
        )

        if not matching_mem:
            console.print(
                f"[red]Error: No staged principle found matching ID '{memory_id}'[/red]"
            )
            raise typer.Exit(code=1)  # noqa: TRY301

        # Read the current CONSTITUTION.md
        constitution_md = persona_dir / 'CONSTITUTION.md'
        persona_yaml = persona_dir / 'persona.yaml'

        if constitution_md.exists():
            constitution_text = constitution_md.read_text(encoding='utf-8')
            pdata = persona.parse_constitution_markdown(constitution_text)
            format_type = 'markdown'
        elif persona_yaml.exists():
            with open(persona_yaml, encoding='utf-8') as f:
                pdata = yaml_safe_load(f) or {}
            format_type = 'yaml'
        else:
            console.print(
                f"[red]Error: No CONSTITUTION.md or persona.yaml found for '{active_id}'[/red]"
            )
            raise typer.Exit(code=1)  # noqa: TRY301

        # Add the new principle
        new_principle = {
            'name': matching_mem.derived_principle or matching_mem.content[:80],
            'avatar': 'epistemic_elevation',
            'role': 'guardian',
            'constraints': [matching_mem.ethical_covenant or ''],
            'weight': 1.0,
        }

        existing_principles = pdata.get('principles', [])
        if not isinstance(existing_principles, list):
            existing_principles = []

        # Check for duplicate
        existing_names = [p.get('name', '') for p in existing_principles if isinstance(p, dict)]
        if new_principle['name'] in existing_names:
            console.print(
                f"[yellow]Principle '{new_principle['name']}' already exists in the constitution.[/yellow]"
            )
            raise typer.Exit(code=0)  # noqa: TRY301

        existing_principles.append(new_principle)
        pdata['principles'] = existing_principles

        # Write back
        if format_type == 'markdown':
            # Reconstruct the markdown with the new principle
            # Simple approach: append principles as a section
            lines = constitution_text.split('\n')
            new_lines = []
            for line in lines:
                new_lines.append(line)

            # Simple approach: append principles as a section
            new_lines.append('')
            new_lines.append('## Principles')
            for p in existing_principles:
                new_lines.append(f'- {p.get("name", "")}')
                if p.get('avatar'):
                    new_lines.append(f'  - avatar: {p["avatar"]}')
                if p.get('role'):
                    new_lines.append(f'  - role: {p["role"]}')
                if p.get('constraints'):
                    for c in p['constraints']:
                        new_lines.append(f'  - constraint: {c}')
                if p.get('weight'):
                    new_lines.append(f'  - weight: {p["weight"]}')

            constitution_md.write_text('\n'.join(new_lines), encoding='utf-8')
        else:
            with open(persona_yaml, 'w', encoding='utf-8') as f:
                yaml.dump(pdata, f, sort_keys=False, default_flow_style=False)

        # Mark the memory as active
        matching_mem.status = 'active'
        memory_manager.save(matching_mem)

        console.print(
            f"[green]Principle '{new_principle['name']}' ratified into the persona constitution.[/green]"
        )
        console.print(f'  Persona: {active_id}')
        console.print(f'  Source memory: {matching_mem.id[:8]}')
        console.print()
        console.print(
            'Constraint Dimensionality (Cp) will be recalculated on the next [bold]tur wake[/bold].'
        )
    except Exception as e:
        handle_cli_error(e, 'Error approving principle')


# -----------------------------------------------------------------------------
# MEMORY COMMANDS GROUP
# -----------------------------------------------------------------------------


@memory_app.command('list')
@require_human
def memory_list(
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
    include_archived: bool = typer.Option(False, '--include-archived', help='Include forgotten/archived memories.'),
    pending: bool = typer.Option(False, '--pending', help='Filter to only show memories pending approval.'),
) -> None:
    """Show all memories in the bank for a specific persona."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        mems = memory_manager.load_all(include_archived=include_archived)

        if pending:
            mems = [m for m in mems if getattr(m, 'status', None) == 'pending_approval']

        if not mems:
            if pending:
                console.print(f'No pending memories found for {active_id}.')
            else:
                console.print(f'The Memory Bank for {active_id} is empty.')
            return

        table = Table(title=f'Memory Bank ({active_id})', show_lines=True)
        table.add_column('ID', style='dim')
        table.add_column('Type', style='cyan')
        table.add_column('Source', style='green')
        table.add_column('Status', style='magenta')
        table.add_column('Content')

        for m in mems:
            content_snippet = (m.content[:80] + '..') if len(m.content) > 80 else m.content
            raw_status = getattr(m, 'status', None)
            is_redacted = getattr(m, 'redacted', False)
            status_display, row_style = get_memory_status_style(raw_status, redacted=is_redacted)
            table.add_row(str(m.id), m.type.value, m.scope.value, status_display, content_snippet, style=row_style)

        console.print(table)
    except Exception as e:
        handle_cli_error(e, 'Error listing memories')


@memory_app.command('approve')
@require_human
def memory_approve(
    memory_id: str = typer.Argument(..., help='The ID (hash) of the Core Memory to approve/activate.'),
    identifier: str | None = typer.Argument(
        None, help='The name or UUID of the persona. If omitted, uses the default.'
    ),
) -> None:
    """Activate/approve a pending Core Memory, making it an active constraint in the system prompt."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        matching_mem, already_active = memory_manager.approve_core_memory(memory_id)

        if already_active:
            console.print(f"[yellow]Core Memory '{matching_mem.id[:8]}' is already active.[/yellow]")
        else:
            console.print(f"[green]Core Memory '{matching_mem.id[:8]}' approved and activated successfully.[/green]")
    except FileNotFoundError as e:
        console.print(f'[red]Error: {e}[/red]')
        raise typer.Exit(code=1) from e
    except Exception as e:
        handle_cli_error(e)


@memory_app.command('view')
@require_human
def memory_view(
    memory_id: str = typer.Argument(..., help='The SHA-256 hash/ID of the memory to view.'),
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
) -> None:
    """View the detailed contents of a specific memory."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        mems = memory_manager.load_all(include_archived=True)
        matched = next((m for m in mems if str(m.id).startswith(memory_id)), None)
        if not matched:
            console.print(f"[red]Error: No memory found matching ID '{memory_id}'[/red]")
            return

        table = Table(box=box.SIMPLE, show_header=False)
        table.add_column('Key', style=STYLE_BOLD_CYAN)
        table.add_column('Value')

        table.add_row('ID (SHA-256)', str(matched.id))
        table.add_row('Type', matched.type.value)
        table.add_row('Scope', matched.scope.value)
        table.add_row('Timestamp', matched.timestamp.isoformat())
        tags_str = ', '.join(matched.tags)
        table.add_row('Tags', tags_str or 'none')
        table.add_row('Content', matched.content)
        if matched.source_session:
            table.add_row('Source Session', matched.source_session)
        if matched.redacted:
            table.add_row('Redacted', '[bold red]TRUE[/bold red]')
            if matched.redacted_at:
                table.add_row(
                    'Redacted At',
                    matched.redacted_at.isoformat()
                    if hasattr(matched.redacted_at, 'isoformat')
                    else str(matched.redacted_at),
                )
            if matched.redaction_reason:
                table.add_row('Redaction Reason', matched.redaction_reason)

        console.print(Panel(table, title='[bold]Memory Detail[/bold]', border_style='cyan'))
    except Exception as e:
        console.print(f'[red]Error viewing memory: {e}[/red]')
        raise typer.Exit(code=1)


@memory_app.command('forget')
@require_human
def memory_forget(
    memory_id: str = typer.Argument(..., help='The ID (hash) of the memory to forget.'),
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
) -> None:
    """Archive a memory by its ID for a specific persona."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        memory_manager.archive(memory_id)
        console.print(f'[green]Memory {memory_id} has been forgotten (archived).[/green]')
    except Exception as e:
        console.print(f'[red]Error: {e}[/red]')
        raise typer.Exit(code=1)


@memory_app.command('redact')
@require_human
def memory_redact(
    memory_id: str = typer.Argument(..., help='The ID (hash) or prefix of the memory to redact.'),
    reason: str = typer.Option(..., '--reason', '-r', help='The justification/reason for the redaction.'),
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
) -> None:
    """Tombstone and purge sensitive data from a memory while preserving graph integrity."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        memory_manager = MemoryManager(base_dir=persona_dir)
        redacted_path = memory_manager.redact(memory_id, reason=reason)
        console.print(
            f"[green]Memory '{memory_id}' successfully tombstoned and redacted at '{redacted_path.name}'[/green]"
        )
    except FileNotFoundError as e:
        console.print(f'[red]Error: {e}[/red]')
        raise typer.Exit(code=1) from e
    except Exception as e:
        handle_cli_error(e, 'Error redacting memory')


@memory_app.command('embed')
@require_human
def memory_embed(
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
    model: str = typer.Option(
        DEFAULT_EMBEDDING_MODEL,
        '--model',
        '-m',
        help='Target embedding model alias or name.',
    ),
    force: bool = typer.Option(
        False,
        '--force',
        '-f',
        help='Force re-embedding of memories even if already embedded with target model.',
    ),
    accelerate: bool = typer.Option(
        False,
        '--accelerate',
        help='Enable hardware acceleration (DirectML / CUDA) for batch embedding.',
    ),
    include_archived: bool = typer.Option(
        False,
        '--include-archived',
        help='Include archived memories in the embedding run.',
    ),
) -> None:
    """Idempotently embed or migrate all L1/L2 memories to the target model space."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)

        engine = VectorEngine(model_name=model, accelerate=accelerate)
        if not engine.is_onnx_available or not engine.is_tokenizers_available:
            console.print(
                '[yellow]Warning: ONNX Runtime or Tokenizers package not detected.[/yellow]\n'
                'To generate local dense semantic embeddings, please install:\n'
                '  [bold]pip install "tur[embeddings]"[/bold]\n'
                'or for DirectML hardware acceleration:\n'
                '  [bold]pip install onnxruntime-directml tokenizers numpy[/bold]'
            )
            raise typer.Exit(code=1)  # noqa: TRY301

        if not engine.model_path or not engine.model_path.exists():
            console.print(
                f"[yellow]Warning: Model assets for '{model}' not found locally.[/yellow]\n"
                f'Run `tur-adm model pull {model}` to download the model and tokenizer to ~/.tur/models/.'
            )
            raise typer.Exit(code=1)  # noqa: TRY301

        memory_manager = MemoryManager(base_dir=persona_dir)
        mems = memory_manager.load_all(include_archived=include_archived)

        skipped_mems = 0
        updated_mems = 0

        for m in mems:
            if (
                not force
                and m.embedding_vector is not None
                and m.embedding_model
                and is_model_compatible(m.embedding_model, engine.model_name)
            ):
                skipped_mems += 1
                continue

            try:
                vec = engine.embed_text(m.content)
                m.embedding_vector = vec
                m.embedding_model = engine.model_name
                memory_manager.save(m)
                updated_mems += 1
            except Exception as embed_err:
                console.print(f"[red]Failed to embed memory '{m.id[:8]}': {embed_err}[/red]")

        # L2 Knowledge Graph node migration
        kg_path = persona_dir / 'knowledge_graph.yaml'
        skipped_nodes = 0
        updated_nodes = 0

        if kg_path.exists():
            try:
                with open(kg_path, encoding='utf-8') as f:
                    kg_data = yaml_safe_load(f.read()) or {}
                nodes = kg_data.get('nodes', [])
                for node in nodes:
                    if (
                        not force
                        and node.get('embedding_vector') is not None
                        and node.get('embedding_model')
                        and is_model_compatible(node.get('embedding_model'), engine.model_name)
                    ):
                        skipped_nodes += 1
                        continue

                    text_parts = []
                    if node.get('title'):
                        text_parts.append(str(node['title']))
                    if node.get('content'):
                        text_parts.append(str(node['content']))
                    node_text = '\n'.join(text_parts).strip() or str(node.get('id', ''))

                    try:
                        node['embedding_vector'] = engine.embed_text(node_text)
                        node['embedding_model'] = engine.model_name
                        updated_nodes += 1
                    except Exception as node_err:
                        console.print(f"[red]Failed to embed node '{node.get('id')}': {node_err}[/red]")

                if updated_nodes > 0:
                    with open(kg_path, 'w', encoding='utf-8') as f:
                        yaml.dump(kg_data, f, sort_keys=False)
            except Exception as kg_err:
                console.print(f'[yellow]Warning: Could not update knowledge graph embeddings: {kg_err}[/yellow]')

        table = Table(title=f'Embedding Migration Summary ({active_id})', box=box.ROUNDED)
        table.add_column('Target Model', style='cyan bold')
        table.add_column('L1 Processed', style='green')
        table.add_column('L1 Skipped (Valid)', style='dim')
        table.add_column('L2 Processed', style='green')
        table.add_column('L2 Skipped (Valid)', style='dim')

        table.add_row(
            engine.model_name,
            str(updated_mems),
            str(skipped_mems),
            str(updated_nodes),
            str(skipped_nodes),
        )
        console.print(table)
        console.print(f"[green]Successfully synchronized embeddings for persona '{active_id}'.[/green]")
    except typer.Exit:
        raise
    except Exception as e:
        handle_cli_error(e, 'Error embedding memories')


# -----------------------------------------------------------------------------
# SESSION COMMANDS GROUP
# -----------------------------------------------------------------------------


@session_app.command('list')
@require_human
def session_list(
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
) -> None:
    """List all sessions in the index for a specific persona."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        index = session.load_session_index(persona_dir)

        if not index.sessions:
            console.print(f"No sessions found for persona '{active_id}'.")
            return

        table = Table(title=f'Session Index ({active_id})', box=box.SIMPLE)
        table.add_column('Session ID', style='cyan bold')
        table.add_column('Status', style='magenta')
        table.add_column('Consolidated')
        table.add_column('Created At')
        table.add_column('Updated At')

        for s in index.sessions:
            cons = s.consolidation
            cons_str = f'[green]yes ({len(cons.derived_memory_ids)})[/green]' if cons.consolidated else '[dim]no[/dim]'
            table.add_row(
                s.id,
                get_session_status_style(s.status),
                cons_str,
                s.created_at.strftime('%Y-%m-%d %H:%M:%S'),
                s.updated_at.strftime('%Y-%m-%d %H:%M:%S'),
            )
        console.print(table)
    except Exception as e:
        handle_cli_error(e, 'Error listing sessions')


@session_app.command('start')
@require_human
def start_session(
    session_id: str = typer.Argument(..., help='The ID of the session to start.'),
    identifier: str | None = typer.Argument(None, help='The name or UUID of the persona. If omitted, uses standard.'),
) -> None:
    """Create a new isolated session under the active persona."""
    try:
        res = session.start_session_logic(session_id, identifier=identifier)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error starting session: {e}[/red]')
        raise typer.Exit(code=1)


@session_app.command('end')
@require_human
def end_session(
    session_id: str = typer.Argument(..., help='The ID of the session to end.'),
    identifier: str | None = typer.Argument(None, help='The name or UUID of the persona. If omitted, uses standard.'),
) -> None:
    """Mark the session as ended."""
    try:
        res = session.end_session_logic(session_id, identifier=identifier)
        console.print(f'[green]{res}[/green]')
    except Exception as e:
        console.print(f'[red]Error ending session: {e}[/red]')
        raise typer.Exit(code=1)


@session_app.command('note')
@require_human
def session_note(
    note_index: int = typer.Argument(
        ...,
        help="The 1-indexed position of the note in the session's ledger to view.",
    ),
    session_id: str | None = typer.Option(None, help='The session ID. If omitted, uses active session.'),
    identifier: str | None = typer.Option(None, help=HELP_ADMIN_PERSONA_ARG),
) -> None:
    """View a specific note by its 1-indexed position in a session."""
    try:
        active_id = persona.get_active_persona_id(identifier)
        persona_dir = persona.get_persona_path(active_id)
        resolved_session_id = session_id or session.get_active_session_id()

        if not resolved_session_id:
            console.print('[red]Error: No active session found. Please specify --session-id.[/red]')
            return

        notes_yaml_path = session._resolve_session_notes_file(persona_dir, resolved_session_id)
        if not notes_yaml_path.exists():
            console.print(f"[red]Error: No notes file found for session '{resolved_session_id}'[/red]")
            return

        with open(notes_yaml_path, encoding='utf-8') as f:
            notes_data = yaml_safe_load(f)
        session_notes = SessionNotes(**notes_data)

        if note_index < 1 or note_index > len(session_notes.notes):
            console.print(f'[red]Error: Invalid note index. The session has {len(session_notes.notes)} notes.[/red]')
            return

        note_item = sorted(session_notes.notes, key=lambda n: session._to_naive_timestamp(n.timestamp))[note_index - 1]

        table = Table(box=box.SIMPLE, show_header=False)
        table.add_column('Key', style=STYLE_BOLD_CYAN)
        table.add_column('Value')

        table.add_row('Index', str(note_index))
        table.add_row('Timestamp', note_item.timestamp.isoformat())
        table.add_row('Content', note_item.content)

        console.print(
            Panel(
                table,
                title=f'[bold]Session {resolved_session_id} - Note #{note_index}[/bold]',
                border_style='cyan',
            )
        )
    except Exception as e:
        console.print(f'[red]Error viewing session note: {e}[/red]')
        raise typer.Exit(code=1)


@session_app.command('prune')
@require_human
def session_prune(
    identifier: str | None = typer.Argument(None, help=HELP_ADMIN_PERSONA_ARG),
    keep: int | None = typer.Option(
        None, '--keep', min=0, help='Retain the most recent N consolidated sessions in primary storage.'
    ),
    max_age_days: int | None = typer.Option(
        None, '--max-age-days', min=0, help='Prune consolidated sessions older than N days.'
    ),
    vacuum: bool = typer.Option(False, '--vacuum', help='Run SQLite VACUUM on remaining session databases.'),
    delete: bool = typer.Option(
        False, '--delete', help='Permanently delete pruned session YAML manifests and index entries.'
    ),
    dry_run: bool = typer.Option(False, '--dry-run', help='Preview prune actions without modifying state.'),
    yes: bool = typer.Option(False, '--yes', '-y', help='Skip interactive confirmation for --delete.'),
) -> None:
    """Archive or delete historical consolidated sessions and compact session SQLite databases."""
    if delete and not dry_run and not yes:
        confirmed = typer.confirm(
            'Permanently delete pruned session YAML manifests and index entries?',
            default=False,
        )
        if not confirmed:
            console.print('[yellow]Session prune aborted.[/yellow]')
            raise typer.Exit(code=1)

    try:
        summary = session.prune_sessions_logic(
            identifier=identifier,
            keep=keep,
            max_age_days=max_age_days,
            vacuum=vacuum,
            delete=delete,
            dry_run=dry_run,
        )
        prefix = '[DRY RUN] ' if dry_run else ''
        console.print(
            f"[bold cyan]{prefix}Session prune complete:[/bold cyan] "
            f"archived={len(summary['archived'])}, deleted={len(summary['deleted'])}, "
            f"dbs_unlinked={len(summary['dbs_unlinked'])}, dbs_vacuumed={len(summary['dbs_vacuumed'])}"
        )
    except Exception as e:
        handle_cli_error(e, 'Error pruning sessions')


# -----------------------------------------------------------------------------
# MESSAGE & SIGNAL INSPECTION COMMANDS GROUP
# -----------------------------------------------------------------------------


@message_app.command('inspect')
@require_human
def message_inspect(
    session_id: str | None = typer.Argument(None, help='The session ID (defaults to active session).'),
    json_mode: bool = typer.Option(False, '--json', '-j', help='Output raw JSON.'),
) -> None:
    """Inspect the inter-agent message queue and Lamport Vector Clocks."""
    try:
        resolved_sess_id = session_id or session.get_active_session_id()
        if not resolved_sess_id:
            console.print('[red]Error: No active session found. Please specify session_id.[/red]')
            raise typer.Exit(code=1)  # noqa: TRY301

        conn = session.get_db_connection(resolved_sess_id)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, sequence, timestamp, sender, recipient, type, content, vector_clock
            FROM signals
            ORDER BY sequence ASC
            """
        )
        rows = cursor.fetchall()
        conn.close()

        from tur.vector_clock import VectorClock

        messages = []
        for r in rows:
            d = dict(r)
            d['vector_clock'] = VectorClock(d.get('vector_clock'))
            messages.append(d)

        if json_mode:
            console.print(json.dumps(messages, indent=2))
            return

        if not messages:
            console.print(f"No messages found in session '{resolved_sess_id}'.")
            return

        table = Table(title=f'IASP Messages & Vector Clocks ({resolved_sess_id})', show_lines=True)
        table.add_column('Seq', style='dim', justify='right')
        table.add_column('Sender -> Recipient', style='cyan')
        table.add_column('Type', style='magenta')
        table.add_column('Vector Clock', style='green')
        table.add_column('Content')

        for msg in messages:
            v_clock_str = json.dumps(msg['vector_clock']) if msg['vector_clock'] else '{}'
            content_snippet = msg['content'][:80] + ('...' if len(msg['content']) > 80 else '')
            table.add_row(
                str(msg['sequence']),
                f'{msg["sender"]} -> {msg["recipient"]}',
                msg['type'],
                v_clock_str,
                content_snippet,
            )
        console.print(table)
    except Exception as e:
        console.print(f'[red]Error inspecting messages: {e}[/red]')
        raise typer.Exit(code=1)


def _resolve_target_stores(scope: str, global_only: bool, local_only: bool) -> list[tuple[str, Path]]:
    if global_only and local_only:
        raise ValueError('Cannot specify both --global and --local.')
    if global_only:
        target_scopes = ['global']
    elif local_only:
        target_scopes = ['local']
    elif scope in ['global', 'local']:
        target_scopes = [scope]
    else:
        target_scopes = ['global', 'local']

    stores: list[tuple[str, Path]] = []
    if 'global' in target_scopes:
        stores.append(('global', get_global_tur_dir()))
    if 'local' in target_scopes:
        ws = resolve_workspace_dir()
        if ws:
            stores.append(('local', ws / '.tur'))
        elif Path('.tur').exists():
            stores.append(('local', Path('.tur').resolve()))
    return stores


def _collect_hygiene_items(
    stores: list[tuple[str, Path]],
) -> tuple[list[tuple[str, Path]], list[tuple[str, Path]], list[Path]]:
    orphaned_dirs: list[tuple[str, Path]] = []
    dangling_files: list[tuple[str, Path]] = []
    retained_personas: list[Path] = []

    for store_label, base_dir in stores:
        if not base_dir.exists():
            continue

        index_file = base_dir / PERSONAS_FILENAME
        valid_ids: set[str] = set()
        if index_file.exists():
            with contextlib.suppress(Exception), open(index_file, encoding='utf-8') as f:
                data = yaml_safe_load(f)
                idx = PersonaIndex(**data)
                for p in idx.personas:
                    valid_ids.add(str(p.id))
                    valid_ids.add(p.name.lower())

        personas_dir = base_dir / 'personas'
        if personas_dir.exists():
            for p_dir in personas_dir.iterdir():
                if p_dir.is_dir():
                    if p_dir.name not in valid_ids and p_dir.name.lower() not in valid_ids:
                        orphaned_dirs.append((store_label, p_dir))
                    else:
                        retained_personas.append(p_dir)

        for tmp_file in base_dir.glob('**/*.tmp.*'):
            if tmp_file.is_file():
                dangling_files.append((store_label, tmp_file))

        from tur.migrations.runner import TRANSIENT_PREFIXES

        for entry in base_dir.iterdir():
            if entry.is_dir() and entry.name.startswith(TRANSIENT_PREFIXES):
                orphaned_dirs.append((store_label, entry))

    return orphaned_dirs, dangling_files, retained_personas


def _execute_hygiene_removals(orphaned_dirs: list[tuple[str, Path]], dangling_files: list[tuple[str, Path]]) -> None:
    from tur.migrations.runner import _rmtree_force

    for _, p in orphaned_dirs:
        if p.exists() and p.is_dir():
            _rmtree_force(p)
            console.print(f'[green]Removed orphaned directory:[/green] {p}')

    for _, p in dangling_files:
        if p.exists() and p.is_file():
            p.unlink(missing_ok=True)
            console.print(f'[green]Removed dangling temp file:[/green] {p}')


def _verify_retained_stores(retained_personas: list[Path]) -> int:
    console.print('\n[bold cyan]Running Merkle Integrity Verification on Retained Stores...[/bold cyan]')
    total_failures = 0
    with console.status('[bold cyan]Verifying cryptographic Merkle integrity...[/bold cyan]', spinner='dots'):
        for p_dir in retained_personas:
            mm = MemoryManager(base_dir=p_dir)
            failures = mm.verify_integrity()
            if failures:
                total_failures += len(failures)
                console.print(f"[red]Integrity check failed for persona '{p_dir.name}':[/red]")
                for f_path, reason in failures:
                    console.print(f'  [red]{f_path.name}:[/red] {reason}')
            else:
                console.print(f"[green]Persona '{p_dir.name}': 100% Merkle integrity verified.[/green]")
    return total_failures


@app.command('clean')
@require_human
def clean(
    dry_run: Annotated[
        bool, typer.Option('--dry-run', help='Display what would be cleaned without modifying files.')
    ] = False,
    scope: Annotated[str, typer.Option('--scope', help='Storage scope to clean: all, global, or local.')] = 'all',
    global_only: Annotated[bool, typer.Option('--global', help='Clean global storage only.')] = False,
    local_only: Annotated[bool, typer.Option('--local', help='Clean local storage only.')] = False,
    keep_snapshots: Annotated[
        int | None,
        typer.Option('--keep-snapshots', min=0, help='Prune old migration snapshots keeping the newest N per store.'),
    ] = None,
    yes: Annotated[bool, typer.Option('-y', '--yes', help='Bypass confirmation prompt.')] = False,
) -> None:
    """
    Storage bank hygiene: prune unindexed/orphaned persona directories, dangling staging/temp files,
    and optionally old migration snapshots.
    """
    from tur.migrations.runner import prune_snapshots

    try:
        stores = _resolve_target_stores(scope, global_only, local_only)
    except ValueError as e:
        handle_cli_error(e, 'Invalid cleanup scope')
        return
    orphaned_dirs, dangling_files, retained_personas = _collect_hygiene_items(stores)
    stale_snapshots: list[tuple[str, Path]] = []
    if keep_snapshots is not None:
        for s_lbl, store_dir in stores:
            b_dir = resolve_backups_dir(store_dir)
            for snap_path in prune_snapshots(b_dir, keep=keep_snapshots, dry_run=True):
                stale_snapshots.append((s_lbl, snap_path))

    table = Table(title='Storage Bank Hygiene Audit', box=box.ROUNDED)
    table.add_column('Scope', style='cyan')
    table.add_column('Type', style='yellow')
    table.add_column('Path', style='white')

    for s_lbl, p in orphaned_dirs:
        table.add_row(s_lbl, 'Orphaned/Staging Dir', str(p))
    for s_lbl, p in dangling_files:
        table.add_row(s_lbl, 'Dangling Temp File', str(p))
    for s_lbl, p in stale_snapshots:
        table.add_row(s_lbl, 'Old Migration Snapshot', str(p))

    if not orphaned_dirs and not dangling_files and not stale_snapshots:
        console.print('[bold green]Storage banks are clean. No orphaned or dangling artifacts found.[/bold green]')
    else:
        console.print(table)
        if dry_run:
            console.print(
                f'[bold cyan]Dry run completed.[/bold cyan] {len(orphaned_dirs)} orphaned dirs, '
                f'{len(dangling_files)} dangling files, {len(stale_snapshots)} old snapshots identified.'
            )
            return

        if not yes and not typer.confirm('Proceed with storage hygiene cleanup?'):
            console.print('Aborted.')
            return

        _execute_hygiene_removals(orphaned_dirs, dangling_files)
        if keep_snapshots is not None and stale_snapshots:
            for _s_lbl, store_dir in stores:
                removed = prune_snapshots(resolve_backups_dir(store_dir), keep=keep_snapshots, dry_run=False)
                for snap_path in removed:
                    console.print(f'[green]Pruned old snapshot:[/green] {snap_path}')
        console.print('[bold green]Hygiene cleanup completed.[/bold green]')

    failures = _verify_retained_stores(retained_personas)
    if failures > 0:
        console.print(f'[bold red]Verification completed with {failures} integrity failure(s).[/bold red]')
        raise typer.Exit(code=1)

    console.print('[bold green]All retained stores verified with 100% Merkle integrity.[/bold green]')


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


# -----------------------------------------------------------------------------
# MODEL COMMANDS GROUP
# -----------------------------------------------------------------------------


@model_app.command('list')
@require_human
def model_list() -> None:
    """List available recommended ONNX embedding models and local download status."""
    try:
        models_base = resolve_models_dir()
        table = Table(title='ONNX Embedding Models', box=box.ROUNDED)
        table.add_column('Alias', style='cyan bold')
        table.add_column('Canonical ID', style='bold')
        table.add_column('Dimensions', justify='right')
        table.add_column('Size (MB)', justify='right')
        table.add_column('HuggingFace Repo', style='dim')
        table.add_column('Status')

        for alias, info in RECOMMENDED_MODELS.items():
            model_id = info['id']
            cand_dir = models_base / model_id
            is_installed = cand_dir.exists() and (
                (cand_dir / 'model_quantized.onnx').exists() or (cand_dir / 'model.onnx').exists()
            )
            status_str = '[bold green]Installed[/bold green]' if is_installed else '[dim]Available[/dim]'
            table.add_row(
                alias,
                model_id,
                str(info['dim']),
                f'{info["size_mb"]:.1f}',
                info['repo'],
                status_str,
            )

        console.print(table)
    except Exception as e:
        handle_cli_error(e, 'Error listing models')


@model_app.command('status')
@require_human
def model_status() -> None:
    """Inspect local hardware acceleration providers, tokenizers, and active models."""
    try:
        engine = VectorEngine()
        models_base = resolve_models_dir()

        installed_models: list[str] = []
        if models_base.exists():
            for child in models_base.iterdir():
                if child.is_dir() and ((child / 'model_quantized.onnx').exists() or (child / 'model.onnx').exists()):
                    installed_models.append(child.name)

        table = Table(box=box.SIMPLE, show_header=False)
        table.add_column('Property', style='bold cyan')
        table.add_column('Value')

        tok_status = '[green]Yes[/green]' if engine.is_tokenizers_available else '[red]No[/red]'
        table.add_row('ONNX Runtime Available', '[green]Yes[/green]' if engine.is_onnx_available else '[red]No[/red]')
        table.add_row('Tokenizers Available', tok_status)

        providers_str = 'None'
        if engine.is_onnx_available:
            with contextlib.suppress(Exception):
                import onnxruntime as ort

                providers_str = ', '.join(ort.get_available_providers())
        table.add_row('Hardware Providers', providers_str)
        table.add_row('Default Model Name', engine.model_name)
        active_path_str = str(engine.model_path) if engine.model_path else '[yellow]None (not downloaded)[/yellow]'
        table.add_row('Active Model Path', active_path_str)
        table.add_row('Models Base Directory', str(models_base))
        table.add_row('Installed Models', ', '.join(installed_models) if installed_models else 'None')

        console.print(Panel(table, title='[bold]ONNX Embedding Subsystem Status[/bold]', border_style='cyan'))
    except Exception as e:
        handle_cli_error(e, 'Error checking model status')


@model_app.command('pull')
@require_human
def model_pull(
    model_alias: str = typer.Argument('minilm', help='Model alias (minilm, bge-small, e5-small) or HuggingFace repo.'),
    force: bool = typer.Option(False, '--force', '-f', help='Force re-download even if already present.'),
    target: Path | None = typer.Option(None, '--target', '-t', help='Custom destination directory.'),
) -> None:
    """Download ONNX quantized model and tokenizer files from HuggingFace."""
    import urllib.error
    import urllib.request

    try:
        alias_lower = model_alias.lower()
        if alias_lower in RECOMMENDED_MODELS:
            info = RECOMMENDED_MODELS[alias_lower]
            canonical_id = info['id']
            repo = info['repo']
            files = info['files']
        elif '/' in model_alias:
            repo = model_alias
            canonical_id = model_alias.split('/')[-1]
            files = ['onnx/model_quantized.onnx', 'tokenizer.json']
        else:
            matched = next((v for v in RECOMMENDED_MODELS.values() if v['id'].lower() == alias_lower), None)
            if matched:
                canonical_id = matched['id']
                repo = matched['repo']
                files = matched['files']
            else:
                rec_keys = ', '.join(RECOMMENDED_MODELS.keys())
                console.print(
                    f"[red]Error: Unknown model alias '{model_alias}'.[/red]\n"
                    f'Choose from: {rec_keys} or specify a full HuggingFace repo (e.g. Xenova/all-MiniLM-L6-v2).'
                )
                raise typer.Exit(code=1)  # noqa: TRY301

        dest_dir = target if target is not None else resolve_models_dir(canonical_id)
        dest_dir.mkdir(parents=True, exist_ok=True)

        console.print(f"[bold]Fetching '{canonical_id}' from HuggingFace repo '{repo}'...[/bold]")
        console.print(f'Destination: [cyan]{dest_dir}[/cyan]')

        from tur import __version__

        headers = {'User-Agent': f'tur-adm/{__version__}'}

        for remote_file in files:
            local_name = remote_file.split('/')[-1]
            local_path = dest_dir / local_name

            if local_path.exists() and not force:
                console.print(f'  - [dim]{local_name} already exists (skipping). Use --force to re-download.[/dim]')
                continue

            url = f'https://huggingface.co/{repo}/resolve/main/{remote_file}'
            console.print(f'  - Downloading [cyan]{local_name}[/cyan] from {url}...')
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req) as resp:
                    data = resp.read()
            except urllib.error.HTTPError as http_err:
                if 'model_quantized.onnx' in remote_file and http_err.code == 404:
                    alt_remote = remote_file.replace('model_quantized.onnx', 'model.onnx')
                    alt_url = f'https://huggingface.co/{repo}/resolve/main/{alt_remote}'
                    console.print(f'  - [yellow]model_quantized not found, falling back to {alt_url}...[/yellow]')
                    alt_req = urllib.request.Request(alt_url, headers=headers)
                    with urllib.request.urlopen(alt_req) as alt_resp:
                        data = alt_resp.read()
                else:
                    raise

            tmp_fd, tmp_file = tempfile.mkstemp(dir=dest_dir, prefix=f'{local_name}.tmp.')
            try:
                with open(tmp_fd, 'wb') as f:
                    f.write(data)
                shutil.move(tmp_file, local_path)
            finally:
                if Path(tmp_file).exists():
                    with contextlib.suppress(OSError):
                        Path(tmp_file).unlink()

            size_mb = len(data) / (1024 * 1024)
            console.print(f'  - [green]Successfully saved {local_name} ({size_mb:.2f} MB)[/green]')

        console.print(f"[bold green]Model '{canonical_id}' is ready for vector retrieval.[/bold green]")
    except typer.Exit:
        raise
    except Exception as e:
        handle_cli_error(e, f"Error pulling model '{model_alias}'")


@model_app.command('remove')
@require_human
def model_remove(
    model_alias: str = typer.Argument(..., help='Model alias or name to delete.'),
    yes: bool = typer.Option(False, '--yes', '-y', help='Confirm deletion without interactive prompt.'),
) -> None:
    """Delete a local model directory from ~/.tur/models/."""
    try:
        alias_lower = model_alias.lower()
        canonical_id = model_alias
        if alias_lower in RECOMMENDED_MODELS:
            canonical_id = RECOMMENDED_MODELS[alias_lower]['id']
        elif alias_lower in MODEL_ALIASES:
            canonical_id = MODEL_ALIASES[alias_lower]

        cand_dir = resolve_models_dir(canonical_id)
        if not cand_dir.exists():
            console.print(f"[yellow]No local model directory found for '{canonical_id}' at '{cand_dir}'.[/yellow]")
            return

        if not yes and not typer.confirm(f"Are you sure you want to delete '{cand_dir}'?"):
            console.print('Deletion cancelled.')
            return

        shutil.rmtree(cand_dir)
        console.print(f"[green]Successfully removed model directory: '{cand_dir}'[/green]")
    except Exception as e:
        handle_cli_error(e, f"Error removing model '{model_alias}'")


# -----------------------------------------------------------------------------
# CONTRACT COMMANDS GROUP (EP-0137)
# -----------------------------------------------------------------------------



@contract_app.command('list')
def contract_list(
    json_output: bool = typer.Option(False, '--json', '-j', help='Output registered contracts as JSON.'),
) -> None:
    """List all registered Cognitive Skill Contracts and their schemas."""
    from tur.contracts.registry import list_contracts

    contracts = list_contracts()
    if json_output:
        data = [
            {
                'name': c.name,
                'aliases': c.aliases,
                'input_schema': c.input_schema.__name__,
                'output_schema': c.output_schema.__name__,
                'description': c.description,
            }
            for c in contracts
        ]
        print(json.dumps(data, indent=2))
        return


    table = Table(title='Registered Cognitive Skill Contracts', box=box.SIMPLE)
    table.add_column('Contract', style='bold cyan')
    table.add_column('Aliases', style='dim')
    table.add_column('Input Schema', style='green')
    table.add_column('Output Schema', style='magenta')
    table.add_column('Description')

    for c in contracts:
        aliases_str = ', '.join(c.aliases) if c.aliases else '-'
        table.add_row(
            c.name,
            aliases_str,
            c.input_schema.__name__,
            c.output_schema.__name__,
            c.description,
        )

    console.print(table)


@contract_app.command('show')
def contract_show(
    contract_name: str = typer.Argument(..., help='Name or alias of the cognitive contract to inspect.'),
    schema_type: str = typer.Option('output', '--type', '-t', help="Schema type to display: 'input' or 'output'."),
) -> None:
    """Show the JSON Schema for a specific cognitive contract."""
    from tur.contracts.registry import get_contract

    try:
        contract = get_contract(contract_name)
    except KeyError as e:
        console.print(f'[red]{e}[/red]')
        raise typer.Exit(code=1)

    schema_model = contract.input_schema if schema_type.lower() == 'input' else contract.output_schema
    schema_json = json.dumps(schema_model.model_json_schema(), indent=2)
    print(schema_json)



@contract_app.command('validate')
def contract_validate(
    contract_name: str = typer.Argument(..., help='Name or alias of the contract to validate against.'),
    payload_or_path: str = typer.Argument(..., help='JSON string, file path, or glob matching the contract.'),
    is_input: bool = typer.Option(
        False, '--input', help='Validate against the contract input schema instead of output schema.'
    ),
) -> None:
    """Validate a JSON payload or file against a registered cognitive contract schema."""
    from tur._helpers import parse_multi_json_payloads
    from tur.contracts.registry import validate_contract

    try:
        payloads = parse_multi_json_payloads(payload_or_path)
    except Exception as e:
        console.print(f'[red]Failed to parse payload: {e}[/red]')
        raise typer.Exit(code=1)

    if not payloads:
        console.print(f"[red]No valid JSON records found in '{payload_or_path}'.[/red]")
        raise typer.Exit(code=1)

    success_count = 0
    for idx, p in enumerate(payloads, 1):
        try:
            validated = validate_contract(contract_name, p, is_output=not is_input)
            success_count += 1
            console.print(
                f"[green]✓ Record {idx}: Valid {validated.__class__.__name__}"
                f" payload for contract '{contract_name}'.[/green]"
            )
        except Exception as e:
            console.print(f"[red]✗ Record {idx}: Validation failed for contract '{contract_name}': {e}[/red]")
            raise typer.Exit(code=1)

    console.print(f'[bold green]All {success_count} record(s) successfully validated.[/bold green]')


# -----------------------------------------------------------------------------
# STORAGE MIGRATION & BACKUP COMMANDS (EP-0125)
# -----------------------------------------------------------------------------


def _resolve_migration_stores(global_only: bool, local_only: bool) -> list[tuple[str, Path]]:
    """Resolve existing storage bank directories for migrate/backups operations."""
    if global_only and local_only:
        raise ValueError('Cannot specify both --global and --local.')
    candidates = _resolve_target_stores('all', global_only, local_only)
    return [(label, path) for label, path in candidates if path.exists() and path.is_dir()]


def _format_size_bytes(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f'{size_bytes} B'
    if size_bytes < 1024 * 1024:
        return f'{size_bytes / 1024:.1f} KB'
    return f'{size_bytes / (1024 * 1024):.2f} MB'


@app.command('migrate')
@require_human
def migrate_storage(
    dry_run: Annotated[
        bool, typer.Option('--dry-run', help='Run Stage 1 pre-flight audit and preview plan without modifying disk.')
    ] = False,
    target: Annotated[
        int | None, typer.Option('--target', min=1, help='Target storage schema version.')
    ] = None,
    global_only: Annotated[
        bool, typer.Option('--global', help='Migrate global Traveler storage (~/.tur) only.')
    ] = False,
    local_only: Annotated[
        bool, typer.Option('--local', help='Migrate local workspace Terrain storage (.tur) only.')
    ] = False,
    compress: Annotated[
        bool | None, typer.Option('--compress/--no-compress', help='Compress pre-migration snapshot with gzip.')
    ] = None,
    yes: Annotated[bool, typer.Option('-y', '--yes', help='Bypass confirmation prompt.')] = False,
) -> None:
    """Run the 5-stage atomic storage schema migration lifecycle (EP-0125)."""
    from tur.migrations import MigrationRunner

    try:
        stores = _resolve_migration_stores(global_only, local_only)
        if not stores:
            console.print('[yellow]No storage banks found to migrate.[/yellow]')
            return

        plans: list[tuple[str, MigrationRunner, Any]] = []
        table = Table(title='Storage Migration Pre-Flight Audit', box=box.ROUNDED)
        table.add_column('Scope', style='cyan')
        table.add_column('Store Path', style='white')
        table.add_column('Current', style='yellow')
        table.add_column('Target', style='green')
        table.add_column('Files', style='dim')
        table.add_column('Status')

        has_errors = False
        pending_runs: list[tuple[str, MigrationRunner]] = []
        for label, store_dir in stores:
            runner = MigrationRunner(store_dir)
            plan = runner.preflight_audit(target_version=target)
            plans.append((label, runner, plan))
            if plan.preflight_errors:
                has_errors = True
                status_text = f'[red]Audit failed ({len(plan.preflight_errors)} error(s))[/red]'
            elif plan.needs_migration:
                pending_runs.append((label, runner))
                status_text = f'[yellow]{len(plan.steps)} step(s) pending[/yellow]'
            else:
                status_text = '[green]Up to date[/green]'

            table.add_row(
                label,
                str(store_dir),
                f'v{plan.current_version}',
                f'v{plan.target_version}',
                str(plan.file_count),
                status_text,
            )

        console.print(table)
        for label, _runner, plan in plans:
            if plan.steps:
                console.print(f'[bold cyan]\\[{label}] Planned migration steps:[/bold cyan]')
                for step in plan.steps:
                    desc = f' — {step["description"]}' if step.get('description') else ''
                    console.print(f'  • v{step["source_version"]} -> v{step["target_version"]}: {step["name"]}{desc}')

        if has_errors:
            for label, _runner, plan in plans:
                for err in plan.preflight_errors:
                    console.print(f'[red]\\[{label}] {err}[/red]')
            raise typer.Exit(code=1)  # noqa: TRY301

        if not pending_runs:
            console.print('[bold green]All storage banks are already at the target schema version.[/bold green]')
            return

        if dry_run:
            console.print('[bold cyan]Dry run completed.[/bold cyan] No files were modified.')
            return

        if not yes and not typer.confirm(f'Proceed with atomic migration of {len(pending_runs)} storage bank(s)?'):
            console.print('Migration cancelled.')
            return

        for label, runner in pending_runs:
            result = runner.migrate(target_version=target, dry_run=False, compress_snapshot=compress)
            console.print(
                f'[bold green]\\[{label}] Migrated v{result.previous_version} -> v{result.new_version}[/bold green] '
                f'({result.verified_files} file(s) verified)'
            )
            if result.snapshot_path:
                console.print(f'  Snapshot saved: [cyan]{result.snapshot_path}[/cyan]')
    except (typer.Exit, SystemExit):
        raise
    except Exception as e:
        handle_cli_error(e, 'Storage migration failed')


def _select_rollback_target(
    stores: list[tuple[str, Path]],
    snapshot: str | None,
) -> tuple[str, Path, Path, Path]:
    """Resolve ``(label, store_dir, backup_dir, snapshot_path)`` unambiguously across candidate stores."""
    from tur.migrations import list_snapshots, resolve_snapshot

    if len(stores) == 1:
        label, store_dir = stores[0]
        backup_dir = resolve_backups_dir(store_dir)
        return label, store_dir, backup_dir, resolve_snapshot(backup_dir, snapshot)

    if snapshot is not None:
        candidate = Path(snapshot)
        if candidate.exists() and candidate.is_file():
            resolved_cand = candidate.resolve()
            owners: list[tuple[str, Path, Path]] = []
            for label, store_dir in stores:
                b_dir = resolve_backups_dir(store_dir)
                try:
                    resolved_cand.relative_to(b_dir)
                    owners.append((label, store_dir, b_dir))
                except ValueError:
                    continue
            if len(owners) == 1:
                label, store_dir, b_dir = owners[0]
                return label, store_dir, b_dir, resolved_cand
            raise ValueError(
                'Multiple storage banks exist; specify --global or --local '
                'when restoring from an external snapshot path.'
            )

        matches: list[tuple[str, Path, Path, Path]] = []
        for label, store_dir in stores:
            b_dir = resolve_backups_dir(store_dir)
            with contextlib.suppress(FileNotFoundError):
                snap_path = resolve_snapshot(b_dir, snapshot)
                matches.append((label, store_dir, b_dir, snap_path))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(
                f"Snapshot '{snapshot}' matches multiple storage banks; specify --global or --local."
            )
        raise FileNotFoundError(f"Snapshot '{snapshot}' not found in global or local backup directories.")

    stores_with_snaps = [
        (label, store_dir, resolve_backups_dir(store_dir), list_snapshots(resolve_backups_dir(store_dir)))
        for label, store_dir in stores
    ]
    non_empty = [(lbl, sd, bd, snaps) for lbl, sd, bd, snaps in stores_with_snaps if snaps]
    if not non_empty:
        raise FileNotFoundError('No migration snapshots found in global or local storage banks.')
    if len(non_empty) > 1:
        raise ValueError(
            'Both global and local storage banks have migration snapshots; specify --global or --local to rollback.'
        )
    label, store_dir, b_dir, snaps = non_empty[0]
    return label, store_dir, b_dir, snaps[0].path


@app.command('rollback')
@require_human
def rollback_storage(
    snapshot: Annotated[
        str | None,
        typer.Option('--snapshot', help='Snapshot path, filename, or ID prefix (defaults to latest).'),
    ] = None,
    global_only: Annotated[
        bool, typer.Option('--global', help='Rollback global Traveler storage (~/.tur).')
    ] = False,
    local_only: Annotated[
        bool, typer.Option('--local', help='Rollback local workspace Terrain storage (.tur).')
    ] = False,
    yes: Annotated[bool, typer.Option('-y', '--yes', help='Bypass confirmation prompt.')] = False,
) -> None:
    """Restore a storage bank atomically from a verified pre-migration snapshot."""
    from tur.migrations import MigrationRunner

    try:
        stores = _resolve_migration_stores(global_only, local_only)
        if not stores:
            console.print('[yellow]No storage bank found to rollback.[/yellow]')
            raise typer.Exit(code=1)  # noqa: TRY301

        selected_label, selected_store, backup_dir, resolved_snap = _select_rollback_target(stores, snapshot)

        if not yes and not typer.confirm(
            f"Restore [{selected_label}] storage bank '{selected_store}' from snapshot '{resolved_snap.name}'?"
        ):
            console.print('Rollback cancelled.')
            return

        runner = MigrationRunner(selected_store, backup_dir=backup_dir)
        result = runner.rollback(snapshot_ref=str(resolved_snap))
        console.print(
            f'[bold green]\\[{selected_label}] Restored storage bank to schema v{result.restored_version}[/bold green] '
            f'from [cyan]{result.snapshot_path.name}[/cyan] ({result.verified_files} file(s) verified).'
        )
    except (typer.Exit, SystemExit):
        raise
    except Exception as e:
        handle_cli_error(e, 'Storage rollback failed')


@backups_app.command('list')
@require_human
def backups_list(
    global_only: Annotated[
        bool, typer.Option('--global', help='List snapshots from global Traveler storage (~/.tur) only.')
    ] = False,
    local_only: Annotated[
        bool, typer.Option('--local', help='List snapshots from local workspace Terrain storage (.tur) only.')
    ] = False,
    json_output: Annotated[bool, typer.Option('--json', '-j', help='Output snapshots as JSON.')] = False,
) -> None:
    """List available pre-migration storage snapshots."""
    from tur.migrations import list_snapshots

    try:
        stores = _resolve_migration_stores(global_only, local_only)
        rows: list[tuple[str, Any]] = []
        for label, store_dir in stores:
            for snap in list_snapshots(resolve_backups_dir(store_dir)):
                rows.append((label, snap))

        if json_output:
            payload = [
                {
                    'scope': label,
                    'snapshot_id': snap.snapshot_id,
                    'schema_version': snap.schema_version,
                    'created_at': snap.created_at.isoformat(),
                    'size_bytes': snap.size_bytes,
                    'compressed': snap.compressed,
                    'path': str(snap.path),
                }
                for label, snap in rows
            ]
            print(json.dumps(payload, indent=2))
            return

        if not rows:
            console.print('[yellow]No migration snapshots found.[/yellow]')
            return

        table = Table(title='Storage Migration Snapshots', box=box.ROUNDED)
        table.add_column('Scope', style='cyan')
        table.add_column('Snapshot ID', style='bold white')
        table.add_column('Schema', style='yellow')
        table.add_column('Created (UTC)', style='dim')
        table.add_column('Size', style='green')
        table.add_column('Path')

        for label, snap in rows:
            table.add_row(
                label,
                snap.snapshot_id,
                f'v{snap.schema_version}' if snap.schema_version is not None else '-',
                snap.created_at.strftime('%Y-%m-%d %H:%M:%S'),
                _format_size_bytes(snap.size_bytes),
                str(snap.path),
            )
        console.print(table)
    except Exception as e:
        handle_cli_error(e, 'Error listing snapshots')


@backups_app.command('prune')
@require_human
def backups_prune(
    keep: Annotated[int, typer.Option('--keep', min=0, help='Number of newest snapshots to retain per store.')] = 5,
    global_only: Annotated[
        bool, typer.Option('--global', help='Prune snapshots in global storage (~/.tur) only.')
    ] = False,
    local_only: Annotated[
        bool, typer.Option('--local', help='Prune snapshots in local workspace storage (.tur) only.')
    ] = False,
    dry_run: Annotated[
        bool, typer.Option('--dry-run', help='Preview snapshots to delete without modifying disk.')
    ] = False,
    yes: Annotated[bool, typer.Option('-y', '--yes', help='Bypass confirmation prompt.')] = False,
) -> None:
    """Prune older migration snapshots while retaining the newest N per storage bank."""
    from tur.migrations import prune_snapshots

    try:
        stores = _resolve_migration_stores(global_only, local_only)
        candidates: list[tuple[str, Path, list[Path]]] = []
        total_to_delete = 0
        for label, store_dir in stores:
            b_dir = resolve_backups_dir(store_dir)
            stale = prune_snapshots(b_dir, keep=keep, dry_run=True)
            if stale:
                candidates.append((label, b_dir, stale))
                total_to_delete += len(stale)

        if total_to_delete == 0:
            console.print(f'[green]No snapshots exceed retention limit (keep={keep}).[/green]')
            return

        table = Table(title=f'Snapshot Prune Candidates (keep={keep})', box=box.ROUNDED)
        table.add_column('Scope', style='cyan')
        table.add_column('Snapshot Path', style='white')
        for label, _b_dir, stale in candidates:
            for snap_path in stale:
                table.add_row(label, str(snap_path))
        console.print(table)

        if dry_run:
            console.print(f'[bold cyan]Dry run:[/bold cyan] {total_to_delete} snapshot(s) would be deleted.')
            return

        if not yes and not typer.confirm(f'Delete {total_to_delete} old migration snapshot(s)?'):
            console.print('Pruning cancelled.')
            return

        deleted = 0
        for _label, b_dir, _stale in candidates:
            removed = prune_snapshots(b_dir, keep=keep, dry_run=False)
            deleted += len(removed)
        console.print(f'[bold green]Deleted {deleted} old migration snapshot(s).[/bold green]')
    except Exception as e:
        handle_cli_error(e, 'Error pruning snapshots')


# -----------------------------------------------------------------------------
# EP-0123: Reactive Signal Delivery (CLI)
# -----------------------------------------------------------------------------


@signal_app.command('subscribe')
@require_human
def signal_subscribe(
    agent_id: Annotated[
        str | None,
        typer.Argument(help='Agent ID to subscribe (defaults to TUR_AGENT_ID or mcp_agent).'),
    ] = None,
) -> None:
    """Subscribe the calling agent to EP-0123 reactive signal delivery."""
    from tur.mcp_server import signal_delivery_state

    sess_id = session.get_active_session_id()
    if not sess_id:
        console.print('[red]Error: No active session found.[/red]')
        raise typer.Exit(code=1)

    env_agent_id = os.environ.get('TUR_AGENT_ID')
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    # CLI has no live MCP ServerSession; register a placeholder sentinel so the
    # subscription is explicit and trackable in this process's delivery state.
    signal_delivery_state.register_subscriber(sess_id, active_agent, None)
    console.print(f'[green]Subscribed {active_agent} to signal delivery in session {sess_id}.[/green]')


@signal_app.command('unsubscribe')
@require_human
def signal_unsubscribe(
    agent_id: Annotated[
        str | None,
        typer.Argument(help='Agent ID to unsubscribe (defaults to TUR_AGENT_ID or mcp_agent).'),
    ] = None,
) -> None:
    """Unsubscribe the calling agent from EP-0123 reactive signal delivery."""
    from tur.mcp_server import signal_delivery_state

    sess_id = session.get_active_session_id()
    if not sess_id:
        console.print('[red]Error: No active session found.[/red]')
        raise typer.Exit(code=1)

    env_agent_id = os.environ.get('TUR_AGENT_ID')
    active_agent = agent_id or env_agent_id or 'mcp_agent'
    signal_delivery_state.unregister_subscriber(sess_id, active_agent)
    signal_delivery_state.reset_sampling_depth(sess_id, active_agent)
    console.print(f'[green]Unsubscribed {active_agent} from signal delivery in session {sess_id}.[/green]')


def main():
    app()


if __name__ == '__main__':
    main()
