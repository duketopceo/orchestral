# Hosted observatory runbook

`https://obs.shippedit.dev` — a read-only, Access-gated mirror of the
local observatory. The Cloudflare Worker serves JSON snapshots and
scrubbed run artifacts out of R2; it contains **no derivation logic** —
`harness.py sync` renders the same payload functions `serve` uses, so
hosted and local agree by construction.

## Daily operation

```bash
# see what would move (dirty journal), no credentials needed
python3 harness.py sync

# push the dirty set + refresh global snapshots
ORCHESTRAL_OBS_TOKEN=$(omaseal get cloudflare obs-ingest) \
  python3 harness.py sync --push

# one-time backfill or repair
ORCHESTRAL_OBS_TOKEN=$(omaseal get cloudflare obs-ingest) \
  python3 harness.py sync --push --all

# diff local vs hosted counts/cost
ORCHESTRAL_OBS_TOKEN=$(omaseal get cloudflare obs-ingest) \
  python3 harness.py sync --verify

# inspect the pending set before enabling automatic publication
python3 harness.py sync

# publish the scrubbed run, artifacts, and refreshed R2 snapshots after each run
export ORCH_CF_SYNC=1
export ORCHESTRAL_OBS_TOKEN="$(omaseal get cloudflare obs-ingest | tr -d '[:space:]')"
```

The first automatic push also flushes existing dirty terminal runs, not just
the run that just finished. Active runs stay dirty until they reach a terminal
state. Holdouts are skipped and run artifacts pass through the same scrubber
as `sync --push`. This hook is opt-in for local harness processes; the paid
GitHub eval workflow uploads reports as GitHub artifacts and does not publish
to this mirror.

The hook waits for sync before the run command returns. If the dry run shows a
large historical backlog, run `sync --push` before launching a batch so the
one-time backfill does not hold up a completed run.

Journal semantics: every `update_meta`, `backfill_calls`, and run
annotation marks the run dirty; entries clear only after a clean push.
Holdouts are terminal skips and clear without uploading. Missing-directory
entries remain dirty until their run directories are restored or removed.

## AI Gateway inference telemetry

```bash
export ORCHESTRAL_AIG_GATEWAY="1661907b2d7e4a20800306e6a57844c5/orchestral-eval"
export CLOUDFLARE_AIG_TOKEN=$(omaseal get cloudflare orchestral-aig-run)
```

With both set, default-OpenRouter calls route through the gateway's
`/compat` path with `cf-aig-authorization`,
`cf-aig-collect-log-payload: false`, and per-call `cf-aig-metadata`
(run_id, task, role, group, seed). `decide()` and `images()` stay direct —
they don't exist behind `/compat`. Custom `base_url` models are never
rewritten.

Gateway logs (metadata + cost, **no bodies** — `zdr` + per-request flag):
Cloudflare dashboard → AI → AI Gateway → `orchestral-eval`, or the
GraphQL `aiGatewayLog` API.

## Architecture

```
local                              Cloudflare
─────                              ──────────
harness.py sync ──────────────►  /ingest/run|state  (Access service token)
  snapshot.build_snapshot()          │
  scrub_run() per run                ▼
  d1_projection()              Worker (worker.js)
                                   ├─ R2: api/*.json snapshots,
                                   │      runs/<id>/* scrubbed files
                                   └─ D1: runs/calls/annotations ledger
browser ──► Access login ──►  GET /, /api/*  (read-only; mutations → 501)
```

Boundaries enforced at both ends:

- `calls.input_json` / `output_json` never sync — column allowlists in
  `cf.py` AND re-checked server-side; the ingest endpoint recursively
  rejects those key names.
- Run payloads render against the **scrubbed** tree (`_ScrubbedStore`),
  so hosted `detail`/`evidence`/`live` read redacted events, not raw.
- `workers_dev = false` + a Worker-side host check — the default
  `*.workers.dev` route would bypass Access.
- Artifact bytes carry `Content-Security-Policy: sandbox allow-scripts`
  (model output is adversarial content).
- `sync --verify` compares run counts and total cost; a deeper diff is
  `r2 object list orchestral-artifacts` vs `sync` dry-run output.

## Key tree

`orchestral/web/snapshot.py` is the only writer of `api/` keys; the Worker's
`infra/cloudflare/observatory/keys.js` accepts exactly those shapes and nothing
wider (a request `/api/<rest>` reads the object `api/<rest>.json`):

| shape | example |
| --- | --- |
| `<name>` | `meta`, `overview`, `runs`, `groups`, `matrix`, `leaderboard`, `flags`, `pairings`, `models-catalog`, `experiments`, `experiment.<name>`, `pairings.<group>`, `cards.<lens>`, `compare.<a>.<b>` |
| `run/<id>`, `run/<id>/live`, `run/<id>/evidence` | per-run payloads |
| `card/<kind>/<target>.<lens>` | one report card |

Every name inside a key is percent-encoded with the dot escaped as `%2E`
(`snapshot.enc`, `keyEnc` in `ui/js/data.js`). Each segment is `[A-Za-z0-9._~-]`
or `%XX`, never empty, never `.`/`..`, no `..` anywhere (also after decoding),
at most 300 characters; whole key at most 400, no leading slash. Anything else
is a 400 and never reaches R2. Ingest applies the same grammar plus
`runs/<id>/<file>` for scrubbed artifact files. Filtering, sorting and
pagination are client-side, so query strings never pick a key. `api/meta.json`
carries `mode: "hosted"`, `synced_at`, `source_commit` and every capability
false. `harness.py sync --push` sends the state tree in chunks with `meta.json`
last, so `synced_at` only advances after the data it describes landed.

Stale keys are not deleted: a group or experiment that disappears locally keeps
its old keys in R2 until removed by hand (`wrangler r2 object delete`).

## Asset version (`?v=`)

The local server substitutes `__V__` in `app.html` per request. The Worker
serves assets as stored, so `wrangler.toml` runs
`scripts/build-hosted-assets.py` as its `[build] command`: it copies `ui/` to
`infra/cloudflare/observatory/.build/ui` (gitignored) with `__V__` replaced by a
content hash of the tree, and `[assets]` serves that copy. `wrangler deploy`,
`wrangler dev` and `--dry-run` all run it, so there is no step to forget. Never
point `[assets] directory` at `ui/` directly.

## Local end to end (no Cloudflare)

```bash
BROWSER=1 scripts/bootstrap-venv.sh /tmp/orch-venv
node --test infra/cloudflare/observatory/test/keys.test.mjs
/tmp/orch-venv/bin/python scripts/e2e-hosted.py --shots <dir>
```

`e2e-hosted.py` builds the fixture corpus, renders what `sync --push` would send,
loads it into `wrangler dev --local` (Miniflare R2) through the test-only
`/__seed` route of `wrangler.e2e.toml`, and drives the SPA through every route.
It never logs in to or contacts Cloudflare.

## Redeploying the Worker

```bash
cd infra/cloudflare/observatory
export CLOUDFLARE_API_TOKEN=$(omaseal get Cloudflare_duketopceo Personal)
wrangler deploy --dry-run --outdir /tmp/obs-dry   # bundle check, no upload
wrangler deploy
# D1 schema (once, or after schema.sql changes):
wrangler d1 execute orchestral-runs --file schema.sql --remote
# then the data, keys and the new SPA together:
ORCHESTRAL_OBS_TOKEN=$(omaseal get cloudflare obs-ingest) python3 harness.py sync --push --all
ORCHESTRAL_OBS_TOKEN=$(omaseal get cloudflare obs-ingest) python3 harness.py sync --verify
```

Provisioned resource IDs and the Access policy correction live in
`infra/cloudflare/resources.md`. The plan doc is
`docs/plans/2026-10-02-001-feat-cloudflare-hosted-observatory-plan.md`.

## OpenRouter Broadcast webhook (D1 + R2)

To capture provider-side generation, token, cost, and latency spans without
Datadog SaaS, point OpenRouter Broadcast's generic Webhook destination at this
Worker:

1. Set the dedicated webhook secret on the Worker:
   ```bash
   cd infra/cloudflare/observatory
   wrangler secret put OPENROUTER_BROADCAST_SECRET
   wrangler d1 execute orchestral-runs --file schema.sql --remote
   ```
2. In OpenRouter **Settings -> Observability -> Broadcast**, enable a **Webhook**
   destination:
   - URL: `https://obs.shippedit.dev/ingest/openrouter-broadcast`
   - Header: `Authorization: Bearer <OPENROUTER_BROADCAST_SECRET>` (or
     `X-Webhook-Signature: <OPENROUTER_BROADCAST_SECRET>`)
   Cloudflare Access gates the whole domain, so OpenRouter also needs an Access
   bypass for exactly `/ingest/openrouter-broadcast`. The Worker's own secret
   check is then the only gate on that path. Never bypass `/ingest/*`.
3. The Worker keeps only an allowlist of columns (ids, model, provider, tokens,
   cost, latency). It archives those rows to R2
   (`broadcast/YYYY-MM-DD/<uuid>.json`) and upserts them into D1
   `openrouter_broadcast_spans`. Prompt and completion text is never stored.
4. Reconcile provider-reported spend against harness `calls`. Each side is
   summed before the join, so rows are not multiplied. OpenRouter repeats a
   generation's cost on its other spans, so each generation is read once:
   ```sql
   WITH c AS (
     SELECT run_id, SUM(cost_usd) AS cost FROM calls GROUP BY run_id
   ), b AS (
     SELECT run_id, SUM(cost) AS cost, COUNT(*) AS generations
     FROM (
       SELECT run_id, generation_id, MAX(cost_usd) AS cost
       FROM openrouter_broadcast_spans
       WHERE generation_id IS NOT NULL
       GROUP BY run_id, generation_id
     ) GROUP BY run_id
   )
   SELECT c.run_id,
     ROUND(c.cost, 6) AS harness_cost_usd,
     ROUND(b.cost, 6) AS broadcast_cost_usd,
     COALESCE(b.generations, 0) AS broadcast_generations
   FROM c LEFT JOIN b ON b.run_id = c.run_id
   WHERE ABS(COALESCE(b.cost, 0) - COALESCE(c.cost, 0)) > 0.001;
   ```

## Before turning on public mode

`PUBLIC_MODE = "1"` limits the Worker to the scorecard and card payloads and
blanks the operator's flags and notes. It is off. Fix these first:

- The command palette, keyboard shortcuts and card "Inspect" links still point
  at Runs, Compare, Experiments and Models, which public mode does not serve.
- A pairing card opened from a group's leaderboard shows all-runs numbers,
  because hosted card payloads are not stored per group.

## What the hosted build cannot do

Launch runs, start threads, flag stories, cancel jobs, estimate cost,
render `shot.png` captures — every mutating or live-state endpoint
returns an explicit 501 pointing back at `harness.py`. If a view looks
stale, run `sync --push`; if it's still stale, `sync --verify` will say
which side drifted.

## Error tracking

Browser errors on `obs.shippedit.dev` report to the project GlitchTip
(`errors.pacehq.io`, project `orchestral-observatory`) through
`ui/js/errors.js` — a ~90-line Sentry-envelope reporter, no SDK
dependency. It is silent everywhere else (local dev, clones), dedupes
per fingerprint, and caps at five events per session. The DSN key in
the source is ingest-only.

A scheduled workflow (`.github/workflows/error-triage.yml`, every
30 min) runs `scripts/glitchtip_to_issues.py`: it lists unresolved
GlitchTip issues, files a GitHub issue per new one (dedup marker
`<!-- glitchtip:<id> -->` in the body), and scrubs URLs, query strings,
and run-id-shaped tokens first — the repository is public while the
observatory is Access-private. Filing caps at ten issues per run. The
`GLITCHTIP_TOKEN` repo secret is a read-only GlitchTip API token
(omaseal `glitchtip/orchestral-ci-poller`).
