from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "render-showcase-cards.py"
_SPEC = importlib.util.spec_from_file_location("render_showcase_cards", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules["render_showcase_cards"] = _MOD
_SPEC.loader.exec_module(_MOD)


def _sample_data() -> tuple[dict[str, Any], dict[str, Any]]:
    leaderboard: dict[str, Any] = {
        "schema_version": 2,
        "suite": "v2-core-10",
        "totals": {
            "runs": 20,
            "finished": 18,
            "passed": 15,
            "cost_total_usd": 1.25,
            "pairings": 2,
            "eligible_pairings": 1,
            "failures_by_reason": {"validation": 3, "exception:provider_error": 2},
        },
        "rows": [
            {
                "orchestrator": "deepseek/deepseek-v4-pro",
                "worker": "z-ai/glm-5.3-flash",
                "runs": 12,
                "finished": 11,
                "passed": 10,
                "tasks_covered": 10,
                "pass_rate": 10 / 11,
                "macro_pass_rate": 0.9,
                "cost_total": 0.75,
                "cost_per_pass": 0.075,
                "low_sample": False,
                "judge_reasoning": "SHOULD_NEVER_APPEAR_IN_CARD",
                "description": "<script>alert(1)</script>",
            },
            {
                "orchestrator": "evil/<script>",
                "worker": "w/one",
                "runs": 8,
                "finished": 7,
                "passed": 5,
                "tasks_covered": 7,
                "pass_rate": 5 / 7,
                "macro_pass_rate": 0.7,
                "cost_total": 0.50,
                "cost_per_pass": 0.10,
                "low_sample": True,
            },
        ],
    }
    cards: dict[str, Any] = {
        "schema_version": 2,
        "suite": "v2-core-10",
        "eligible_count": 1,
        "totals": leaderboard["totals"],
        "lenses": [],
    }
    return leaderboard, cards


class ShowcaseCardTests(unittest.TestCase):
    def test_renders_four_deterministic_svgs_and_excludes_model_authored_text(self) -> None:
        lb, cards = _sample_data()
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "run1"
            out2 = Path(tmp) / "run2"
            paths1 = _MOD.render_cards(lb, cards, out1)
            paths2 = _MOD.render_cards(lb, cards, out2)

            self.assertEqual(
                [p.name for p in paths1],
                [
                    "01-headline.svg",
                    "02-planner-delta.svg",
                    "03-failures.svg",
                    "04-methodology.svg",
                ],
            )
            for p1, p2 in zip(paths1, paths2, strict=True):
                self.assertEqual(p1.read_bytes(), p2.read_bytes())

            headline = (out1 / "01-headline.svg").read_text(encoding="utf-8")
            pairings = (out1 / "02-planner-delta.svg").read_text(encoding="utf-8")
            failures = (out1 / "03-failures.svg").read_text(encoding="utf-8")

            self.assertIn("20", headline)
            self.assertIn("$1.25", headline)
            self.assertNotIn("SHOULD_NEVER_APPEAR_IN_CARD", pairings)
            self.assertNotIn("<script>", pairings)
            self.assertIn("&lt;script&gt;", pairings)
            self.assertIn("validation", failures)
            self.assertIn("exception:provider_error", failures)

    def test_cli_runs_end_to_end_on_json_files(self) -> None:
        lb, cards = _sample_data()
        with tempfile.TemporaryDirectory() as tmp:
            lb_path = Path(tmp) / "v2-leaderboard.json"
            cards_path = Path(tmp) / "v2-cards.json"
            out_dir = Path(tmp) / "svgs"
            lb_path.write_text(json.dumps(lb), encoding="utf-8")
            cards_path.write_text(json.dumps(cards), encoding="utf-8")
            code = _MOD.main([
                "--leaderboard", str(lb_path),
                "--cards", str(cards_path),
                "--out", str(out_dir),
            ])
            self.assertEqual(code, 0)
            self.assertEqual(len(list(out_dir.glob("*.svg"))), 4)


if __name__ == "__main__":
    unittest.main()
