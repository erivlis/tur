---
title: "EP-0050: Independent Verification, Anti-Self-Ratification, and Empirical Release Gates"
description: "Establishes mandatory verification gates, anti-self-ratification rules, SDK boundary contract testing, and clean-room optional-extra isolation for Tur releases."
icon: lucide/shield-check
status: draft
---

# EP-0050: Independent Verification, Anti-Self-Ratification, and Empirical Release Gates

| Field | Value |
| :--- | :--- |
| **EP** | 0050 |
| **Title** | Independent Verification, Anti-Self-Ratification, and Empirical Release Gates |
| **Author** | Eran Rivlis, Ariel |
| **Sponsor** | Eran Rivlis |
| **Delegate** | The Council of Giants (Bacon, Popper & Maharal Modules) |
| **Status** | Draft |
| **Type** | Process |
| **Created** | 2026-12-14 |
| **Updated** | 2026-12-14 |

## Abstract

This Process EP amends [EP-0000](EP-0000-process.md) by establishing binding verification and governance gates required before any Enhancement Proposal transitions from `Implemented` to `Final` or receives a `ratified` Council review. It prohibits single-harness self-ratification without independent empirical verification, mandates mechanical toolchain gates (`pytest`, `ty check`, `ruff check`, `ruff format --check`, `zensical build`, and EP metadata validation), enforces `autospec=True` / live-signature contract tests at external SDK boundaries, and requires clean-room verification of optional dependency extras.

## Motivation

The post-`v0.17.0` comprehensive audit ([REV-0014](../reviews/REV-0014-post-v0.17.0-council-audit.md)) revealed a systemic failure mode in Tur's proposal and review workflow:

1. **Self-Ratification Blind Spots:** Five consecutive reviews (`REV-0009` through `REV-0013`) were authored and ratified by the same harness that implemented the code. Factual assertions in those reviews (e.g., `[algebra]` optionality, Pydantic boolean rejection, live MCP SDK v2 compatibility, Betti-2 void detection) contradicted system truth.
2. **Permissive Mock Masking:** All 561 unit tests passed while production code crashed against the installed `mcp==2.3.0` SDK (`Context.connection` and `Context.sample` do not exist; `ServerSession.send_request` was missing `result_type`) and while all 4 reactive watcher tests threw `TypeError: 'MagicMock' object can't be awaited` inside `_watch_once()`.
3. **Symmetric Test Blindness:** Algebraic and persistence bugs (`ProvenanceTensor.contract()` reversing relation order; `approve-principle` failing to update `CONSTITUTION.md` YAML frontmatter; `task.is_lease_expired()` raising naive-vs-aware `TypeError`) escaped unit tests that only tested symmetric inputs (`('knows', 'knows')`) or helper functions in isolation.
4. **Un-Gated Static & Packaging Regressions:** `ty check` reported 49 diagnostics, `ruff format --check` failed on 25 files, and `algebrax` + `mappingtools` were duplicated into core `dependencies` while five documents asserted they were optional.

Passing `pytest` and `ruff check` alone is empirically insufficient as a release or ratification gate.

## Rationale

This process aligns directly with the Council Framework:

- **Empiricism (Bacon):** System truth and executable tool verification supersede agent prose and self-reported checklists.
- **Falsifiability (Popper):** Every external integration, algebraic law, and persistence round-trip must be tested with inputs designed to break naive assumptions (asymmetric relations, real SDK signatures, round-trip reloads, crash/error paths).
- **Containment (Maharal):** Optional extras (`[mcp]`, `[algebra]`, `[embeddings]`, `[gemini]`) and CLI binary boundaries (`tur` vs `tur-adm` vs `tur-mcp`) must be verified in clean-room environments so boundary leaks fail loudly.
- **Symmetry (Noether):** Proposal frontmatter, metadata tables, `docs/proposals/index.md`, `docs/reviews/index.md`, and `EP-0002-roadmap.md` must maintain a single consistent status truth.

## Specification

### 1. Separation of Author and Ratifier (Anti-Self-Ratification)

1. A manifestation or harness that authors an EP implementation **must not** unilaterally mark its own Council review `ratified` or promote an EP from `Implemented` to `Final`.
2. Ratification requires either:
   - An independent audit by a distinct session/manifestation (or human Architect) executing fresh empirical checks against the committed code, **or**
   - Explicit human Architect sign-off after all mechanical release gates in Section 2 pass.
3. Every `REV-XXXX` report must cite the exact commit SHA(s) audited, the exact commands run, and verbatim tool results. Claims without tool output are invalid.

### 2. Mandatory Mechanical Release Gates

No EP may transition to `Final` and no release tag may be cut unless all six mechanical gates pass with exit code `0`:

| Gate | Command | Required Outcome |
| :--- | :--- | :--- |
| **Test Suite** | `uv run pytest` | 0 failures; 0 unexpected `WARNING`/`ERROR` logs from swallowed test-double exceptions |
| **Linter & Complexity** | `uv run ruff check src/ tests/` and `uv run ruff check --select C901 src/` | 0 violations |
| **Formatting** | `uv run ruff format --check src/ tests/` | 0 files requiring reformatting |
| **Static Type Check** | `uv run ty check src/ tests/` | 0 errors |
| **Docs Build** | `uv run zensical build` | 0 broken links or missing-page warnings |
| **EP Metadata Validation** | `uv run python .agents/skills/enhancement-proposals/scripts/validate_ep.py --all` | 0 schema or status-consistency failures |

### 3. External SDK Boundary & Falsification Testing Rules

1. **No Un-Specced Mocks on External SDKs:** Tests targeting third-party SDK objects (including `mcp.server.mcpserver.Context`, `mcp.server.session.ServerSession`, `algebrax.*`, `onnxruntime.*`, and `google.genai.*`) must use `unittest.mock.create_autospec(..., instance=True)` or real SDK instances so attribute renames and signature changes fail tests immediately.
2. **Async Coroutine Fidelity:** Async methods must be mocked with `AsyncMock` (never synchronous `MagicMock`).
3. **Asymmetric & Round-Trip Falsification:**
   - Non-commutative / ordered operations (e.g., tensor contraction, graph composition) must include asymmetric test cases.
   - Algebraic laws claimed by an EP (commutativity, associativity, idempotency, confluence) must have explicit property/order-permutation tests.
   - Persistence features (`save_constitution`, `MemoryManager`, migrations, SQLite state) must include full write-then-reload round-trip tests verifying the production loader reads back every written field.

### 4. Clean-Room Optional-Extra Isolation Matrix

Before tagging a release or ratifying an EP that introduces or touches an optional extra (`[mcp]`, `[algebra]`, `[embeddings]`, `[gemini]`):

1. Core package metadata (`pyproject.toml` `[project].dependencies`) must be audited against `[project.optional-dependencies]` so no optional dependency is duplicated into core `dependencies`.
2. Core unit tests and CLI entrypoints (`tur --help`, `tur-adm --help`) must be verified in a clean virtual environment **without** `[mcp]` or `[algebra]` installed, proving graceful degradation and binary isolation.

### 5. Metadata & Index Consistency Invariant

Any commit that changes an EP status or adds a Council review must atomically synchronize:

1. YAML frontmatter `status:` and Markdown metadata table `**Status**` inside `docs/proposals/EP-XXXX-*.md` (plus `**Updated**` and `## Change Log`).
2. `docs/proposals/index.md` status column.
3. `docs/reviews/index.md` (all reviews indexed there; `zensical.toml` maps `"Audits & Reviews" = "reviews/index.md"`).
4. `docs/proposals/EP-0002-roadmap.md` when milestone status changes.

## Backwards Compatibility

This is a Process EP governing development, review, and release workflows. It introduces no breaking runtime changes to Tur's CLI, MCP server, or storage formats. Existing `REV-*` and `EP-*` documents with status or link drift will be brought into compliance during the `REV-0014` remediation waves.

## How to Teach This / Documentation Plan

- Register `EP-0050` in `docs/proposals/index.md` and `zensical.toml`.
- Reference the mandatory mechanical gates in `STYLEGUIDE.md` and `.agents/skills/enhancement-proposals/references/ep-lifecycle-and-validation.md`.
- Add CI workflow checks enforcing Sections 2 and 4 on pull requests and release branches.

## Reference Implementation

- Audit motivation and baseline metrics: [REV-0014](../reviews/REV-0014-post-v0.17.0-council-audit.md)
- EP validation script: `.agents/skills/enhancement-proposals/scripts/validate_ep.py`
- Static typing & formatting configuration: `pyproject.toml` (`ruff`, `ty`, `pytest`)

## Rejected Ideas

1. **Relying on Reviewer Diligence Alone (No Mechanical Gates):** Rejected. `REV-0009`..`REV-0013` demonstrated that prose checklists without enforced `ty check`, `autospec=True`, and clean-room extra tests fail silently under rapid iteration.
2. **Folding These Rules Into a One-Off Bug-Fix EP:** Rejected. Bug remediation belongs to existing EPs under `REV-0014`; permanent governance rules belong in a dedicated Process EP in the `0050–0099` range.
3. **Mandating Full Live End-to-End LLM Calls in Every Unit Test:** Rejected. Violates Shannon/Steward efficiency and offline determinism. `create_autospec` against installed SDK classes plus real SQLite/filesystem round-trip tests catch API drift deterministically without network or API keys.

## Open Questions

- [ ] Should CI enforce `uv run ty check` on both `src/` and `tests/` immediately, or gate `src/` strictly first while migrating legacy test fixtures?
- [ ] Should `validate_ep.py` be extended to automatically verify YAML frontmatter `status` matches both the EP metadata table and `docs/proposals/index.md`?

## Change Log

* **2026-12-14:**
    * Initial Draft prompted by the `REV-0014` Council audit.
