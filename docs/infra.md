# Infrastructure

What this repository actually runs, where it runs, and how to check each piece.
The runbook for the hosted observatory is
[docs/hosted-observatory.md](hosted-observatory.md) — this page is the map, not
the manual. Provisioning detail for the original Cloudflare build-out (resource
IDs, verified-at-provisioning notes) is
[infra/cloudflare/resources.md](../infra/cloudflare/resources.md).

Last checked: **2026-12-25**.

## The short version

| Piece | Runs where | Public? |
|---|---|---|
| Harness (`orchestral/`, `harness.py`) | your machine, as a Python package / CLI | source only |
| Eval data (`runs/`, `reports/`, `runs-pub/`) | your machine; `sync --push` sends scrubbed payloads only. Exceptions: the `reports/judge-calibration*` files are committed, and the paid eval workflow uploads its `reports/` as a workflow artifact | no, apart from those exceptions |
| Hosted observatory | Cloudflare Worker + R2 + D1 on `obs.shippedit.dev` | behind Cloudflare Access |
| CI | GitHub Actions (`.github/workflows/ci.yml`) | logs are public |
| Paid eval | GitHub Actions, manual dispatch, off by default | logs are public |
| Error triage | GitHub Actions cron + GlitchTip | issues are public |

Cloudflare Workers Builds deploys the Worker on every push to `main` and builds
a preview for each PR. That ships code only. Run data moves separately, with
`sync --push`.

## Cloudflare (account `1661907b2d7e4a20800306e6a57844c5`)

| Resource | Name / ID | Role |
|---|---|---|
| Worker | `orchestral-observatory` | serves the SPA + JSON snapshots; no derivation logic |
| Custom domain | `obs.shippedit.dev` | `workers_dev = false`, plus a host check in code |
| R2 bucket | `orchestral-artifacts` | `api/*.json` snapshots and `runs/<id>/*` scrubbed files |
| D1 database | `orchestral-runs` (`0b6f162d-26a0-4428-ba4a-eaecac0a003a`) | reconciliation ledger only — not a read store |
| Access app | Orchestral Observatory (`4461aeb7-4d75-4110-b69a-8d9b07897210`) | gates the domain; allows humans, and the `obs-ingest` token as `non_identity` |
| Access service token | `obs-ingest` (`84a17dd7-fe66-49e2-98cb-033872d3c419`) | `/ingest/*` writes and authenticated reads |
| AI Gateway | `orchestral-eval` | inference telemetry: metadata + cost, `zdr`, no payload logs |

Two wrangler configs exist on purpose:
[`infra/cloudflare/observatory/wrangler.toml`](../infra/cloudflare/observatory/wrangler.toml)
is canonical (production deploys + local dev), and the repo-root
[`wrangler.toml`](../wrangler.toml) exists only because Workers Builds PR
previews resolve their config from the repository root. Keep the bindings in
step when either changes.

### Credentials

Values never go in this repository. Each command reads them from the environment:

| Variable | Used by |
|---|---|
| `ORCHESTRAL_OBS_TOKEN` | `sync --push`, `sync --verify` and authenticated reads (`client_id:client_secret`) |
| `CLOUDFLARE_AIG_TOKEN` | AI Gateway calls, only when `ORCHESTRAL_AIG_GATEWAY` (`account/gateway`) is set |
| `CLOUDFLARE_API_TOKEN` | manual `wrangler deploy` and `d1 execute` |
| `OPENROUTER_API_KEY` | eval runs |
| `GLITCHTIP_TOKEN` | the error-triage workflow (repository secret) |

Never put any of these in a file in the repo or on a command line. Transcripts
from external agent workers have declared env values redacted at capture time;
nothing else redacts these variables for you.

## Deploy, sync, verify

```bash
# Worker: normally automatic on push to main. By hand, with CLOUDFLARE_API_TOKEN set:
cd infra/cloudflare/observatory
wrangler deploy --dry-run --outdir /tmp/obs-dry
wrangler deploy

# D1 schema — once, or after schema.sql changes. Run it from the observatory
# directory: schema.sql is resolved relative to the current directory.
wrangler d1 execute orchestral-runs --file schema.sql --remote

# data: snapshots + scrubbed run payloads. harness.py lives at the repo root,
# so come back before syncing or every command below is a missing-file error.
# ORCHESTRAL_OBS_TOKEN must be set.
cd ../../..
python3 harness.py sync                 # dry run: what is dirty
python3 harness.py sync --push          # push the dirty set
python3 harness.py sync --push --all    # full backfill / repair (--all alone is still a dry run)
python3 harness.py sync --verify        # local vs hosted run count + total cost
```

Sync only from the machine that holds the full `runs/` store. The global
snapshots are rebuilt from local data, so pushing from a partial store replaces
the hosted totals with partial ones. Run `sync --verify` first and stop if it
lists runs that exist only on the hosted side: it still exits 0 in that case.

Publishing after each run is opt-in: `ORCH_CF_SYNC=1` (plus the token) makes a
finished run push itself. Active runs stay dirty until they reach a terminal
state; holdouts are skipped.

Rollback for the Worker is `wrangler rollback` from the same directory. R2
snapshots are not versioned by the harness — a bad snapshot is repaired by
fixing the local data and running `sync --push`, and a stale key that no longer
exists locally must be deleted by hand (`wrangler r2 object delete`).

## GitHub Actions

| Workflow | Trigger | Needs secrets | What it does |
|---|---|---|---|
| [`ci.yml`](../.github/workflows/ci.yml) | PR, push to `main` | no | `unittest discover`, `ruff check .`, `mypy`, plus `audit --strict` and `selfcheck --execute`; a non-matrix aggregate job named `test` reports the gates. A separate `browser` job runs the Playwright tests and is not required |
| [`orchestral.yml`](../.github/workflows/orchestral.yml) | `workflow_dispatch` only | yes | one paid eval run. Skipped unless the repository variable `PAID_EVAL_ENABLED` is `true`; it runs in the `paid-eval` environment, which needs required reviewers. Never reachable from a PR — see [docs/ci-security.md](ci-security.md), and `tests/test_workflow_security.py` fails if a PR trigger returns |
| [`error-triage.yml`](../.github/workflows/error-triage.yml) | cron every 30 min | yes | lists unresolved GlitchTip issues, files one GitHub issue per new one (dedup marker `<!-- glitchtip:<id> -->`) |

`main` protection: rulesets block deletion and non-fast-forward, and require the
status context `test` on an up-to-date branch. `.github/required-checks.json`
records that rule, and `tests/test_required_check_contract.py` checks that
`ci.yml` can report it; the test cannot see the live ruleset. The merge
policy in [AGENTS.md](../AGENTS.md) (green CI plus an independent second agent's
check report) is the working practice; see that file for what the rules do and
do not enforce.

## Error tracking

The hosted SPA reports browser errors to GlitchTip at `errors.pacehq.io`
(project `orchestral-observatory`) through `ui/js/errors.js` — a small
Sentry-envelope reporter with no SDK dependency. It is silent outside the
hosted build, dedupes per fingerprint, and caps at five events per session.
`error-triage.yml` turns new ones into GitHub issues.

## Where the pieces live

| Question | File |
|---|---|
| how do I operate the hosted observatory day to day? | [docs/hosted-observatory.md](hosted-observatory.md) |
| what are the Cloudflare resource IDs and what was verified at provisioning? | [infra/cloudflare/resources.md](../infra/cloudflare/resources.md) |
| how does the Worker decide what a key may be? | `infra/cloudflare/observatory/keys.js` + `orchestral/web/snapshot.py` |
| what does `sync` send, and what is refused? | `orchestral/cf.py` |
| what may be published at all? | [docs/publishing.md](publishing.md) |
| why can CI change nothing about the eval key? | [docs/ci-security.md](ci-security.md) |
| what is the observatory's local-only equivalent? | `harness.py serve` |

## Checked state (2026-12-25)

- `https://obs.shippedit.dev/` redirects to the Cloudflare Access sign-in when
  unauthenticated, and `api/meta` and `api/runs` return 200 with the service token.
- The live Worker version matched the Workers Builds output for the `v1.0.1`
  commit on `main`.
- `api/meta` reported `mode: hosted` and `synced_at: 2026-11-06T17:16:18Z`.

## Known gaps

- The AI Gateway **spend-limit rule** is still unset in the dashboard. The
  harness flags are the primary brake today: `--budget` on `experiment`,
  `--max-cost` on the other launch commands.
- `api/meta.json`'s `synced_at` only advances when someone syncs; there is no
  scheduler, so a quiet week is expected and not a fault.
- Stale R2 keys survive group/experiment churn until deleted by hand.
