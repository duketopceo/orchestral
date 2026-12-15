"""U10: output tokens per full pass, over verdicted evidence runs (cost per pass
counts every real run)."""

from __future__ import annotations

import tempfile
import unittest

from orchestral.stats import pairing_leaderboard
from orchestral.storage import RunMeta, RunStore
from orchestral.web import state


def _run(rid: str, *, passes: bool | None, out_tokens: int, status: str = "finished",
         failure_reason: str | None = None) -> RunMeta:
    return RunMeta(
        run_id=rid, orchestrator="o/m", task_id="t", worker="w/m", status=status,
        started_at="2026-12-01T00:00:00+00:00", total_cost_usd=0.01,
        total_input_tokens=1000, total_output_tokens=out_tokens, passes=passes,
        failure_reason=failure_reason, run_group="g")


class TestOutputTokensPerPass(unittest.TestCase):
    def test_four_evidence_runs_two_passes_forty_thousand_tokens(self):
        runs = [_run("a", passes=True, out_tokens=5_000),
                _run("b", passes=True, out_tokens=15_000),
                _run("c", passes=False, out_tokens=10_000),
                _run("d", passes=False, out_tokens=10_000)]
        row = pairing_leaderboard(runs)[0]
        self.assertEqual(row.output_tokens_per_pass, 20_000)
        # the CLI --json shape is golden-pinned: the field rides the web payload only
        self.assertNotIn("output_tokens_per_pass", row.to_dict())

    def test_no_full_pass_is_none(self):
        runs = [_run("a", passes=False, out_tokens=9_000),
                _run("b", passes=False, out_tokens=9_000)]
        row = pairing_leaderboard(runs)[0]
        self.assertIsNone(row.output_tokens_per_pass)

    def test_infra_and_blocked_runs_leave_numerator_and_denominator(self):
        runs = [_run("a", passes=True, out_tokens=5_000),
                _run("b", passes=False, out_tokens=15_000),
                _run("infra", passes=None, out_tokens=900_000, status="failed",
                     failure_reason="exception:ConnectionError"),
                _run("blocked", passes=None, out_tokens=900_000, status="failed",
                     failure_reason="provider_blocked")]
        row = pairing_leaderboard(runs)[0]
        self.assertEqual(row.output_tokens_per_pass, 20_000)

    def test_pairings_payload_carries_the_field(self):
        runs = [_run("a", passes=True, out_tokens=5_000),
                _run("b", passes=True, out_tokens=15_000),
                _run("c", passes=False, out_tokens=10_000),
                _run("d", passes=False, out_tokens=10_000)]
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(tmp)
            for r in runs:
                store.index_meta(r)
            payload = state.pairings_payload(store)
        self.assertEqual(payload["rows"][0]["output_tokens_per_pass"], 20_000)

    def test_pairing_card_shows_it_on_the_billed_spend_chip(self):
        runs = [_run("a", passes=True, out_tokens=5_000),
                _run("b", passes=True, out_tokens=15_000),
                _run("c", passes=False, out_tokens=10_000),
                _run("d", passes=False, out_tokens=10_000)]
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(tmp)
            for r in runs:
                store.index_meta(r)
            card = state.card_payload(store, "pairing", "o/m|w/m")
        assert card is not None
        self.assertEqual(card["output_tokens_per_pass"], 20_000)
        chip = next(c for c in card["story"]["metrics"] if c["id"] == "cost")
        self.assertEqual(chip["label"], "Billed spend")
        self.assertIn("20.0k output tokens per pass", chip["detail"])
        # no provider-priced calls were recorded, so the spend is rate-card
        self.assertEqual(card["cost_basis"], "calibrated")
        self.assertTrue(chip["detail"].startswith("Calibrated from the rate card"))
        self.assertNotIn("billed by the provider", chip["detail"].lower())


if __name__ == "__main__":
    unittest.main()
