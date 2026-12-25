"""Dataclass models for tasks, model configs, and run settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast


@dataclass
class ModelConfig:
    slug: str
    name: str
    role: str  # orchestrator | worker | reference
    input_price_per_mtok: float
    output_price_per_mtok: float
    # Cache-read price per Mtok; 0.0 means "not configured" — costs keep the
    # legacy behavior of billing everything (incl cached tokens) at input price.
    cache_read_price_per_mtok: float = 0.0
    context: int = 128_000
    max_tokens: int = 8_192
    retry_limit: int = 2
    price_per_image: float = 0.0
    price_per_video_second: float = 0.0
    # metadata keys: provider ("openrouter"|"openai-compatible"), base_url,
    # api_key_env, modalities, vision — see docs/model-config.md
    metadata: dict[str, Any] = field(default_factory=dict)

    def supports(self, modality: str) -> bool:
        """True when the model declares the modality in metadata.modalities."""
        return modality in (self.metadata.get("modalities") or [])

    @property
    def input_price(self) -> float:
        """Price per token (not per million)."""
        return self.input_price_per_mtok / 1_000_000

    @property
    def output_price(self) -> float:
        return self.output_price_per_mtok / 1_000_000

    @property
    def cache_read_price(self) -> float:
        """Price per cache-read token. Falls back to the input price so a
        model without a configured cache-read rate still prices cached tokens
        at its input rate (the legacy behavior)."""
        if self.cache_read_price_per_mtok > 0:
            return self.cache_read_price_per_mtok / 1_000_000
        return self.input_price

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "role": self.role,
            "input_price_per_mtok": self.input_price_per_mtok,
            "output_price_per_mtok": self.output_price_per_mtok,
            "cache_read_price_per_mtok": self.cache_read_price_per_mtok,
            "context": self.context,
            "max_tokens": self.max_tokens,
            "retry_limit": self.retry_limit,
            "price_per_image": self.price_per_image,
            "price_per_video_second": self.price_per_video_second,
            "metadata": self.metadata,
        }


@dataclass
class TaskSpec:
    id: str
    type: str  # one of TASK_TYPES — enforced by load_task
    prompt: str
    title: str = ""  # human label, e.g. "Expression parser"
    blurb: str = ""  # one-line "what this task asks" for the observatory
    validation: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


# Implemented task types — dispatch lives in runner.py; load_task fails fast
# on anything else so a typo can't produce a silently-passing run.
TASK_TYPES = frozenset({
    "html", "image", "video", "multi-file", "code",
    "constraint", "needle", "sql", "extract", "api",
    "bugfix", "terminal", "swe-patch", "pipeline",
})


class ConfigError(ValueError):
    """User-facing config problem — the message is meant to print bare."""


def load_yaml(path: Path | str) -> Any:
    import yaml

    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_models(path: Path | str = "models") -> list[ModelConfig]:
    root = Path(path)
    configs: list[ModelConfig] = []
    if not root.exists():
        return configs
    for f in sorted(root.glob("*.yaml")):
        try:
            data = load_yaml(f)
        except Exception as exc:
            raise ConfigError(f"cannot parse model config {f}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"model config {f} must be a YAML mapping")
        for item in data.get("models", []):
            if not isinstance(item, dict):
                raise ConfigError(f"model config {f}: each entry must be a mapping")
            if str(item.get("slug", "")).startswith("~"):
                continue  # ~ prefix marks a disabled entry
            try:
                configs.append(ModelConfig(**item))
            except TypeError as exc:
                raise ConfigError(f"model config {f}: {exc}") from exc
    return configs


def model_map(path: Path | str = "models") -> dict[str, ModelConfig]:
    return {m.slug: m for m in load_models(path)}


def resolve_model(
    slug: str,
    path: Path | str = "models",
    known: dict[str, ModelConfig] | None = None,
    role: str = "unknown",
) -> ModelConfig:
    """Resolve a slug to a ModelConfig — configured entry, else ad-hoc.

    The ad-hoc fallback is what makes ``~typesafe/jev-latest`` resolvable on
    every launch surface: ``~``-slugs never appear in ``load_models()``
    output (the prefix marks disabled entries there and decisions-engine
    judges here), so a bare ``dict.get`` silently produces an unjudged run.
    CLI, web, and TUI all go through this resolver so an unconfigured slug
    resolves identically everywhere. ``role`` applies to the ad-hoc config
    only — a configured entry keeps its declared role.
    """
    cfg = (known if known is not None else model_map(path)).get(slug)
    if cfg is not None:
        return cfg
    return ModelConfig(
        slug=slug,
        name=slug,
        role=role,
        input_price_per_mtok=0.03,
        output_price_per_mtok=0.10,
    )


def resolve_judge(
    slug: str | None,
    path: Path | str = "models",
    known: dict[str, ModelConfig] | None = None,
) -> ModelConfig:
    """``resolve_model`` with the judge role — the variant every launch
    surface uses so a ``~typesafe/...`` slug resolves identically."""
    return resolve_model(cast(str, slug), path, known, role="judge")


def load_task(path: Path | str) -> TaskSpec:
    try:
        data = load_yaml(path)
    except Exception as exc:
        raise ConfigError(f"cannot parse task spec {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"task spec {path} must be a YAML mapping")
    try:
        task = TaskSpec(**data)
    except TypeError as exc:
        raise ConfigError(f"task spec {path}: {exc}") from exc
    # Checked before the membership test below, because that test hashes: a
    # `type: [a]` raised `TypeError: unhashable type` from inside the tool
    # instead of naming the spec.
    if not isinstance(task.type, str):
        raise ConfigError(
            f"task spec {path}: type must be a string, got {type(task.type).__name__}"
        )
    if task.type not in TASK_TYPES:
        raise ConfigError(
            f"task spec {path}: unknown type '{task.type}' "
            f"— expected one of {', '.join(sorted(TASK_TYPES))}"
        )
    if not isinstance(task.id, str):
        raise ConfigError(
            f"task spec {path}: id must be a string, got {type(task.id).__name__}"
        )
    # TaskSpec is a dataclass with no runtime type check, so these three fields
    # accept anything the YAML parser produces. A value of the wrong type then
    # reaches the grader and the audit as a bare `AttributeError` or `TypeError`
    # from deep inside a rule, which reads as a bug in the tool rather than a typo
    # in the spec. `type` is checked here for the same reason.
    if not isinstance(task.metadata, dict):
        raise ConfigError(
            f"task spec {path}: metadata must be a YAML mapping, "
            f"got {type(task.metadata).__name__}"
        )
    # A bare `validation:` key parses to None and has always meant "no explicit
    # checks", so only a wrong *type* is rejected here.
    if task.validation is not None and (
        not isinstance(task.validation, list)
        or any(not isinstance(name, str) for name in task.validation)
    ):
        raise ConfigError(
            f"task spec {path}: validation must be a list of check-name strings, "
            f"got {task.validation!r}"
        )
    if not isinstance(task.prompt, str):
        raise ConfigError(
            f"task spec {path}: prompt must be a string, got {type(task.prompt).__name__}"
        )
    return task


V2_CORE_SUITE = "v2-core-10"


def _validate_group_tasks(path: Path, name: str, raw_tasks: Any) -> tuple[str, ...]:
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ConfigError(f"{path}: group '{name}' tasks must be a non-empty list of strings")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_tasks:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(
                f"{path}: group '{name}' tasks entries must be non-empty strings, got {item!r}"
            )
        task_id = item.strip()
        if task_id in seen:
            raise ConfigError(f"{path}: group '{name}' tasks contains duplicate id '{task_id}'")
        seen.add(task_id)
        out.append(task_id)
    return tuple(out)


def load_groups(path: Path | str = "groups.yaml") -> dict[str, dict[str, str]]:
    """Run-group display metadata — ``{group_name: {label, description}}``.

    Groups are named at launch time (``--group``) and their raw names age
    badly (``rep-20260918-151333-f6db99``); this file lets a reader see
    "what experiment was this" without decoding the slug. Missing file
    yields an empty map so the file is optional for cloned repos.
    """
    p = Path(path)
    if not p.exists():
        return {}
    data = load_yaml(p)
    if not isinstance(data, dict):
        raise ConfigError(f"{p} must be a YAML mapping")
    out: dict[str, dict[str, str]] = {}
    for name, meta in (data.get("groups") or {}).items():
        if not isinstance(meta, dict):
            raise ConfigError(f"{p}: group '{name}' must be a mapping")
        if "tasks" in meta:
            _validate_group_tasks(p, str(name), meta["tasks"])
        out[str(name)] = {
            k: str(v) for k, v in meta.items() if k in ("label", "description")
        }
    return out


def load_group_tasks(path: Path | str = "groups.yaml") -> dict[str, tuple[str, ...]]:
    """Return ``{group_name: tuple(task_ids)}`` for groups declaring a ``tasks:`` list.

    Missing file yields an empty map so cloned repos without ``groups.yaml``
    continue to load cleanly. Malformed ``tasks:`` entries fail closed.
    """
    p = Path(path)
    if not p.exists():
        return {}
    data = load_yaml(p)
    if not isinstance(data, dict):
        raise ConfigError(f"{p} must be a YAML mapping")
    out: dict[str, tuple[str, ...]] = {}
    for name, meta in (data.get("groups") or {}).items():
        if not isinstance(meta, dict):
            raise ConfigError(f"{p}: group '{name}' must be a mapping")
        if "tasks" in meta:
            out[str(name)] = _validate_group_tasks(p, str(name), meta["tasks"])
    return out


def find_task(task_id: str, root: Path | str = "tasks") -> Path | None:
    root = Path(root)
    for f in sorted(root.rglob("*.yaml")):
        try:
            data = load_yaml(f)
        except Exception as exc:
            raise ConfigError(f"cannot parse task spec {f}: {exc}") from exc
        if isinstance(data, dict) and data.get("id") == task_id:
            return f
    return None
