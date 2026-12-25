# Model config schema

Model configs live in `models/*.yaml`. Each file holds a `models:` list;
a leading `~` on a slug disables the entry without deleting it.

```yaml
models:
  - slug: "deepseek/deepseek-v4-flash-0731"   # required; the wire model name
    name: "DeepSeek V4 Flash 0731"           # required; display name
    role: worker                            # required; orchestrator | worker | reference
    input_price_per_mtok: 0.03              # required; USD per 1M input tokens
    output_price_per_mtok: 0.10             # required; USD per 1M output tokens
    context: 1048576                        # optional; context window (default 128000)
    max_tokens: 131072                      # optional; generation cap (default 8192)
    retry_limit: 2                          # optional; worker retries (default 2)
    price_per_image: 0.0                    # optional; USD per image for image tasks
    price_per_video_second: 0.0             # optional; USD per second for video tasks
    metadata:                               # optional free-form map
      provider: openrouter                  # openrouter (default) | openai-compatible
      base_url: https://api.together.xyz/v1 # required for openai-compatible
      api_key_env: TOGETHER_API_KEY         # env var holding the key
      modalities: [text, image]             # which task types the model can produce
      vision: true                          # can judge image artifacts
```

## Fields

| Field | Type | Default | Notes |
|---|---|---|---|
| `slug` | str | required | Model identifier sent to the provider API; prefix `~` to disable |
| `name` | str | required | Human-readable name for reports |
| `role` | str | required | `orchestrator`, `worker`, or `reference`. Judges need no role — `--judge <slug>` assigns `judge` at run time |
| `input_price_per_mtok` | float | required | USD per million input tokens |
| `output_price_per_mtok` | float | required | USD per million output tokens |
| `context` | int | 128000 | Context window size |
| `max_tokens` | int | 8192 | Max output tokens per call |
| `retry_limit` | int | 2 | Worker retry attempts; overridable per run with `--retry-limit` |
| `price_per_image` | float | 0.0 | Fallback price when image usage reports no cost |
| `price_per_video_second` | float | 0.0 | Base fallback price per generated second; `metadata.video_pricing` refines it per resolution/audio, and the video job's `usage.cost` wins when reported |
| `metadata` | map | `{}` | Provider + capability keys below |

## `metadata` keys

| Key | Type | Notes |
|---|---|---|
| `provider` | str | `openrouter` (default) or `openai-compatible`; see [providers.md](providers.md) |
| `base_url` | str | API base for `openai-compatible` providers |
| `api_key_env` | str | Env var holding the API key (`OPENROUTER_API_KEY` / `OPENAI_API_KEY` defaults) |
| `modalities` | list[str] | `text`, `image`, `video` — `grid` filters workers by task type |
| `video_pricing` | map | Per-second fallback rates keyed `"<resolution>:<audio\|silent>"`, `"*"` allowed for either half (e.g. `"*:audio"`); unmatched combinations use `price_per_video_second` |
| `vision` | bool | Marks a judge as able to score image artifacts |
| `executor` | str | Agent-CLI adapter name (`opencode`, `pi`) — routes this worker through `orchestral.agentexec` instead of a chat provider |
| `executor_model` | str | OpenRouter model slug the agent CLI must use. Required for `pi`, which otherwise picks its own default. Use the exact slug: `pi` matches loosely, so a near miss can run a different model |
| `capabilities` | list[str] | Task types an executor worker may produce (e.g. `code`, `swe-patch`); required for `requires_executor` task pairing |
| `requires_executor` | — | (task spec key, not model) — see [task-spec.md](task-spec.md) |

### Example: a Pi agent worker

```yaml
models:
  - slug: "agent/deepseek-v4.1-flash-pi"
    name: "DeepSeek V4.1 Flash (Pi agent)"
    role: worker
    input_price_per_mtok: 0.15
    output_price_per_mtok: 0.60
    retry_limit: 0
    metadata:
      executor: pi
      executor_model: deepseek/deepseek-v4.1-flash
      capabilities: [code, swe-patch]
```

It pairs only with tasks that declare `metadata.requires_executor`, and no
bundled task does. Keep it in a separate `--models-dir`: in `models/` it would
sort first and become the preselected worker in the launch forms, where every
ordinary task rejects it.

## The `~` prefix — two meanings

A leading `~` on a slug **disables a model entry** — `load_models()` skips
it, so it never appears in grids, launch forms, or `/api/models` role lists.

Separately, `~typesafe/<name>` is the **decisions-engine judge slug**
(e.g. `~typesafe/jev-latest`, the default judge). These slugs are also
skipped by `load_models()`, but every launch surface resolves them through
the shared `resolve_model`/`resolve_judge` fallback (`orchestral.config`),
which builds an ad-hoc `ModelConfig` — so `~typesafe/jev-latest` works as
`--judge`, in the web launch form, and in the TUI judge dropdown without a
model file entry. Quote the slug in shells (`'~typesafe/jev-latest'`) to
avoid `~` home expansion.

**`--judge` accepts a comma-separated list** (run/batch/grid/recover):
the first slug is the primary judge (`report.judge`, index columns) and
each additional slug is a second-opinion judge whose verdict lands under
`report.judges[<slug>]` with its own model/engine/cost provenance.
`models/pplx-decider.yaml` registers `perplexity/pplx-decider-v1.1-27b`
as a second decisions engine (`metadata.engine: decisions`) —
`--judge '~typesafe/jev-latest,perplexity/pplx-decider-v1.1-27b'` runs
both for ~$0.0001/run. `harness.py report --judge-agreement` reports
per-pair verdict agreement, noul/score deltas, and the divergent-run list
across the judges map. `harness.py cluster --model` embeds plans or
artifacts through a small embedding-model registry (Ollama tier free and
local; `pplx/*` entries degrade to `skipped:` without their dep/key) with
per-model marked caches under `runs/_embeddings/`; `--compare a,b` prints
the cross-model table.

**In A/B experiments the judge is held constant across arms.** The
`experiment` command takes no `--judge` flag: every cell is scored by the
decisions-engine judge so a judge change can't masquerade as an arm
effect. Because the same engine also *assists* the jev arm, judge-score
deltas between arms are self-referential — mechanical pass is the primary
axis wherever the experiment surfaces results.

## Notes

- **Cost accounting**: prices are per-million tokens; the runner derives
  per-token cost and falls back to `price_per_image` for image calls without
  token usage. Video calls prefer the completed job's `usage.cost` and fall
  back to `duration × rate`, where the rate comes from `metadata.video_pricing`
  for the requested resolution/audio combination, else `price_per_video_second`.
  Video prices genuinely differ by resolution and audio, so a single base rate
  understates premium requests.
- **Unknown slugs** passed on the CLI get ad-hoc configs with cheap default
  pricing — put real prices in `models/*.yaml` for accurate cost reports.
