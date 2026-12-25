---
title: "feat: orchestral v2 — hardened agentic backend, OpenRouter Broadcast telemetry, and glanceable public scorecard"
type: feat
date: 2026-12-23
artifact_contract: ce-unified-plan/v1
artifact_readiness: implementation-ready
product_contract_source: ce-plan-bootstrap
execution: code
---

# feat: orchestral v2 — hardened agentic backend, OpenRouter Broadcast telemetry, and glanceable public scorecard

## Goal Capsule

- **Objective:** Reposition `orchestral` as the open-source, self-hostable code-benchmark counterpart to Perplexity's closed-source WANDR ("Collaboration beats routing"): harden the agentic evaluation backend around a fixed 10-task real-repo suite, verified sandbox isolation, pluggable Pi Agent and OpenCode workers, official OpenRouter SDK alignment, and OpenRouter Broadcast telemetry stored in Cloudflare D1/R2 — while trimming the heavy Observatory UI down to a glanceable public scorecard, benchmark graph, auto-updating Wrapped-style showcase cards, and an optional 5-second landing clip.
- **Authority hierarchy:** `AGENTS.md` > `docs/solutions/publish-surface-evidence-contract.md` and `docs/solutions/validation-contracts.md` > this plan > child runbooks (`docs/hosted-observatory.md`, `demo/README.md`).
- **Stop conditions:** Halt any slice that leaks holdout sets, benchmark answer keys, raw prompt/completion bodies, or credentials to public routes, R2, D1, or git-tracked `data/public/`; halt any publish/card change whose rank denominator or cost basis diverges from `orchestral/web/state.py`.

## Product Contract

### Summary

`orchestral` v1 proved the harness works across 1,618 historical runs (1,367 finished, 1,011 passed, 67 pairings, `$23.66` total spend as of snapshot `f82323b`), but uneven task coverage (2 to 18 tasks per pairing), a heavy multi-view Observatory behind Cloudflare Access, and non-agentic single-shot worker gaps weaken both the benchmark signal and public shareability.

`orchestral` v2 fixes the core backend while simplifying the public surface:

- One locked 10-task real-repo benchmark suite (`v2-core-10`) combining `v3` bugfix/feature-gap tasks and WANDR-shaped `v4-wide` wide-decomposition tasks, kept strictly separate from archived `v1` data.
- Verified isolated sandbox preflight plus parity between OpenCode and Pi Agent (`@earendil-works/pi-coding-agent`) workers behind the same containment contract.
- Official OpenRouter SDK integration with generation/run trace metadata, paired with an OpenRouter Broadcast OTLP webhook receiver persisting scrubbed spans in Cloudflare D1 and R2.
- A trimmed, unauthenticated read-only public scorecard (`leaderboard.js`, `strip.js`, `cards.js`, `about.js`) backed by open scrubbed snapshots mirrored into `data/public/`, deterministic Wrapped-style showcase cards, and an optional 5-second animated landing clip instead of the 45-second launch video.

### Requirements

- **R1 (Fixed 10-task v2 benchmark suite):** Define one canonical 10-task pinned real-repo suite (`v2-core-10`) composed of 6 `tasks/v3-*.yaml` tasks and 4 `tasks/v4-wide-*.yaml` WANDR-shaped wide-decomposition tasks. Every pairing ranked on the v2 leaderboard must have complete 10/10 task coverage; legacy v1 runs remain archived and never mix into v2 rankings.
- **R2 (Verified isolated sandbox runtime):** Require `ORCHESTRAL_CODE_RUNTIME=isolated` (`orchestral/cubeexec.py`) to pass a deterministic preflight/conformance check before `v2-core-10` runs execute. Fail closed when sandbox isolation is unavailable — no silent host fallback for v2 suite runs.
- **R3 (Pluggable agentic workers — Pi Agent + OpenCode):** Extend `orchestral/agentexec.py` to support `@earendil-works/pi-coding-agent` alongside `opencode` behind the existing workspace-containment, pure-Python diff-harvest, fd-pinned transcript hashing, and oracle-tripwire contract, routing all inference through OpenRouter.
- **R4 (Official OpenRouter SDK alignment):** Adopt the official `openrouter` Python SDK (and `@openrouter/sdk` where TypeScript workers/scripts call OpenRouter directly) in `orchestral/openrouter.py` for typed routing, generation-ID capture, and exact cost telemetry. Preserve OpenRouter-proxied `perplexity/sonar-pro` research calls rather than introducing separate Perplexity keys or MCP servers.
- **R5 (OpenRouter Broadcast → Cloudflare D1/R2 telemetry):** Add an authenticated OTLP JSON webhook receiver (`POST /ingest/openrouter-broadcast`) in `infra/cloudflare/observatory/worker.js` verified by a dedicated secret (`OPENROUTER_BROADCAST_SECRET`). Recursively strip prompt/completion bodies before storage, persist normalized generation/cost/provider spans into a new `openrouter_broadcast_spans` D1 table (`infra/cloudflare/observatory/schema.sql`), and archive scrubbed batches to R2 (`broadcast/YYYY-MM-DD/<id>.json`).
- **R6 (Trim heavy Observatory UI while preserving all data tracking):** Remove noisy secondary views (`new.js`, `now.js`, `runs.js`, `run.js`, `compare.js`, `experiment.js`, `models.js`) from the public hosted bundle while keeping full run, call, and cost tracking intact in local SQLite, D1, R2, and CLI (`harness.py report`). Keep only the glanceable public scorecard (`leaderboard.js` + `ui/js/charts/strip.js`), Wrapped showcase cards (`cards.js` / `card.js`), and methodology (`about.js`).
- **R7 (Public read-only scorecard + open in-repo scrubbed data):** Serve the trimmed public scorecard and scrubbed aggregate JSON endpoints (`GET /`, `GET /api/meta`, `GET /api/leaderboard`, `GET /api/pairings`, `GET /api/cards.*`, `GET /api/card/*`) publicly without Cloudflare Access login while keeping `/ingest/*` and any raw/holdout endpoints strictly authenticated. Add a deterministic snapshot export writing scrubbed aggregates to `data/public/v2-leaderboard.json` and `data/public/v2-cards.json`.
- **R8 (Glanceable Wrapped showcase cards + optional 5-second landing clip):** Generate deterministic, always-current OpenRouter-Wrapped-style SVG/PNG showcase cards (headline scale, planner delta on identical worker, failure taxonomy, WANDR contrast/methodology) directly from `orchestral/web/state.py`, plus an optional 5-second animated H.264 landing clip rendered via `ffmpeg` replacing the 45-second launch video as the default share artifact.
- **R9 (Evidence & validation invariants):** Enforce both repository learnings: (a) every public card, export, and headline shares `state.py`'s exact eligibility predicate and all-runs cost basis and never passes model-authored text into public copy (`docs/solutions/publish-surface-evidence-contract.md`); (b) validators fail closed on unknown check names and dry-run stubs satisfy declared spec contracts (`docs/solutions/validation-contracts.md`).

### Actors

- **Benchmark Operator (Owner):** Runs `v2-core-10` suites locally or on the Linux runner, verifies sandbox health, configures OpenRouter Broadcast webhook secret, publishes `data/public/*` snapshots, and shares Wrapped cards.
- **External Reader / Hiring Manager (OpenRouter FDE / Dev Products):** Opens the unauthenticated public scorecard or views a Wrapped card and grasps the cost-per-pass story, sample sizes, and methodology in under 10 seconds.
- **Self-Hosting Developer:** Clones `orchestral`, runs `harness.py` with their own `OPENROUTER_API_KEY`, reproduces `v2-core-10` runs, and optionally mirrors Broadcast telemetry to their own Cloudflare Worker/D1/R2 stack.
- **Worker Agent (OpenCode / Pi Agent):** Runs inside a scratch workspace outside the repo tree (or isolated sandbox), edits code, and emits transcripts hashed and scanned by `agentexec.py`.

### Key Flows

- **F1 — Run and verify a `v2-core-10` cell:** Operator runs sandbox preflight (`doctor.py`), executes a pairing across all 10 tasks with OpenRouter SDK tracing (`run_id`, `task_id`, `role`, `suite=v2-core-10`), `cubeexec.py` runs isolated verification with verifier-owned test overlay, and local SQLite records run/call/cost rows.
- **F2 — OpenRouter Broadcast ingestion:** OpenRouter emits OTLP JSON generation spans to `POST /ingest/openrouter-broadcast` → Worker verifies `OPENROUTER_BROADCAST_SECRET`, rejects/strips prompt and completion bodies recursively, inserts normalized telemetry rows into D1 `openrouter_broadcast_spans`, and writes scrubbed batch JSON to R2 `broadcast/YYYY-MM-DD/<id>.json`.
- **F3 — Publish public scorecard and in-repo snapshot:** Operator runs `harness.py export --format public-snapshot` (producing `data/public/v2-leaderboard.json` and `data/public/v2-cards.json`) and `harness.py sync --push` (updating R2 snapshots for the public Worker). Both surfaces derive from the exact same `state.py` payloads.
- **F4 — Glanceable external read:** Unauthenticated visitor loads `GET /` on the hosted public domain, sees the `v2-core-10` Pareto strip chart and Wrapped cards immediately without login, and inspects archived v1 context only via explicit toggle/link.
- **F5 — Showcase card + 5-second clip generation:** `scripts/render-showcase-cards.py` consumes `data/public/v2-leaderboard.json` and `data/public/v2-cards.json` to emit deterministic SVG/PNG cards and an optional 5-second H.264 MP4 landing clip via `ffmpeg`.

### Scope Boundaries

**In scope:**
- Locking `v2-core-10` and isolating `v1` historical data.
- Sandbox preflight (`doctor.py`, `cubeexec.py`) and Pi Agent parity inside `agentexec.py`.
- Official `openrouter` Python SDK alignment in `orchestral/openrouter.py` (plus `@openrouter/sdk` reference in Pi Agent TS bridge if needed).
- OpenRouter Broadcast OTLP webhook receiver → Cloudflare D1 + R2.
- Trimming the public hosted UI bundle, opening read-only GET routes, and committing scrubbed `data/public/*.json` snapshots.
- Deterministic Wrapped-style SVG/PNG showcase cards + optional 5-second animated MP4 clip.

**Explicitly out of scope (30-day lock-in):**
- `open-computer` development (frozen until v2 public scorecard ships).
- X API posting automation (post manually).
- Separate Perplexity API billing or Perplexity MCP server (use OpenRouter → `perplexity/sonar-pro`).
- Vercel AI SDK (stick to official OpenRouter SDK + Pi Agent / OpenCode).
- Turning `tallyline` into a parallel build-in-public roadmap (use it strictly as the internal tracker).
- Full 45-second Remotion launch video (`demo/storyboard.md` remains archived; optional 5-second `ffmpeg` landing clip replaces it for v2).
- Storing raw prompt/completion bodies, answer keys, or holdout sets in D1, R2, or `data/public/`.

## Planning Contract

### Key Technical Decisions

- **KTD1 — Lock `v2-core-10` from existing `v3` + `v4-wide` specs (`Governs R1, R9`):**
  - *Decision:* Compose `v2-core-10` from 6 pinned `tasks/v3-*.yaml` tasks (`v3-boltons-barrellist-delete.yaml`, `v3-boltons-deep-merge.yaml`, `v3-boltons-jsonl-seek.yaml`, `v3-boltons-parseqsl-encoding.yaml`, `v3-mi-chunked-by.yaml`, `v3-mi-runs-of.yaml`) plus all 4 `tasks/v4-wide-*.yaml` tasks (`v4-wide-boltons-helpers.yaml`, `v4-wide-boltons-validate.yaml`, `v4-wide-mi-codecs.yaml`, `v4-wide-mi-filters.yaml`).
  - *Rationale:* Zero new fixture curation needed to start; combines single-module bugfixes with WANDR-shaped wide-decomposition tasks that directly test intra-task orchestrator→worker delegation. Legacy 1,618-run data stays tagged `v1` and excluded from `v2` rankings.
  - *Alternative rejected:* Allowing partial-coverage pairings onto the main leaderboard (recreates the 2-vs-18 task skew from v1).

- **KTD2 — Fail-closed sandbox preflight before `v2-core-10` runs (`Governs R2`):**
  - *Decision:* Gate `v2-core-10` suite execution on a passing `cubeexec.py` / `ORCHESTRAL_CODE_RUNTIME=isolated` health check inside `orchestral/doctor.py`. Non-isolated host execution requires explicit opt-out and stamps runs ineligible for the public v2 board.
  - *Rationale:* Preserves reproducibility and oracle integrity for public leaderboard claims; prevents silent environment drift from contaminating benchmark numbers.

- **KTD3 — Pi Agent behind existing `agentexec.py` containment contract (`Governs R3`):**
  - *Decision:* Add a `pi` backend adapter alongside `opencode` inside `orchestral/agentexec.py`, sharing the exact scratch-workspace layout, minimal env, fd-pinned transcript capture, pure-Python diff harvest, and oracle-tripwire scan.
  - *Rationale:* Avoids creating a second executor boundary; directly enables apples-to-apples Pi Agent vs OpenCode bakeoffs on identical OpenRouter models.
  - *Note:* Per `agentexec.py`'s existing containment documentation, non-Docker CLI children remain measurement harnesses (not privilege boundaries); pairing them with isolated sandbox runs satisfies `R2`.

- **KTD4 — Official `openrouter` Python SDK with trace metadata tagging (`Governs R4, R5`):**
  - *Decision:* Move `orchestral/openrouter.py` onto the official `openrouter` Python SDK (auto-generated from OpenRouter's OpenAPI spec, sync + async support), stamping `run_id`, `task_id`, `role`, and `suite=v2-core-10` metadata on every request so OpenRouter Broadcast OTLP spans join cleanly back to `runs` and `calls`.
  - *Rationale:* Eliminates hand-rolled schema drift, ensures day-one OpenRouter model/parameter support, captures authoritative generation IDs and exact costs, and dogfoods OpenRouter's first-party ecosystem.
  - *Alternative rejected:* Adding Vercel AI SDK or keeping ad-hoc HTTP-only wrappers without Broadcast correlation metadata.

- **KTD5 — Cloudflare D1 + R2 as OpenRouter Broadcast destination (`Governs R5`):**
  - *Decision:* Use OpenRouter Broadcast's native generic Webhook / OTLP JSON destination aimed at `POST /ingest/openrouter-broadcast` on the existing Cloudflare Worker (`infra/cloudflare/observatory/worker.js`), authenticated with a dedicated `OPENROUTER_BROADCAST_SECRET` Bearer/signature header. Strip all prompt/completion/input/output body fields recursively before writing normalized rows to D1 `openrouter_broadcast_spans` and scrubbed batches to R2 `broadcast/YYYY-MM-DD/<id>.json`.
  - *Rationale:* Zero Datadog bill, reuses the existing Cloudflare Worker + D1 (`orchestral-runs`) + R2 (`orchestral-artifacts`) infrastructure, and keeps provider-verified cost/latency telemetry reconciled alongside harness-recorded `calls`.
  - *Alternative rejected:* Sending benchmark logs to Datadog SaaS (paid external dependency, poorer self-host story) or bypassing D1/R2 entirely (loses authoritative provider-side span reconciliation).

- **KTD6 — Trim public hosted UI while preserving 100% of backend data (`Governs R6, R7`):**
  - *Decision:* Build a trimmed public SPA shell (`ui/app.html`, `ui/js/router.js`, `ui/js/main.js`) exposing only `leaderboard` (with `charts/strip.js`), `cards`/`card`, and `about`, while retiring `new.js`, `now.js`, `runs.js`, `run.js`, `compare.js`, `experiment.js`, and `models.js` from the hosted public bundle (local dev server and CLI retain full data inspection). Update Worker auth boundary so `GET /` and allowlisted `GET /api/*` aggregate endpoints serve HTTP 200 without Cloudflare Access login, while `/ingest/*` remains strictly authenticated (Access service token JWT for `/ingest/run|state`, `OPENROUTER_BROADCAST_SECRET` for `/ingest/openrouter-broadcast`).
  - *Rationale:* External visitors need to understand the benchmark in 5 seconds, not navigate 11 internal operator views. Zero data is deleted from SQLite, D1, or R2.

- **KTD7 — Deterministic in-repo scrubbed snapshots + Wrapped cards + optional 5s clip (`Governs R7, R8, R9`):**
  - *Decision:* Add `harness.py export --format public-snapshot` to emit scrubbed `data/public/v2-leaderboard.json` and `data/public/v2-cards.json`. Render deterministic SVG/PNG OpenRouter-Wrapped-style cards and an optional 5-second H.264 MP4 landing clip (`ffmpeg`) purely from those JSON files (never from raw transcripts or model-authored strings).
  - *Rationale:* Honors `docs/solutions/publish-surface-evidence-contract.md` by construction, makes open benchmark data inspectable directly inside GitHub, and turns every new `v2-core-10` run into instant shareable graphics with zero manual design work.

### Architecture & Boundaries

```text
OpenRouter API (via official `openrouter` SDK; tagged run_id/task_id/role/suite)
   │                                           │
   │ inference + gen_id                        │ OpenRouter Broadcast (OTLP JSON webhook)
   ▼                                           ▼
Local / Linux Runner                    Cloudflare Worker (obs.shippedit.dev)
  ├─ agentexec.py (opencode | pi)         ├─ POST /ingest/openrouter-broadcast (secret-gated, body-stripped)
  ├─ cubeexec.py (isolated sandbox)       ├─ POST /ingest/run|state (Access JWT service-token gated)
  ├─ runs/index.db (full local ledger)    ├─ D1: runs, calls, annotations, openrouter_broadcast_spans
  ├─ harness.py sync --push ─────────────►├─ R2: api/*.json, broadcast/YYYY-MM-DD/*.json
  └─ harness.py export --format           └─ PUBLIC GET /, /api/{meta,leaderboard,pairings,cards.*,card/*}
       public-snapshot                          └─ Trimmed UI: leaderboard + strip + cards + about
        ├─ data/public/v2-leaderboard.json
        ├─ data/public/v2-cards.json
        └─ scripts/render-showcase-cards.py ──► SVG/PNG Wrapped cards + optional 5s MP4 (ffmpeg)
```

Strict privacy/security boundaries:
- **Never public, never in D1/R2/`data/public/`:** `input_json`, `output_json`, `call_previews`, prompt/completion bodies from Broadcast spans, answer keys, `test_files` oracles, holdout runs, API keys, service tokens.
- **Public read-only allowlist:** Only exact aggregate keys declared in `infra/cloudflare/observatory/keys.js` and `data/public/v2-*.json` are served without authentication.
- **Model-authored text exclusion:** Public cards and headlines use only derived numbers, task/model slugs, and templated labels — never `judge_reasoning`, `description`, or plan summaries.

### Sequencing & Dependencies

1. **U1** (`v2-core-10` suite & v1/v2 separation) — foundation; unblocks U3, U5, U6.
2. **U2** (Sandbox preflight & Pi Agent + OpenCode parity) — independent of U4/U5; can run in parallel with U3 once U1 starts.
3. **U3** (Official OpenRouter SDK + trace metadata) — enables clean span correlation for U4.
4. **U4** (OpenRouter Broadcast → Cloudflare D1/R2) — depends on U3 metadata contract; independent of U5 UI trimming.
5. **U5** (Public read-only scorecard, trimmed UI, `data/public/` export) — depends on U1 schema separation; coordinates cleanly with U4 in `worker.js`.
6. **U6** (Wrapped showcase cards + optional 5s MP4 clip) — depends on U5 `data/public/v2-*.json` schema.

Recommended execution order: `U1 -> (U2 || U3) -> U4 -> U5 -> U6`.

### Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| OpenRouter Broadcast webhook sends prompt/completion bodies by default | Raw prompts or oracle-adjacent context land in D1/R2 | Recursive body-key strip + explicit column allowlist inside `worker.js` before D1/R2 write; reject oversized/malformed payloads; cover with unit tests using adversarial OTLP fixtures. |
| Opening `obs.shippedit.dev` publicly accidentally exposes `/ingest/*` or raw `runs/*` artifacts | Unauthorized writes or leaked run artifacts | Split Cloudflare Access policy carefully (bypass only allowlisted read-only GET paths) AND enforce fail-closed path + auth checks directly inside `worker.js` with negative tests in `public-boundary.test.js`. |
| Official `openrouter` SDK version changes or lacks a parameter used by `openrouter.py` | Broken retries, `:batch`, or cost capture | Keep a thin adapter seam inside `orchestral/openrouter.py`; retain characterization tests in `tests/test_cost_truth.py` before switching callers. |
| Pi Agent CLI behaves differently from OpenCode under scratch `HOME`/`XDG_*` env | Unfair benchmark comparison or silent hang | Run both through `agentexec.py` timeout/pgid-kill and identical minimal env; verify both with deterministic fake-CLI tests before live runs. |
| `v2-core-10` cost exceeds budget when running full pairing matrices | Unexpected OpenRouter spend | Enforce per-cell and per-suite budget caps via `orchestral/budget.py`; start with 2–3 reference pairings before expanding. |
| Card metrics diverge from public leaderboard denominators | Contradictory public claims (violates `publish-surface-evidence-contract.md`) | Single source of truth: both cards and `data/public/*.json` serialize from the same `state.py` payload functions and assert identical rank/cost/sample values in tests. |

## Implementation Units

### U1. Fixed 10-task `v2-core-10` suite & v1/v2 separation

- **Goal:** Lock the canonical 10-task pinned real-repo benchmark suite (`v2-core-10`) and enforce strict separation between legacy `v1` runs and `v2` leaderboard rankings.
- **Covers:** `R1`, `R9`
- **Files:**
  - `groups.yaml`
  - `tasks/v3-boltons-barrellist-delete.yaml`
  - `tasks/v3-boltons-deep-merge.yaml`
  - `tasks/v3-boltons-jsonl-seek.yaml`
  - `tasks/v3-boltons-parseqsl-encoding.yaml`
  - `tasks/v3-mi-chunked-by.yaml`
  - `tasks/v3-mi-runs-of.yaml`
  - `tasks/v4-wide-boltons-helpers.yaml`
  - `tasks/v4-wide-boltons-validate.yaml`
  - `tasks/v4-wide-mi-codecs.yaml`
  - `tasks/v4-wide-mi-filters.yaml`
  - `orchestral/web/state.py`
  - `orchestral/coverage.py`
- **Test files:**
  - `tests/test_v2_suite_parity.py` (new)
  - `tests/test_code_task.py` (existing)
- **Patterns to follow:** Existing `groups.yaml` group definitions; fail-closed validation and dry-run stub contracts in `docs/solutions/validation-contracts.md`.
- **Test scenarios:**
  - `v2-core-10` resolves to exactly 10 unique task YAML specs (6 `v3-*`, 4 `v4-wide-*`) and every spec passes `harness.py validate`.
  - A pairing with 9/10 completed `v2-core-10` tasks is marked ineligible (`low_sample` / incomplete) on the v2 leaderboard, never ranked alongside 10/10 pairings.
  - Legacy `v1` runs never appear in `v2-core-10` raw pass rate, macro pass rate, or cost-per-pass totals.
- **Verification:** `python3 harness.py validate` on all 10 specs and targeted `unittest` run of `tests/test_v2_suite_parity.py` and `tests/test_code_task.py`.

### U2. Sandbox preflight & Pi Agent + OpenCode worker parity

- **Goal:** Guarantee isolated sandbox health before `v2-core-10` runs and add `@earendil-works/pi-coding-agent` as a first-class worker backend beside `opencode`.
- **Covers:** `R2`, `R3`
- **Files:**
  - `orchestral/agentexec.py`
  - `orchestral/cubeexec.py`
  - `orchestral/doctor.py`
  - `orchestral/runner.py`
  - `opencode.json`
- **Test files:**
  - `tests/test_agentexec.py` (existing)
  - `tests/test_agentic_runner.py` (existing)
  - `tests/test_sandbox_preflight.py` (new)
- **Patterns to follow:** Existing fd-pinned transcript capture, pure-Python diff harvest (no `git` invoked inside untrusted workspaces), minimal env, and oracle-tripwire scan in `orchestral/agentexec.py`.
- **Test scenarios:**
  - `doctor.py` sandbox preflight succeeds with a healthy isolated stub and exits nonzero (fail closed) when `ORCHESTRAL_CODE_RUNTIME=isolated` is unreachable or unconfigured.
  - `runner.py` refuses to mark a `v2-core-10` run eligible when executed without verified sandbox isolation.
  - Pi Agent adapter runs inside an external scratch workspace, records transcript via pre-opened descriptor, harvests diffs in pure Python, enforces timeout/pgid termination, and triggers the oracle tripwire if an absolute oracle path appears in output.
  - Unknown worker backend names fail closed with a clear error rather than falling back to `opencode`.
- **Verification:** Run `tests/test_agentexec.py`, `tests/test_agentic_runner.py`, and `tests/test_sandbox_preflight.py` cleanly with zero skips.

### U3. Official OpenRouter SDK alignment & generation-ID tagging

- **Goal:** Align `orchestral/openrouter.py` to the official `openrouter` Python SDK and stamp deterministic correlation metadata on every call for OpenRouter Broadcast reconciliation.
- **Covers:** `R4`, `R5`
- **Files:**
  - `pyproject.toml`
  - `orchestral/openrouter.py`
  - `orchestral/costs.py`
  - `orchestral/logger.py`
- **Test files:**
  - `tests/test_cost_truth.py` (existing)
  - `tests/test_openrouter_sdk.py` (new)
- **Patterns to follow:** Existing `pricing_source` and `api_cost_usd` tracking in `orchestral/costs.py` and `cf.py` `CALL_COLUMNS`; keep `perplexity/sonar-pro` research calls routed through the same OpenRouter client seam.
- **Test scenarios:**
  - Official `openrouter` SDK client serializes model, messages, provider routing, and trace metadata (`run_id`, `task_id`, `role`, `suite`) on every request without leaking API keys into logs.
  - Generation ID and authoritative cost from OpenRouter response populate `calls` accurately; missing cost fields fall back explicitly with accurate `pricing_source`.
  - Research helper call to `perplexity/sonar-pro` works through the same SDK client without requiring any separate Perplexity credential.
- **Verification:** Run `tests/test_cost_truth.py` and `tests/test_openrouter_sdk.py` plus `ruff` and `mypy` checks on modified Python modules.

### U4. OpenRouter Broadcast OTLP webhook receiver → Cloudflare D1 & R2

- **Goal:** Capture provider-side OpenRouter Broadcast OTLP JSON telemetry directly into Cloudflare D1 and R2 with strict body-stripping and authentication.
- **Covers:** `R5`
- **Files:**
  - `infra/cloudflare/observatory/schema.sql`
  - `infra/cloudflare/observatory/worker.js`
  - `infra/cloudflare/observatory/keys.js`
  - `infra/cloudflare/observatory/wrangler.toml`
  - `docs/hosted-observatory.md`
- **Test files:**
  - `infra/cloudflare/observatory/test/broadcast.test.js` (new)
- **Patterns to follow:** Existing `FORBIDDEN_KEYS` recursive rejection, parameterized D1 inserts, explicit column allowlists, and `keys.js` path validation in `infra/cloudflare/observatory/worker.js`.
- **Test scenarios:**
  - `POST /ingest/openrouter-broadcast` rejects missing or wrong `OPENROUTER_BROADCAST_SECRET` with HTTP 401/403 before parsing payload.
  - Valid OTLP JSON batch extracts normalized span fields (`trace_id`, `span_id`, `generation_id`, `run_id`, `task_id`, `suite`, `model`, `provider`, `input_tokens`, `output_tokens`, `cost_usd`, `latency_ms`, `status_code`, `received_at`) into D1 `openrouter_broadcast_spans` and writes scrubbed batch JSON to R2 `broadcast/YYYY-MM-DD/<id>.json`.
  - Prompt/completion/message body keys (`gen_ai.prompt`, `gen_ai.completion`, `input`, `output`, `input_json`, `output_json`, `messages`) are stripped recursively and never appear in D1 rows or archived R2 objects.
  - Duplicate span deliveries are idempotent (upsert/ignore on `span_id` primary key).
  - Reconciliation query documented in `docs/hosted-observatory.md` joins `openrouter_broadcast_spans` against `calls` to flag cost or token drift.
- **Verification:** Run Node/Worker unit tests (`infra/cloudflare/observatory/test/broadcast.test.js`) and validate `schema.sql` cleanly against local SQLite/D1.

### U5. Public read-only scorecard, trimmed Observatory UI & in-repo scrubbed data

- **Goal:** Simplify the hosted public UI to the glanceable scorecard + cards + methodology, open read-only aggregate routes publicly without Access login, and export scrubbed snapshots to `data/public/`.
- **Covers:** `R6`, `R7`, `R9`
- **Files:**
  - `ui/app.html`
  - `ui/js/router.js`
  - `ui/js/main.js`
  - `ui/js/views/leaderboard.js`
  - `ui/js/views/cards.js`
  - `ui/js/views/about.js`
  - `infra/cloudflare/observatory/worker.js`
  - `orchestral/cf.py`
  - `orchestral/export.py`
  - `data/public/` (new directory for `v2-leaderboard.json` and `v2-cards.json`)
- **Test files:**
  - `infra/cloudflare/observatory/test/public-boundary.test.js` (new)
  - `tests/test_public_snapshot_export.py` (new)
  - `tests/test_copy_rules.py` (existing)
- **Patterns to follow:** Existing `ui/js/charts/strip.js` and `ui/tokens.css` paper theme; existing `FORBIDDEN_KEYS` scrub boundary in `orchestral/cf.py`; `docs/solutions/publish-surface-evidence-contract.md`.
- **Test scenarios:**
  - Public hosted router serves `leaderboard`, `cards`, `card`, and `about` cleanly and removes operator-only views (`new`, `now`, `runs`, `run`, `compare`, `experiment`, `models`) from public navigation without breaking local full mode.
  - Worker allows unauthenticated `GET` only on `/`, static assets, and allowlisted aggregate `/api/*` keys (`meta`, `leaderboard`, `pairings`, `cards.*`, `card/*`), while rejecting unauthenticated `/ingest/*`, non-GET methods, and unsafe/raw run keys (HTTP 401/403/400/501).
  - `harness.py export --format public-snapshot` writes deterministic, scrubbed `data/public/v2-leaderboard.json` and `data/public/v2-cards.json` containing zero API keys, host paths, model-authored text, or holdout rows.
  - Exported `v2-leaderboard.json` matches `state.py`'s exact rank denominator and all-runs cost basis.
- **Verification:** Run `public-boundary.test.js`, `tests/test_public_snapshot_export.py`, and `tests/test_copy_rules.py`.

### U6. Glanceable Wrapped showcase cards & optional 5-second landing clip

- **Goal:** Generate always-current OpenRouter-Wrapped-style SVG/PNG showcase cards and an optional 5-second animated MP4 landing clip directly from scrubbed `data/public/*.json` snapshots.
- **Covers:** `R8`, `R9`
- **Files:**
  - `orchestral/web/render.py`
  - `orchestral/shots.py`
  - `scripts/render-showcase-cards.py` (new)
  - `demo/README.md`
- **Test files:**
  - `tests/test_showcase_cards.py` (new)
  - `tests/test_brand_assets.py` (existing)
- **Patterns to follow:** Paper theme tokens (`ui/tokens.css`: `Instrument Sans` + `IBM Plex Mono`), brand marks in `ui/brand/`, muted-complete caption rules from `demo/storyboard.md`, and `docs/solutions/publish-surface-evidence-contract.md`.
- **Test scenarios:**
  - Generator produces 4 deterministic SVG/PNG cards (headline scale, planner delta on same worker, failure taxonomy, WANDR/methodology card) solely from `data/public/v2-leaderboard.json` and `data/public/v2-cards.json`.
  - Adversarial input containing model-authored strings (`judge_reasoning`, `description`, HTML/script tags) is never rendered onto any card.
  - Card dollar amounts and run counts always come from the same population basis (all runs, never mixing finished-run spend with all-runs count).
  - Optional `--clip` flag renders a silent, captioned, H.264 `yuv420p` `faststart` MP4 between 4.5s and 5.5s via `ffmpeg`, verified with `ffprobe`.
  - Output stays reproducible when run twice with identical snapshot input.
- **Verification:** Run `tests/test_showcase_cards.py` and `tests/test_brand_assets.py`, plus `ffprobe` check when `--clip` is executed.

## Verification Contract

- **Python unit & contract tests:** `.venv/bin/python -m unittest tests/test_v2_suite_parity.py tests/test_sandbox_preflight.py tests/test_agentexec.py tests/test_agentic_runner.py tests/test_cost_truth.py tests/test_openrouter_sdk.py tests/test_public_snapshot_export.py tests/test_showcase_cards.py tests/test_copy_rules.py tests/test_brand_assets.py`
- **Python static checks:** `.venv/bin/ruff check orchestral scripts tests` and `.venv/bin/mypy orchestral`
- **Spec integrity:** `.venv/bin/python harness.py validate` on all `v2-core-10` specs
- **Cloudflare Worker tests:** `node --test infra/cloudflare/observatory/test/*.test.js`
- **D1 schema syntax check:** `sqlite3 :memory: < infra/cloudflare/observatory/schema.sql`
- **Negative privacy check:** Verify zero occurrences of `input_json`, `output_json`, `gen_ai.prompt`, `gen_ai.completion`, or API key prefixes in generated `data/public/*.json`, R2 Broadcast archives, and rendered cards.
- **Live smoke (operator-run when secrets/sandbox are active):** Execute `POST /ingest/openrouter-broadcast` test ping from OpenRouter Settings → Observability → Broadcast and confirm one scrubbed row lands in D1 `openrouter_broadcast_spans`; confirm public GET returns HTTP 200 without Access login while `/ingest/*` rejects unauthenticated requests.

## Definition of Done

- All 6 units (`U1`–`U6`) implemented with passing automated tests in the Verification Contract and zero new lint/type warnings.
- `v2-core-10` suite locked cleanly and isolated from archived `v1` baseline runs.
- OpenRouter Broadcast webhook verified end to end into D1 `openrouter_broadcast_spans` + R2 `broadcast/` with prompt/completion bodies stripped.
- Public read-only scorecard serves cleanly without Access login while `/ingest/*` and raw artifacts stay strictly gated.
- Scrubbed `data/public/v2-leaderboard.json` and `data/public/v2-cards.json` exported from `state.py` with zero leaked secrets or model-authored text.
- Deterministic Wrapped-style SVG/PNG showcase cards (and optional 5-second MP4 clip) verified against the exact leaderboard evidence basis.
- `ROADMAP.md` and `docs/hosted-observatory.md` updated to reflect shipped v2 surfaces.

## Sources & Research

- **Perplexity WANDR & intra-task collaboration (2026):**
  - WANDR ("Wide ANd Deep Research", July 2026, arXiv) — open-source research benchmark verifying cited URLs programmatically on wide discovery + deep investigation.
  - Perplexity follow-up study, *"Collaboration beats routing"* (December 2026) — argues intra-task orchestrator→worker delegation outperforms whole-task routing on long trajectories, motivating `orchestral` v2's `v4-wide` code-decomposition tasks and planner-delta showcase card.
- **OpenRouter Broadcast (OTLP / Webhook export, 2026):**
  - Official OpenRouter Broadcast documentation (`Settings > Observability > Broadcast`) — native Datadog integration and generic OTLP JSON HTTP webhook destination with custom authentication headers.
- **Official OpenRouter & Pi Agent SDKs (2026):**
  - Official OpenRouter Python SDK (`openrouter`) and TypeScript SDK (`@openrouter/sdk`), auto-generated from OpenRouter's OpenAPI spec.
  - Pi Coding Agent (`@earendil-works/pi-coding-agent`) with programmatic `AuthStorage` / `ModelRegistry` OpenRouter provider support.
- **Internal repository references & learnings:**
  - `docs/solutions/publish-surface-evidence-contract.md` — rank denominator parity, matching cost/run population basis, exclusion of model-authored text.
  - `docs/solutions/validation-contracts.md` — fail-closed unknown check validation and dry-run stub contract satisfaction.
  - `orchestral/agentexec.py` — non-Docker CLI containment posture, fd-pinned transcript hashing, pure-Python diff harvest.
  - `infra/cloudflare/observatory/worker.js` & `infra/cloudflare/observatory/wrangler.toml` — existing Access-gated Worker + R2 + D1 mirror architecture.
  - `demo/storyboard.md` & `demo/README.md` — paper-theme tokens, caption rules, and `ffmpeg` pipeline specs.
