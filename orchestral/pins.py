"""Provider pins: load a roster CSV and parse `--pin MODEL=PIN` overrides.

A pin is the roster's `pin_tag` form (for example ``deepinfra/fp8/flex``).
It goes into the request as ``provider.order`` and selects one exact
endpoint. Models with an empty `pin_tag` get no entry. Router ids
(``openrouter/...``) are exempt from the pin-required check.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from pathlib import Path

PIN_COLUMN = "pin_tag"
ROUTER_PREFIX = "openrouter/"


class PinError(ValueError):
    """A pin file or override that cannot be used."""


def is_router(model_id: str) -> bool:
    return model_id.startswith(ROUTER_PREFIX)


def load_pin_csv(path: str | Path) -> dict[str, str]:
    """Read `id -> pin_tag` from a roster CSV, skipping rows with no tag."""
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            fields = reader.fieldnames or []
            if "id" not in fields or PIN_COLUMN not in fields:
                raise PinError(f"{path}: roster needs 'id' and '{PIN_COLUMN}' columns")
            return {
                row["id"].strip(): row[PIN_COLUMN].strip()
                for row in reader
                if row.get("id") and (row.get(PIN_COLUMN) or "").strip()
            }
    except OSError as exc:
        raise PinError(f"cannot read pin file {path}: {exc}") from exc


def parse_pin_overrides(items: Iterable[str]) -> dict[str, str]:
    """Parse repeated `MODEL=PIN` values; a later value wins."""
    out: dict[str, str] = {}
    for item in items:
        model, sep, pin = item.partition("=")
        if not sep or not model.strip() or not pin.strip():
            raise PinError(f"--pin expects MODEL=PIN, got {item!r}")
        out[model.strip()] = pin.strip()
    return out
