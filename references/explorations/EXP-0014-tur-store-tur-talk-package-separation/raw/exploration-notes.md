EXP-0014: Tur-Store / Tur-Talk Package Separation Exploration
============================================================

Source: Discussion during EP-0127 (MCP SDK v2 Migration) implementation, December 13, 2026.
Participants: Ariel (AI Agent), Eran Rivlis (Architect)

Key question: Can tur-store (storage) and tur-talk (communication/signal delivery) be cleanly
separated as independently versioned Python packages?

Key findings:

1. tur/session.py imports from 8 different Tur modules:
   - tur._helpers
   - tur.locking (FAST_LOCK_TIMEOUT_SECONDS, HEAVY_LOCK_TIMEOUT_SECONDS, state_lock)
   - tur.memory (MemoryManager)
   - tur.models (MemoryLink, MemoryScope, MemoryType, Note, Persona, SessionAlreadyConsolidatedError, SessionConsolidatedInfo, SessionEntry, SessionIndex, SessionNotes, SessionState, SystemState)
   - tur.paths (is_global_path, resolve_workspace_dir)
   - tur.persona (get_active_persona_id, get_persona_path, load_persona)
   - tur.text (SAFE_IDENTIFIER_RE, SESSION_ID_RE, is_safe_identifier, is_session_identifier)
   - tur.user (get_user_profile)
   - tur.vector_clock (VectorClock)

2. The signal watcher logic (~400 lines across mcp_server.py and session.py) is deeply entangled:
   - signal_watcher_loop calls get_signals_since() which queries SQLite with WAL mode, busy_timeout, foreign_keys
   - message_logic depends on SQLite WAL mode, VectorClock, state_lock
   - No clean abstraction boundary exists between signal logic and Tur's core storage

3. Conclusion: Do not extract as standalone packages. Internal module separation (src/tur/store/, src/tur/talk/)
   is the appropriate intermediate step if needed.

4. Re-evaluate after EP-0145 (Graphinate Dashboard) or EP-0150 (Chaos Engineering) if they need to consume signals externally.
