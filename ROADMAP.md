# orchestral Roadmap

**Program index:** [`docs/plans/2026-10-05-001-docs-program-roadmap-plan.md`](docs/plans/2026-10-05-001-docs-program-roadmap-plan.md)
— Now/Next/Later units (U-IDs) with per-unit status, evidence, and links to
every child plan. This file stays the prose orientation and Tallyline-sync
checklist; that file is the detailed unit ledger.

**What this is:** an eval harness for orchestrator→worker model pairs over
OpenRouter — does a cheap planner plus cheap workers produce frontier-quality
output at a fraction of the cost?

Last updated: 2026-12-19. The program index preserves the older workstreams
and records current priorities and open questions.

What runs where, and how to check it, is in [`docs/infra.md`](docs/infra.md).
Open questions that are not roadmap units live in the
[issue tracker](https://github.com/duketopceo/orchestral/issues).

## Shipped

- [x] Core harness: YAML specs, plan → delegate → assemble, per-pair scoring and cost metering.
- [x] Anti-gaming stack (DUK-24): spec anchors, holdout set, resolved audit gate, tautology detection.
- [x] Observatory SPA: universal story cards, decisions-engine judge, adversarial SQL suite.
- [x] Isolated execution: CubeSandbox (E2B-compatible) adapter — same test, twice, isolated.
- [x] Fail-closed publication: scrubbed payloads both directions; the benchmark answer key never publishes.
- [x] Spec self-check: a spec's references must pass their own grading.
- [x] **v3 task family machinery** (`docs/v3-task-family.md`): pinned real-repo fixtures (`fixtures/registry.yaml` → fetch/check/lock), staged in-sandbox, graded by a declared `verify.command` with a verifier-owned `test_files` oracle overlay. No guest network — deps ride a staged `wheelhouse/`.
- [x] Since 2026-09-30: Inspect AI eval-log export (`export --format inspect`, #166), measured provider telemetry in the model catalog (#167), pairing-leaderboard macro-averaged pass rate (#164), Pareto frontier marker (#168) and METR-style time-horizon fit (#169), multi-model judge + embedding comparison (`cluster`, #176), honest outcome taxonomy in the observatory (#183), agent quickstart (`docs/agent-quickstart.md`, #182), and the negative-diff code-reduction program (#172, #173, #177, #185 — `docs/analysis/`). Per-unit status lives in the program index above.
- [x] Wide-task member attribution (#198) and completed study records: Argon vs GLM ([#200](https://github.com/duketopceo/orchestral/issues/200)) and the frontier bakeoff ([#201](https://github.com/duketopceo/orchestral/issues/201)).
- [x] Model-study issue form (#206) and opt-in full hosted sync after terminal runs (#207). Sync remains best-effort; failures stay dirty.
- [x] Planner fix: accept a top-level JSON list as the orchestrator plan (#211).
- [x] Sandbox egress check: `doctor` proves sandbox egress closed before oracle runs (#223).
- [x] Reproducible dated model roster with standard-tier pins (#224).
- [x] Stats output tokens per pass and cost basis reporting (#225).
- [x] **v2 backend & public scorecard foundations** (`docs/plans/2026-12-23-001-feat-orchestral-v2-backend-and-public-scorecard-plan.md`): fixed 10-task `v2-core-10` suite, fail-closed sandbox preflight, Pi Agent (`pi`) worker adapter, official `openrouter` SDK seam + Broadcast trace metadata, OpenRouter Broadcast OTLP webhook → Cloudflare D1/R2, trimmed public scorecard UI + `PUBLIC_MODE` Worker boundary, `export --format public-snapshot`, and deterministic Wrapped SVG showcase cards (`scripts/render-showcase-cards.py`).

## Next (priority order)

- [ ] **Make comparisons reproducible:** pin and record serving providers ([#179](https://github.com/duketopceo/orchestral/issues/179)). Label earlier unpinned comparisons accordingly rather than attributing every difference to the model. Assess the draft judge-resampling plan to measure disagreement; repeated verdicts are not proof of truth.
- [ ] **Run focused, capped model studies:** verify current routes and prices, then smoke Particle-1 ([#202](https://github.com/duketopceo/orchestral/issues/202)) and Liquid decision models ([#199](https://github.com/duketopceo/orchestral/issues/199)). Scope the small Liquid text worker to suitable tasks ([#203](https://github.com/duketopceo/orchestral/issues/203)); verify Qwen routes ([#205](https://github.com/duketopceo/orchestral/issues/205)). Carbon remains gated on verified access and model ID ([#204](https://github.com/duketopceo/orchestral/issues/204)).
- [ ] **Publish evidence:** write up completed studies with failure, provider, and uncertainty caveats; example results are in the README as of v1.0.0 ([#5](https://github.com/duketopceo/orchestral/issues/5)). The hosted observatory is Access-gated and is not itself a public example.
- [ ] **Operate the hosted mirror:** install the merged harness on publishing runners and configure opt-in sync as described in `docs/hosted-observatory.md`. Investigate missing run directories before attempting artifact recovery. The paid GitHub eval workflow does not publish to the mirror.
- [ ] **Reconcile older experiments and task calibration:** check the current Jev A/B ledger before resuming; calibrate v3 task difficulty and repair missing fixtures as needed. Run paid evaluations only with a defined cap.
- [ ] **Observatory UI/UX pass:** execute the audit and composition/story-card polish plan (`docs/plans/2026-11-23-001-feat-observatory-ui-ux-plan.md`).

## Later

Keep the observatory a thin mirror over the harness. The following items are not prerequisites for publishing benchmark evidence:

- [ ] Score launch video (U22 / U7) — blocked on Remotion home, music license, and spend approval.
- [ ] Optional further code reduction (negative-diff dead-code removals, U9).
- [ ] RL/eval research ([#196](https://github.com/duketopceo/orchestral/issues/196)).

## Program Workstreams (U-ID Ledger)

Summary of active and historical workstreams from [`docs/plans/2026-10-05-001-docs-program-roadmap-plan.md`](docs/plans/2026-10-05-001-docs-program-roadmap-plan.md):

| Item | Status | Notes |
|------|--------|-------|
| U1: Jev A/B experiment + writeup | Pending | Driver exists; reconcile current coverage and spend ledger before resuming (`2026-09-30-001`) |
| U2: The Score redesign — residual units | In progress | 22/23 units merged (#148, #149, #154); only U22 launch video remains |
| U3: Post-merge consolidation — residual 4f tier | In progress | Units 1–3, 4a–4e merged (#159–#164); Inspect export (#166), telemetry (#167), Pareto (#168), METR fit (#169) shipped |
| U4: Baseline findings writeup + published artifact | Pending | Seed from completed studies #200 and #201; example results shipped in the README with v1.0.0 (#5) |
| U5: v3 task curation + calibration | In progress | 9 real-repo tasks landed; calibration runs and difficulty-band reassignment remain |
| U6: Gemini 4 Argon eval slot | Done | Argon in `models/default.yaml`; wide comparison #200 and bakeoff #201 closed |
| U7: Launch video (Score U22) | Blocked | Awaiting Remotion home, music license, and spend approval |
| U8: Program-level caveats to keep honest | Pending | Standing caveats (judge self-preference, seeds as bookkeeping, multiplicity, edge cases) |
| U9: Safe code reduction (negative-diff program) | In progress | Census (#173), entry-point registry (#177), dead-code report (#185) shipped; further removal optional |
| U10: Provider-stable comparisons | Pending | Tracked in #179; dated roster pins landed in #224 |
| U11: Focused model studies | Pending | Particle-1 #202, Liquid #199/#203, Qwen #205, Carbon #204 |
| U12: Hosted publication operations | In progress | Full sync hook merged in #207; runner opt-in and missing run directories remain |
| U13: Judge resampling and uncertainty | Pending | Draft plan added in #189; implementation pending review |

## Child-Plan Index

| Item | Status | Notes |
|------|--------|-------|
| [`2026-09-11-001-feat-v02-media-gallery-plan.md`](docs/plans/2026-09-11-001-feat-v02-media-gallery-plan.md) | Shipped | Media task types + gallery |
| [`2026-09-11-002-feat-v03-judgment-plan.md`](docs/plans/2026-09-11-002-feat-v03-judgment-plan.md) | Shipped | Judge + refinement loop |
| [`2026-09-11-1927-feat-v10-shared-tool-plan.md`](docs/plans/2026-09-11-1927-feat-v10-shared-tool-plan.md) | Shipped | Open-source harness shape |
| [`2026-09-12-2136-feat-video-task-type-plan.md`](docs/plans/2026-09-12-2136-feat-video-task-type-plan.md) | Shipped | Video task type |
| [`2026-09-13-0046-feat-multi-file-task-type-plan.md`](docs/plans/2026-09-13-0046-feat-multi-file-task-type-plan.md) | Shipped | Multi-file zip tasks |
| [`2026-09-13-1800-observability-v2-plan.md`](docs/plans/2026-09-13-1800-observability-v2-plan.md) | Shipped | Events/report observability |
| [`2026-09-14-0104-replicates-variance-plan.md`](docs/plans/2026-09-14-0104-replicates-variance-plan.md) | Shipped | N-run replicates, CIs |
| [`2026-09-14-0115-tui-plan.md`](docs/plans/2026-09-14-0115-tui-plan.md) | Shipped | `harness.py tui` |
| [`2026-09-16-0214-serve-web-gui-plan.md`](docs/plans/2026-09-16-0214-serve-web-gui-plan.md) | Superseded | Superseded by `2026-09-16-1137-feat-serve-web-gui-plan.md` |
| [`2026-09-16-1137-feat-serve-web-gui-plan.md`](docs/plans/2026-09-16-1137-feat-serve-web-gui-plan.md) | Shipped | `harness.py serve` |
| [`2026-09-17-001-feat-evidence-v2-plan.md`](docs/plans/2026-09-17-001-feat-evidence-v2-plan.md) | Shipped | Evidence v2 |
| [`2026-09-18-001-feat-agentic-workers-judge-axis-plan.md`](docs/plans/2026-09-18-001-feat-agentic-workers-judge-axis-plan.md) | Shipped | Agentic workers, judge axis, badges |
| [`2026-09-22-001-feat-observatory-explainability-plan.md`](docs/plans/2026-09-22-001-feat-observatory-explainability-plan.md) | Shipped | Explainability, data viz |
| [`2026-09-23-001-feat-universal-observatory-cards-plan.md`](docs/plans/2026-09-23-001-feat-universal-observatory-cards-plan.md) | Shipped | Story cards |
| [`2026-09-26-001-feat-e2b-sandbox-backend-plan.md`](docs/plans/2026-09-26-001-feat-e2b-sandbox-backend-plan.md) | Shipped | E2B-compatible backend |
| [`2026-09-27-001-fix-benchmark-spec-integrity-plan.md`](docs/plans/2026-09-27-001-fix-benchmark-spec-integrity-plan.md) | Shipped | Spec anchors, reference-verified grading |
| [`2026-09-29-001-fix-e2b-sdk-v1-compat-plan.md`](docs/plans/2026-09-29-001-fix-e2b-sdk-v1-compat-plan.md) | Shipped | SDK v1/v2 compat |
| [`2026-09-29-002-feat-cubesandbox-durable-integration-plan.md`](docs/plans/2026-09-29-002-feat-cubesandbox-durable-integration-plan.md) | Shipped | Durable CubeSandbox runtime |
| [`2026-09-30-001-feat-ab-experiment-coverage-plan.md`](docs/plans/2026-09-30-001-feat-ab-experiment-coverage-plan.md) | In progress | Driver shipped; experiment status needs reconciliation (U1) |
| [`2026-09-30-002-feat-v3-realrepo-task-family-plan.md`](docs/plans/2026-09-30-002-feat-v3-realrepo-task-family-plan.md) | In progress | 9 tasks landed; calibration pending (U5) |
| [`2026-10-02-001-feat-cloudflare-hosted-observatory-plan.md`](docs/plans/2026-10-02-001-feat-cloudflare-hosted-observatory-plan.md) | Shipped | U0–U5 merged in #123; runner opt-in and missing artifacts tracked in U12 |
| [`2026-10-02-2322-feat-the-score-redesign-plan.md`](docs/plans/2026-10-02-2322-feat-the-score-redesign-plan.md) | In progress | 22/23 units merged; U22 launch video blocked (U2, U7) |
| [`2026-10-03-001-feat-perplexity-eval-patterns-plan.md`](docs/plans/2026-10-03-001-feat-perplexity-eval-patterns-plan.md) | Shipped | Runner hardening, judge contract, Harbor export |
| [`2026-10-04-001-feat-post-merge-consolidation-plan.md`](docs/plans/2026-10-04-001-feat-post-merge-consolidation-plan.md) | In progress | Units 1–3, 4a–4e merged (#159–#164); assess remaining 4f work (U3) |
| [`2026-10-05-001-docs-program-roadmap-plan.md`](docs/plans/2026-10-05-001-docs-program-roadmap-plan.md) | Shipped | Program unit ledger index (U1–U13) |
| [`2026-10-06-001-refactor-safe-code-reduction-plan.md`](docs/plans/2026-10-06-001-refactor-safe-code-reduction-plan.md) | In progress | Census, registry, report shipped (U9) |
| [`2026-10-07-001-feat-multi-model-eval-tests-plan.md`](docs/plans/2026-10-07-001-feat-multi-model-eval-tests-plan.md) | Shipped | Multi-model judge + embedding comparison (#176) |
| [`2026-10-08-001-feat-dead-code-report-plan.md`](docs/plans/2026-10-08-001-feat-dead-code-report-plan.md) | Shipped | Dead-code candidate report (#185, U9) |
| [`2026-10-08-002-feat-observatory-honest-outcomes-plan.md`](docs/plans/2026-10-08-002-feat-observatory-honest-outcomes-plan.md) | Shipped | Outcome taxonomy + evidence denominators (#183) |
| [`2026-10-08-003-feat-agent-quickstart-plan.md`](docs/plans/2026-10-08-003-feat-agent-quickstart-plan.md) | Shipped | Agent onboarding doc (#182) |
| [`2026-10-12-001-feat-judge-resampling-plan.md`](docs/plans/2026-10-12-001-feat-judge-resampling-plan.md) | Draft | Implementation pending review (U13, #189) |
| [`2026-10-13-001-fix-v3-validate-contract-plan.md`](docs/plans/2026-10-13-001-fix-v3-validate-contract-plan.md) | Shipped | Fixture-graded validate/selfcheck contract (#191) |
| [`2026-10-17-001-feat-wide-tasks-benchmark-plan.md`](docs/plans/2026-10-17-001-feat-wide-tasks-benchmark-plan.md) | In progress | Initial wide studies completed (#195, #197, #198, #200, #201); future studies in U11 |
| [`2026-11-23-001-feat-observatory-ui-ux-plan.md`](docs/plans/2026-11-23-001-feat-observatory-ui-ux-plan.md) | Planned | Ready for review (U1–U5 UI/UX audit and polish) |
