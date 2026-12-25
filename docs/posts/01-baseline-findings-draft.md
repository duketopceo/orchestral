# Post #1 Draft — Baseline Findings & Public Observatory

> Status: **NUMBERS VERIFIED** from `https://obs.shippedit.dev` snapshot `f82323b` (`synced_at: 2026-11-06T17:16:18+00:00`).
>
> Only remaining pre-publish gate: expose a public read-only Observatory URL (`[PUBLIC_OBS_URL — currently Access-gated]`), or drop the Observatory link and link directly to `https://github.com/duketopceo/orchestral`.

---

## Verified Baseline Summary

Totals across **67 pairings** (62 metered, 5 unmetered, 18 best-eligible, 4 zero-pass):

| Metric | Value |
|---|---:|
| Total runs | **1,618** |
| Finished runs | **1,367** |
| Passed runs | **1,011** |
| Total spend | **$23.66** (`$23.6574`) |
| Failure records | **524** |

### High-Evidence Pairings (sorted by run count)

| Orchestrator | Worker | Runs | Finished | Passed | Tasks | Raw Pass | Macro Pass | Cost/Pass | Total Spend |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `z-ai/glm-5.3-flash` | `z-ai/glm-5.3-flash` | 433 | 400 | 246 | 18 | 61.5% | 59.9% | $0.0074 | $1.81 |
| `deepseek/deepseek-v4-pro` | `z-ai/glm-5.3-flash` | 219 | 207 | 180 | 10 | 87.0% | 74.6% | $0.0099 | $1.79 |
| `deepseek/deepseek-v4-pro` | `deepseek/deepseek-v4-flash-0731` | 206 | 187 | 162 | 5 | 86.6% | 90.2% | $0.0365 | $5.91 |
| `z-ai/glm-5.3-flash` | `deepseek/deepseek-v4-flash-0731` | 196 | 180 | 167 | 5 | 92.8% | 77.0% | $0.0241 | $4.02 |
| `google/gemini-4-argon` | `z-ai/glm-5.3-flash` | 80 | 61 | 28 | 16 | 45.9% | 54.6% | $0.0262 | $0.73 |
| `google/gemini-2.5-flash-lite` | `agent/particle-1-opencode` | 12 | 12 | 11 | 2 | 91.7% | 91.7% | $0.0166 | $0.18 |

> **Honest caveat:** Task coverage varies across pairings (18 vs 10 vs 5 vs 16 vs 2 tasks), so macro pass rate is reported alongside raw pass rate. `macro_pass_rate_ci` was not populated (`None`) in the `f82323b` snapshot — report `n` and `tasks` honestly until bootstrap CIs are published.

### Failure Taxonomy (524 total failure records)

| Category | Count | Share |
|---|---:|---:|
| `validation` | 364 | 69.5% |
| `exception:malformed_output` | 82 | 15.6% |
| `exception:provider_error` | 37 | 7.1% |
| `exception:validation` | 20 | 3.8% |
| `exception:transport` | 11 | 2.1% |
| `exception:empty_output` | 4 | 0.8% |
| `exception:unknown` | 3 | 0.6% |
| `exception:executor_exit` | 3 | 0.6% |

Notable failure pattern: `qwen/qwen3-max` and `qwen/qwen3-max-thinking` (paired with `deepseek/deepseek-v4.1-flash`) failed 12/12 runs each on `exception:provider_error`.

### Active Experiments (at snapshot `f82323b`)

- `jev-ab`: 56 cells — 17 done, 1 partial, 2 aborted, 36 pending (`$3.995` spent)
- `argon-eval`: 28 cells — 28 pending (`$0` spent)

---

## 1. Reproducibility — Data Extraction Commands

Snapshots pulled via Cloudflare Access service token (`omaseal get cloudflare obs-ingest`):

```bash
RAW=$(omaseal get cloudflare obs-ingest | tr -d '[:space:]')
CF_ID="${RAW%%:*}"
CF_SECRET="${RAW#*:}"
for ep in meta overview pairings leaderboard experiments; do
  curl -sS -o "/tmp/obs-${ep}.json" \
    -H "CF-Access-Client-Id: $CF_ID" \
    -H "CF-Access-Client-Secret: $CF_SECRET" \
    "https://obs.shippedit.dev/api/${ep}"
done
```

---

## 2. Model Slate Research (OpenRouter → `perplexity/sonar-pro`)

No separate Perplexity API key or MCP server required — call `perplexity/sonar-pro` directly through OpenRouter (key stored in OmaSeal as `openrouter / personal`):

```bash
OPENROUTER_API_KEY=$(omaseal get openrouter personal | tr -d '[:space:]') \
curl -sS https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "perplexity/sonar-pro",
    "messages": [
      {
        "role": "system",
        "content": "Return concise, citation-backed facts with exact model slugs and USD per Mtok pricing. Call out anything uncertain."
      },
      {
        "role": "user",
        "content": "List the strongest current budget coding worker models and mid/frontier orchestrator models available on OpenRouter, with input/output $/Mtok pricing, context window, tool-calling reliability, and any :batch variant availability or discounts."
      }
    ]
  }' | jq -r '.choices[0].message.content'
```

Cross-check exact slugs and live pricing with `harness.py models sync` before spending on Post #2.

---

## 3. Post #1 Draft — X Single Post

Attach visual: `docs/assets/observatory-paper.png` (label clearly if fixture image) or a fresh capture of the live Observatory.

> We ran 1,618 orchestrator x worker eval runs through OpenRouter ($23.66 total spend, 67 pairings, 1,367 finished, 1,011 passed) to test one question: can a cheap planner + cheap workers deliver strong code output at a fraction of frontier cost?
>
> Three findings from the baseline dataset:
>
> - Swapping the planner matters more than expected: `z-ai/glm-5.3-flash` -> `z-ai/glm-5.3-flash` hit 61.5% raw / 59.9% macro (n=400 finished, 18 tasks, $0.0074/pass). Putting `deepseek/deepseek-v4-pro` in front of the same worker jumped it to 87.0% raw / 74.6% macro (n=207 finished, 10 tasks, $0.0099/pass).
> - Biggest surprise: the expensive planner didn't automatically win. `google/gemini-4-argon` -> `z-ai/glm-5.3-flash` landed at 45.9% raw / 54.6% macro (n=61 finished, 16 tasks, $0.0262/pass). And across 524 failure records, 69.5% were `validation`, 15.6% `malformed_output`, and 7.1% `provider_error`.
> - Caveat up front: task coverage differs across pairings (2 to 18 tasks), so we report macro alongside raw pass rate and keep answer keys scrubbed out of published payloads.
>
> Harness (AGPL-3.0): https://github.com/duketopceo/orchestral | Observatory: [PUBLIC_OBS_URL — currently Access-gated]
>
> Which OpenRouter orchestrator x worker pair should we add to the next matrix? @OpenRouterAI

---

## 4. Post #1 Draft — 4-Part X Thread

### 1/4 — Hook + Result
> We ran 1,618 orchestrator x worker eval runs through OpenRouter ($23.66 total spend across 67 pairings) to test whether cheap planners + cheap workers deliver strong results per dollar.
>
> Out of 1,367 finished runs, 1,011 passed — and changing the planner shifted pass rates dramatically on the exact same cheap worker.
>
> Breakdown + caveats below.
>
> [Attach: Observatory Pareto chart]

### 2/4 — Numbers (Same Worker, Different Planners)
> Same cheap worker (`z-ai/glm-5.3-flash`), three planners:
>
> - `deepseek/deepseek-v4-pro` -> `glm-5.3-flash`: 87.0% raw / 74.6% macro (207 finished, 180 passed, 10 tasks, $0.0099/pass)
> - `z-ai/glm-5.3-flash` -> `glm-5.3-flash`: 61.5% raw / 59.9% macro (400 finished, 246 passed, 18 tasks, $0.0074/pass)
> - `google/gemini-4-argon` -> `glm-5.3-flash`: 45.9% raw / 54.6% macro (61 finished, 28 passed, 16 tasks, $0.0262/pass)
>
> On the smaller 5-task slice, `z-ai/glm-5.3-flash` -> `deepseek/deepseek-v4-flash-0731` hit 92.8% raw / 77.0% macro ($0.0241/pass, n=180 finished) vs `deepseek/deepseek-v4-pro` -> `deepseek-v4-flash-0731` at 86.6% raw / 90.2% macro ($0.0365/pass, n=187 finished).
>
> Caveat: task coverage varies (5 to 18 tasks), so treat macro alongside raw pass rate — not as a single leaderboard score.

### 3/4 — Failure Modes + Methodology
> Across 524 total failure records:
> - `validation`: 364 (69.5%)
> - `exception:malformed_output`: 82 (15.6%)
> - `exception:provider_error`: 37 (7.1% — e.g., `qwen/qwen3-max` and `qwen/qwen3-max-thinking` failed 12/12 runs each on provider errors)
> - `exception:validation`: 20 (3.8%)
> - `exception:transport`: 11 (2.1%)
> - `empty_output` / `unknown` / `executor_exit`: 10 combined
>
> Why the harness is built this way:
> - Pinned real-repo fixtures, isolated sandboxes (no guest network), verifier-owned `test_files` oracle
> - Fail-closed publication: scrubbed snapshots only, answer keys never leave local
> - Exports straight to Inspect AI (`export --format inspect`)

### 4/4 — What's Next + Open Question
> All open (AGPL-3.0):
> - Harness: https://github.com/duketopceo/orchestral
> - Observatory: [PUBLIC_OBS_URL — currently Access-gated]
> - Next up: Post #2 finishing `jev-ab` (17/56 cells done, $3.995 spent so far) -> Post #3 Pi Agent vs OpenCode workers on identical OpenRouter models.
>
> Which OpenRouter orchestrator x worker pair should we add next? @OpenRouterAI

---

## 5. Pre-Publish Checklist

- [x] Every metric copied verbatim from `obs.shippedit.dev` snapshot `f82323b` (`2026-11-06T17:16:18+00:00`).
- [x] No fabricated 95% CIs (`macro_pass_rate_ci` is `None` in `f82323b`; reported `n` and `tasks` instead).
- [x] No API keys, Access tokens, private repo names, or answer-key paths in the post text.
- [ ] Replace or remove `[PUBLIC_OBS_URL — currently Access-gated]` once a public read-only Observatory route is live (HTTP 200 without Access login, `/ingest/*` still gated).
- [ ] Attach a screenshot matching the cited dataset (label clearly if using `docs/assets/observatory-paper.png` fixture image vs live capture).
- [ ] Post manually on X (no X API automation yet).
