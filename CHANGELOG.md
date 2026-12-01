## v0.17.0 (2026-12-01)

### Feat

- Default sleep dreaming to session notes and add session pruning

## v0.16.0 (2026-11-15)

### Feat

- Add Dreaming and Persona Forge cognitive skills with detailed output schemas and execution guidelines
- Add Dreaming and Persona Forge cognitive skills with structured output schemas
- Introduce contract management commands for cognitive skills

### Refactor

- Improve console output formatting and reorganize imports in admin, executor, and registry modules

### Perf

- **EP-0141,0147,0149**: Adds benchmarks for session, tasks, vector clocks.

## v0.15.1 (2026-09-18)

### Refactor

- **EP-0149**: Refactors Tur commands for EP-0149 grammar and ensures consistent agent ID.
- **EP-0149**: Standardizes messages, session board, and CLI sub-apps.

### Perf

- Refactors YAML safe load benchmark to use the benchmark fixture.

## v0.15.0 (2026-09-14)

### Feat

- **EP-0144**: Adds model management and memory embedding CLI (EP-0144)
- **EP-0144**: Enhance VectorEngine with tokenizer support and improved ONNX session management

## v0.14.0 (2026-09-10)

### Feat

- **EP-0144**: Adds semantic embeddings and consistent quote usage
- **task**: Implement task coordination and management features for EP-0147 and EP-0149
- **EP-0134**: Update status to implemented for Active TMS Contradiction Interruption Protocol and enhance memory ingestion conflict checks
- **EP-0148**: Introduce canonical text tokenization and regex substrate
- **EP-0132**: Adds token budgeting to persona prompt compilation.

### Fix

- **pi tur-adapter.ts**: Update execAsync commands to use --no-sync for improved execution control
- Update file permission settings to use stat constants for better readability and maintainability
- use `math.isclose` for confidence comparison with a tolerance

### Refactor

- replace hardcoded filenames with constants in admin.py, agent.py, paths.py, session.py, and mcp_server.py
- enhance secret pattern detection and add entropy redaction functions in sanitizer.py
- optimize memory retrieval and session note handling in session.py
- simplify exception handling in paths.py
- simplify conflict resolution logic in _resolve_conflicts method
- remove unused parameters from stage_sleep_dreaming function
- Removes `confidence` argument from `create_provenance_and_decay` function.

## v0.13.2 (2026-09-06)

### Refactor

- consolidate `tur` memory subsystem into `tur.memory` package

## v0.13.1 (2026-09-05)

### Refactor

- replace try/except blocks with `contextlib.suppress` across modules

## v0.13.0 (2026-09-05)

### Feat

- add lock_contention_guard decorator to manage LockTimeoutError
- implement CognitiveGraphEngine with semantic graph recall functions
- add version callbacks to CLI tools and expose `__version__` globally
- implement memory staleness evaluation and provenance tracking (EP-0131)

### Refactor

- introduce `cli_guard` decorator for standardized CLI error handling
- apply `mcp_contention_guard` to MCP tools for standardized LockTimeoutError handling

## v0.12.1 (2026-09-02)

### Refactor

- enhance type annotations and encapsulate memory export logic

## v0.12.0 (2026-09-02)

### Feat

- add Lamport Vector Clock support for inter-agent signals (EP-0141)
- implement session lineage tracking and memory diffing
- implement Merkle Tombstone Redaction (EP-0143) to enhance memory security
- add progress tracking and asynchronous support for introspection and memory consolidation

### Refactor

- centralize system state management and standardize error handling
- centralize persona loading and introduce `CONSTITUTION.md` support
- streamline memory storage management with caching and modular utility methods
- introduce jittered backoff and improve locking mechanisms
- optimize template loading in compiler by pre-compiling Jinja environment
- relocate benchmark tests and update CodSpeed workflow paths

## v0.11.4 (2026-08-31)

### Refactor

- streamline memory storage management with caching and modular utility methods
- introduce jittered backoff and improve locking mechanisms
- optimize template loading in compiler by pre-compiling Jinja environment
- relocate benchmark tests and update CodSpeed workflow paths

## v0.11.3 (2026-08-28)

### Refactor

- **tests**: migrate telemetry tests to metrics and update references for consistency
- **metrics**: merge telemetry into metrics module and add CLI commands

## v0.11.2 (2026-08-26)

### Refactor

- **session,locking**: implement atomic YAML writes and improve lock handling

## v0.11.1 (2026-08-26)

### Refactor

- **cli,locking**: improve error handling with LockTimeoutError across commands

## v0.11.0 (2026-08-26)

### Feat

- **locking**: integrate session locking with fast timeout and gitignore updates
- **locking**: implement EP-0129 with multi-process state locks and async support
- **paths**: implement EP-0128 for robust directory resolution with container fallbacks

### Refactor

- **paths**: standardize string literals and use contextlib for exception suppression

## v0.10.3 (2026-08-23)

### Refactor

- **cli/persona**: rename `switch` to `set` and improve persona management commands
- **wizards**: replace Textual-based persona wizards with Rich-based CLI prompts

## v0.10.2 (2026-08-23)

### Fix

- **persona**: add direct persona switching, default setting, and workspace state persistence

## v0.10.1 (2026-08-22)

### Refactor

- **persona**: Enhance active persona resolution with streamlined logic, error handling, and automatic fallback mechanisms

## v0.10.0 (2026-08-22)

### Feat

- **EP-0126**: Add `NodeType` and `EdgeType` taxonomies for L2 Cognitive Map, enhance graph handling with synonym normalization, and support custom edge types

### Refactor

- **pi adapter**: Introduce advanced lifecycle hooks and commands for Tur persona management, including idle state handling, session persistence, and memory evolution
- **cli**: Migrate `approve` command to `tur-adm memory approve`, introduce pending filter for `show` command, and enhance memory status display
- **skill**: Refine L2 Cognitive Map taxonomy with expanded `NodeType` and `EdgeType` definitions, and introduce custom edge type extensibility
- **EP-0124**: Enhance workspace resolution, JSON payload handling, and L2 knowledge graph support

## v0.9.3 (2026-08-21)

### Refactor

- Replace print statements with logging in MCP server and CLI
- Enhances error handling with explicit type checks and exception chaining.

## v0.9.2 (2026-08-19)

### Fix

- **security**: Enables Jinja2 autoescape for HTML/XML output.
- **security**: Adds safe_extract for robust archive extraction.

### Refactor

- Adopts StrEnum and datetime.UTC for modern Python features.
- Centralizes Gemini API calls and enhances dependency error messages.

## v0.9.1 (2026-08-19)

### Fix

- Ensures state directories for robust MCP server test isolation.

### Refactor

- Adopts Pydantic v2 `ConfigDict` for model configuration.
- Implements EP-0003, refactoring introspection for policy/mechanism.
- **EP-0121**: require_inference now encapsulates local LLM generation.
- **EP-0121**: Refactors LLM inference to use EP-0121 harness delegation.

## v0.9.0 (2026-08-19)

### Feat

- **EP-0115**: Enhances persona export/import with new options, security, and memory filtering.

### Refactor

- Implements EP-0003, refactoring introspection for policy/mechanism.
- **EP-0121**: require_inference now encapsulates local LLM generation.
- **EP-0121**: Refactors LLM inference to use EP-0121 harness delegation.
- Refactors imports, guards memory loads, and fixes session state.

## v0.8.0 (2026-07-18)

### Feat

- **EP-0115**: Enhances persona export/import with new options, security, and memory filtering.
- **EP-0103**: Adds MCP introspect tool, introspection delegation, and relationship constraints.

### Refactor

- Refactors imports, guards memory loads, and fixes session state.

## v0.7.0 (2026-07-12)

### Feat

- **EP-0113**: Implements Core Memory Protocol (EP-0113) for persona axioms and CLI.

### Refactor

- **EP-0113**: Removes `devolve` command and tool, favoring forward-only evolution.

## v0.6.0 (2026-07-11)

### Feat

- Adds Tur agent skill that guides Tur persona framework interactions.
- Updates L1 memory and L2 concept storage to OKF Markdown.

### Refactor

- Centralizes YAML loading with a new `yaml_safe_load` helper.

## v0.5.0 (2026-07-11)

### Feat

- Adds pluggable compaction pipeline for introspection.
- implement EP-0103 deductive memory and EP-0119 subagent council meditation
- Adds `verify` command to check memory integrity.

### Refactor

- Updates Popper conflict, persona headless, and user memory scope.
- Uses CSafeLoader for YAML and renames meditation to introspection.

## v0.4.1 (2026-06-07)

### Refactor

- Simplify MCP server startup by removing transport options

## v0.4.0 (2026-06-02)

### Feat

- Implements EP-0118 with SQLite for multi-agent signaling and consensus sleep.

## v0.3.1 (2026-06-01)

### Refactor

- Enhances CLI dependency checks with rich error messages and graceful exits.

## v0.3.0 (2026-06-01)

### Feat

- Configures dedicated CLI entry points and optional dependencies.
- Splits CLI into agent, admin, and mcp commands.

### Refactor

- Renames `tur-admin` CLI to `tur-adm` and refactors CLI modules.

## v0.2.1 (2026-05-31)

### Refactor

- telemetry methods to static and broadens return type hints.

## v0.2.0 (2026-05-30)

### Feat

- Implements EP-0114 + EP-0115.
- Adds Tur Pi extension for simpler, external Tur integration.
- Formalizes Tur's core concepts; implements Golem Protocol and Spark.

### Refactor

- refines memory scope path resolution, CLI error handling, and adds tests.
- update enum member comments into docstrings.
- refine CLI commands, adds telemetry, and streamlines session management logic.
- Extracts CLI commands and introduces session management.
- Refactors dream consolidation return with explicit else block.
- add `recall` command, enables agent `sleep`, and renames core commands.
- Renames interaction modes to speech modulations; updates template.
- Enhance memory management and update API for learning and recalling memories

## v0.1.0 (2026-03-30)
