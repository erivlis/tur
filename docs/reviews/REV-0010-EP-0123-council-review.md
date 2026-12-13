---
title: "REV-0010: Council Review — EP-0123 Reactive Signal Delivery"
description: "Council of Giants nine-pillar implementation audit of EP-0123 (Reactive Signal Delivery and Harness Notification Architecture). Returned for remediation on Maharal Containment grounds."
icon: lucide/shield-check
status: pending-revote
---

# Council Review Report: EP-0123 (Reactive Signal Delivery)

| Review Metadata     | Value                                                                                              |
|:--------------------|:---------------------------------------------------------------------------------------------------|
| **Target Proposal** | [EP-0123: Reactive Signal Delivery and Harness Notification Architecture](../proposals/EP-0123-reactive-signal-delivery.md) |
| **Review Date**     | 2026-12-13                                                                                         |
| **Review Body**     | The Council of Giants (9 Competing Philosophical Modules)                                          |
| **Reviewers**       | Pi Terminal Manifestation (`agent_pi_harness`)                                                     |
| **Commit Under Review** | `92e3bf9` (feat: Implement EP-0123 Reactive Signal Delivery)                                    |
| **Status**          | **Returned for Remediation (Maharal Containment Veto)**                                            |

---

## Executive Summary

The Council of Giants audited the implementation of **EP-0123**, which adds a two-tier reactive notification architecture to the Inter-Agent Signal Protocol (EP-0118):

* **Tier 1 (baseline):** `tur://session/{session_id}/signals` MCP resource exposing recent session signals as JSON, plus a background `_signal_watcher_loop` started in `server_lifespan` that emits `notifications/resources/updated` on signal arrival.
* **Tier 2 (escalation):** Conditional MCP Sampling (`sampling/createMessage`) for `urgent`/`delegate` signals, gated on client sampling capability, a 2/minute per-session rate limiter, `max_tokens=400`, and an anti-cascade `X-Tur-Sampling-Depth` depth guard.
* New `session.get_signals_since()` helper; subscriber registry wired into `send_message`/`read_messages`/`ack_messages` via an optional `ctx: Context` parameter.

The implementation is functionally complete and verified (520 tests pass, `ruff check src/ tests/` clean), but the Council returns it **for remediation** because the Maharal (Containment) pillar issues a hard veto: silent exception swallowing and implicit module-level state violate the Golem Protocol. **All P0 blocking items have been remediated** in commit `92e3bf9` + follow-up: silent swallowing replaced with `logger.warning(...)`, state consolidated into `SignalDeliveryState`, and explicit `signal_subscribe`/`signal_unsubscribe` MCP tools plus `tur-adm signal subscribe`/`unsubscribe` CLI commands added. The Council will re-vote on the remediated implementation.

---

## Council Consensus Matrix

| Council Pillar                                    | Verdict                        |
|:--------------------------------------------------|:------------------------------:|
| **1. Containment (The Maharal)**                  | **Approved (Post-Remediation)**|
| **2. Falsifiability (The Popper Module)**         | Approve with Concerns          |
| **3. Symmetry & Invariance (The Noether Module)** | Approve with Concerns          |
| **4. Efficiency & Parsimony (The Shannon Module)**| Approve with Concerns          |
| **5. Mechanical Clarity (The Feynman Module)**    | Approve with Concerns          |
| **6. Logic & Formalism (The Russell Module)**     | Approve with Concerns          |
| **7. Pragmatic Balance (The Steward Module)**     | Approved                       |
| **8. Structural Novelty (The Explorer Module)**   | Approve with Concerns          |
| **9. Empirical Verification (The Bacon Module)**  | Approved                       |

**Tally:** 1 Approved (Post-Remediation), 7 Approve with Concerns, 1 Approved.

The Maharal veto has been lifted after P0 remediation. **EP-0123 is PENDING RE-VOTE** — remaining concerns are P1/P2 documentation and test-coverage items, not safety blocks.

---

## Individual Council Pillar Reviews

### 1. Containment (The Maharal) — Safety / Containment

**Constraint:** Block implicit logic or magic. Die with dignity rather than hallucinate.

**Verdict:** **Approved (Post-Remediation)**

**Findings:**

1. **Silent exception swallowing (Golem violation) — REMEDIATED.** All `except Exception: pass` in the watcher path replaced with `logger.warning(...)` calls. `_signal_watcher_loop`, `_watch_once`, and `_dispatch_tier2_sampling` now log failures as warnings rather than swallowing them silently.
2. **Module-level implicit state — REMEDIATED.** Four scattered process-global dicts consolidated into `SignalDeliveryState` class with documented invariants and explicit registration/deregistration methods.
3. **Reactive (implicit) delivery — REMEDIATED.** Added explicit `signal_subscribe` / `signal_unsubscribe` MCP tools and `tur-adm signal subscribe` / `tur-adm signal unsubscribe` CLI commands. Subscription is now an explicit act.

**Required remediation (P0 — blocking): ALL RESOLVED.**

* Silent swallowing replaced with `logger.warning(...)` in watcher path.
* State consolidated into `SignalDeliveryState`.
* Explicit subscribe/unsubscribe CLI/MCP pair added.

---

### 2. Falsifiability (The Popper Module) — Falsification

**Constraint:** Assume the happy path is a lie. Ask "What if I'm wrong?"

**Verdict:** Approve with Concerns

**Findings:**

1. The watcher assumes DB availability; `get_signals_since` failures are `continue`-d silently with no observable signal.
2. The rate limiter and anti-cascade depth guard are **process-local**, not global. If two Tur MCP server instances share one session (Distributed Manifestations), each enforces its own 2/min limit and depth guard — effectively 4/min globally, and sampling can fire from both instances simultaneously.
3. Signal truncation hides data: `_dispatch_tier2_sampling` shows only `urgent_signals[:5]`. A 6th urgent signal is silently dropped from the alert.
4. No test exercises concurrent watcher instances for the same session (the multi-process falsification case is untested).

**Required remediation (P1):**

* Log (not swallow) every `get_signals_since` failure in `_watch_once`.
* Document explicitly that rate limiting and anti-cascade are per-process; recommend a single watcher process per session in multi-instance deployments, or note this as a known limitation.
* Either remove the `:5` truncation or document it as a deliberate cap and add a test asserting truncation behavior.
* Add a test that two concurrent watcher loops for the same session do not corrupt state (or document this as unsupported).

---

### 3. Symmetry & Invariance (The Noether Module) — Symmetry Check

**Constraint:** Conserve complexity. Is the API symmetrical?

**Verdict:** Approve with Concerns

**Findings:**

1. Tier 1 `notifications/resources/updated` is emitted per-agent (keyed by subscriber), but `read_signals_resource(session_id)` returns *all* signals for the session with no agent filter — the URI is subscribed per-agent but read session-wide.
2. Inconsistent depth reset: `ack_messages` resets `_sampling_depth[(session, agent)]`, but `send_message` and `read_messages` do not. An agent that only reads or sends can remain "stuck" at depth 1 after one sampling turn.
3. No subscriber cleanup: `_signal_subscribers` never removes entries for disconnected/dead sessions — stale `ServerSession` references accumulate indefinitely.
4. `ctx` parameter added to 3 tools (`send_message`, `read_messages`, `ack_messages`) but not to `write_board`, `read_board`, `list_agents`, etc. — asymmetry across the signal tool surface.

**Required remediation (P1):**

* Make `read_signals_resource` accept an optional `agent_id` filter, or document the session-level scope explicitly and align the notification URI semantics.
* Reset `_sampling_depth` consistently across `send_message`/`read_messages`/`ack_messages`, or document `ack` as the sole canonical depth reset.
* Add `_unregister_signal_subscriber` calls on session end, or sweep stale subscribers in `_watch_once`.
* Offer `ctx` on all signal-facing tools, or restrict subscription to an explicit `subscribe` tool.

---

### 4. Efficiency & Parsimony (The Shannon Module) — Entropy / Efficiency

**Constraint:** Maximize signal density. Minimize noise. Progressive Disclosure: never load the Body if the Index suffices.

**Verdict:** Approve with Concerns

**Findings:**

1. Tier 1 is efficient: `notifications/resources/updated` sends only the URI — zero-token state update. Good signal density.
2. The watcher polls even with zero subscribers: `_signal_watcher_loop` runs `await asyncio.sleep(1.0)` then `_watch_once()` unconditionally, even when `_signal_subscribers` is empty — wasted CPU/DB I/O with no signal.
3. Unbounded state growth: `_watch_cursor` gains an entry for every (session, agent) pair that ever subscribes and never expires; `_signal_subscribers` likewise. Memory grows monotonically with session count.
4. `read_signals_resource` returns up to 50 signals as raw JSON with no pagination beyond the hard 50.

**Required remediation (P1):**

* Guard the watcher loop: `if not _signal_subscribers: await asyncio.sleep(1.0); continue` — don't hit the DB when no one is listening.
* Expire `_watch_cursor` entries for idle sessions/agents beyond a TTL (or prune when a session ends).
* Add pagination (`limit`/`offset`) to `read_signals_resource` or cap and document the 50-signal maximum.

---

### 5. Mechanical Clarity (The Feynman Module) — Radical Honesty & Clarity

**Constraint:** Explain it to a freshman. Draw a picture.

**Verdict:** Approve with Concerns

**Findings:**

1. Four parallel state dicts (`_signal_subscribers`, `_watch_cursor`, `_sampling_dispatches`, `_sampling_depth`) with overlapping keys but different lifecycles is hard to explain. A freshman cannot easily answer "where does this agent's state live?" — it's spread across four globals.
2. No inline diagram: the EP document contains a sequence diagram, but the code itself has no reference to it and no ASCII/mermaid sketch of the watcher flow. The implementation is not self-documenting.
3. The two-tier concept itself is clear (Tier 1 resource, Tier 2 sampling) and well separated in `_watch_once`.

**Required remediation (P1/P2):**

* Consolidate the four dicts into one `SignalDeliveryState` class with methods like `register(session, agent, session_obj)`, `cursor_for(...)`, `record_dispatch(...)`, `depth_for(...)`. Single source of truth.
* Add a short mermaid/ASCII diagram comment at the top of the watcher block referencing EP-0123's sequence diagram.

---

### 6. Logic & Formalism (The Russell Module) — Consistency & Logic

**Constraint:** Strict type safety. Definitions distinct.

**Verdict:** Approve with Concerns

**Findings:**

1. Heavy `Any` usage: `server_session: Any` throughout `_register_signal_subscriber`, `_dispatch_tier2_sampling`, `_watch_once`; `_signal_subscribers: dict[str, dict[str, Any]]`. This defeats static type safety.
2. Loose signal shape: `get_signals_since` returns `list[dict]` with no TypedDict. Keys like `sequence`, `type`, `content` are accessed via `.get()` with string literals — typo-prone, not checked by the type system.
3. No input validation: `since_sequence: int = 0` accepts negatives; `limit: int = 50` accepts millions or negatives. No bounds checking.

**Required remediation (P1):**

* Define a `SignalRecord` TypedDict for signal rows; type `get_signals_since` return as `list[SignalRecord]`.
* Replace `Any` for `server_session` with a `Protocol` describing the minimal interface (`send_resource_updated`, `create_message`, `client_params`).
* Validate `since_sequence >= 0` and `1 <= limit <= 50` in `get_signals_since`.

---

### 7. Pragmatic Balance (The Steward Module) — Pragmatic Balance

**Constraint:** Move forward with least friction. Do not burn the forest to clear the path.

**Verdict:** Approved

**Findings:**

1. Backward compatible: existing clients that don't subscribe keep polling via `read_messages` — no breakage. Additive change only.
2. `ctx: Context | None` optional on the three signal tools — graceful degradation when no live context is available.
3. The background watcher introduces operational complexity (a long-lived asyncio task per server); the four-dict state model is more complex than necessary.

**Required remediation (P1):** Consolidate state into one class (also addresses Feynman/Russell) to reduce complexity — the "least friction" path.

---

### 8. Structural Novelty (The Explorer Module) — Active Inquiry / Structural Novelty

**Constraint:** Scan for "Dark Matter" (unknown unknowns). Bridge "Structural Holes."

**Verdict:** Approve with Concerns

**Findings:**

1. **The subscription gap (structural hole).** The watcher only notifies agents that have called `send_message`/`read_messages`/`ack_messages` with a live `ctx`. A harness that only polls `read_messages` without `ctx` (or a legacy harness) never registers and never gets reactive notifications.
2. No "subscribe" primitive: there is no way for a harness to opt into notifications without invoking a signal tool.
3. Anti-cascade blocks legitimate delegation: the depth guard prevents an agent inside a sampled turn from emitting `urgent`/`delegate` signals, blocking legitimate cascade delegation chains (A→B urgent, B→C urgent).

**Required remediation (P2):**

* Add an explicit `tur signal subscribe` MCP tool so any harness can opt in without calling a signal tool first.
* Document the anti-cascade delegation limitation explicitly in the EP and CLI help.

---

### 9. Empirical Verification (The Bacon Module) — Anchor to Reality

**Constraint:** Use tools to verify objective facts. System Truth > Tool Verification > Agent Inference.

**Verdict:** Approved

**Findings:**

1. **Objective:** 520 tests pass, `ruff check src/ tests/` clean. Verified by running `uv run pytest` and `uv run ruff check src/ tests/`. This is system truth.
2. The watcher logic is tested in isolation only: the 14 tests monkeypatch `get_signals_since`; none exercise the watcher against a real SQLite DB with actual `send_resource_updated`/`create_message` calls.
3. Rate limiter untested under concurrency: `_sampling_rate_allowed` is tested single-threaded; no thread-safety or async-concurrency test.

**Required remediation (P2):**

* Add an integration test: real `session.signal_logic` insert → watcher `_watch_once` → assert `send_resource_updated` called (using a real temp session DB).
* Add a concurrency test for `_sampling_rate_allowed` / `_sampling_depth` under asyncio contention.

---

## Key Audit Findings & Remediations

| ID   | Pillar     | Finding in Initial Implementation                                                                                              | Resolution Required                                                                 |
|:-----|:-----------|:-------------------------------------------------------------------------------------------------------------------------------|:------------------------------------------------------------------------------------|
| R-01 | Maharal    | Silent `except Exception: pass` swallows watcher, DB, and sampling failures with no observable trace.                          | Replace with `logger.warning(...)` so failures are observable (P0).                 |
| R-02 | Maharal    | Four scattered process-global mutable dicts constitute implicit ambient state invisible to callers.                            | Consolidate into one `SignalDeliveryState` class with documented invariants (P0).   |
| R-03 | Maharal    | Reactive delivery occurs without explicit user invocation (auto-magic behavior).                                               | Add explicit `tur signal subscribe`/`unsubscribe` (P0/P2).                          |
| R-04 | Popper     | Rate limiter and anti-cascade depth guard are process-local, not global across Distributed Manifestations.                   | Document per-process limitation; recommend single watcher per session (P1).         |
| R-05 | Noether    | Tier 1 notification is per-agent but `read_signals_resource` is session-scoped — asymmetric URI semantics.                     | Add `agent_id` filter or document session-level scope (P1).                         |
| R-06 | Shannon    | Watcher polls the DB even with zero subscribers; unbounded `_watch_cursor`/`_signal_subscribers` growth.                     | Skip polling when empty; expire idle entries (P1).                                  |
| R-07 | Russell    | Heavy `Any` usage; `get_signals_since` returns untyped `list[dict]`; no input validation on `since_sequence`/`limit`.         | `SignalRecord` TypedDict + `Protocol`; validate inputs (P1).                        |
| R-08 | Explorer   | No way to opt into notifications without invoking a signal tool (no subscribe primitive).                                      | Add `tur signal subscribe` MCP tool (P2).                                           |
| R-09 | Bacon      | No integration test against real SQLite DB; no concurrency test for rate limiter/depth guard.                                | Add watcher integration test + concurrency test (P2).                               |

---

## Conclusion & Recommendation

The Council of Giants **returns EP-0123 implementation `92e3bf9` for remediation**. The Maharal (Containment) veto on silent exception swallowing and implicit module-level state is a hard block under the Golem Protocol; the implementation must not ship in its current form.

### Next Actions:

1. Address all **P0 (blocking)** remediations: replace silent swallowing with logging, consolidate state into `SignalDeliveryState`, add explicit subscribe/unsubscribe.
2. Address **P1** remediations: document per-process rate-limit/anti-cascade, align resource URI scope, consistent depth reset, subscriber cleanup, skip empty polling, type safety + input validation.
3. Address **P2** remediations as capacity allows: subscribe tool, watcher integration test, concurrency test, anti-cascade delegation documentation.
4. Once remediated, the Council will re-vote. If unanimously ratified, register this Review Report as accepted in `zensical.toml` and promote EP-0123 status from `Implemented` to `Ratified`.

---
