from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from orchestral.config import V2_CORE_SUITE, load_group_tasks
from orchestral.export import PUBLIC_FORBIDDEN_FIELDS, build_public_snapshot, write_public_snapshot
from orchestral.storage import RunMeta, RunStore
from orchestral.web.state import card_payload, pairings_payload, thread_context


def _run(
    run_id: str,
    task_id: str,
    *,
    orchestrator: str = "orch/pro",
    worker: str = "worker/flash",
    passes: bool = True,
    cost: float = 0.02,
    status: str = "finished",
    failure_reason: str | None = None,
    group: str = V2_CORE_SUITE,
    holdout: bool = False,
) -> RunMeta:
    return RunMeta(
        run_id=run_id,
        orchestrator=orchestrator,
        task_id=task_id,
        worker=worker,
        status=status,
        started_at="2026-12-23T00:00:00+00:00",
        finished_at="2026-12-23T00:01:00+00:00" if status == "finished" else None,
        total_cost_usd=cost,
        score=1.0 if passes else 0.0,
        passes=passes if status == "finished" else None,
        failure_reason=failure_reason,
        run_group=group,
        config={"holdout": holdout},
        run_dir="/secret/host/path/should-not-export",
    )


class PublicSnapshotExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.suite = load_group_tasks("groups.yaml")[V2_CORE_SUITE]

    def test_snapshot_matches_state_basis_and_excludes_holdout_and_forbidden_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "runs")
            # Complete 10/10 pairing with 1 failed run whose cost must stay in all-runs total
            for idx, tid in enumerate(self.suite):
                store.index_meta(_run(f"ok-{idx}", tid, passes=True, cost=0.01))
            store.index_meta(
                _run(
                    "fail-extra",
                    self.suite[0],
                    passes=False,
                    cost=0.50,
                    status="failed",
                    failure_reason="exception:provider_error",
                )
            )
            # Holdout-only pairing must never appear in public snapshot
            store.index_meta(
                _run(
                    "ho-1",
                    self.suite[0],
                    orchestrator="orch/secret",
                    worker="worker/secret",
                    holdout=True,
                )
            )
            # Stray legacy non-suite task mistakenly tagged with v2-core-10
            store.index_meta(_run("stray-1", "landing-page", cost=99.0))

            # A dry run, and a holdout run marked only in its manifest, never count
            dry = _run("dry-1", self.suite[0])
            dry.dry_run = True
            store.index_meta(dry)
            held_dir = Path(tmp) / "runs" / "held-1"
            held_dir.mkdir(parents=True)
            (held_dir / "manifest.json").write_text('{"holdout": true}', encoding="utf-8")
            held = _run("held-1", self.suite[0])
            held.run_dir = str(held_dir)
            store.index_meta(held)

            expected = pairings_payload(store, tasks_dir="tasks", group=V2_CORE_SUITE)
            lb, cards = build_public_snapshot(store, tasks_dir="tasks", group=V2_CORE_SUITE)

            self.assertEqual(lb["suite"], V2_CORE_SUITE)
            self.assertEqual(len(lb["rows"]), 1)
            row = lb["rows"][0]
            self.assertEqual(row["runs"], 11)
            self.assertEqual(row["finished"], 10)
            self.assertEqual(row["passed"], 10)
            self.assertAlmostEqual(row["cost_total"], 0.60, places=6)
            self.assertEqual(lb["totals"]["runs"], 11)
            self.assertAlmostEqual(lb["totals"]["cost_total_usd"], 0.60, places=6)
            self.assertEqual(lb["totals"]["failures_by_reason"]["exception:provider_error"], 1)

            expected_eligible = sum(
                1 for r in expected["rows"]
                if not r.get("holdout_only") and not r.get("low_sample") and not r.get("low_n_best")
            )
            self.assertEqual(cards["eligible_count"], expected_eligible)
            self.assertEqual(cards["totals"]["runs"], lb["totals"]["runs"])
            self.assertEqual(cards["totals"]["cost_total_usd"], lb["totals"]["cost_total_usd"])

            serialized = json.dumps({"lb": lb, "cards": cards})
            for forbidden in PUBLIC_FORBIDDEN_FIELDS:
                self.assertNotIn(f'"{forbidden}"', serialized)
            self.assertNotIn("/secret/host/path", serialized)
            self.assertNotIn("orch/secret", serialized)

            out_dir = Path(tmp) / "public"
            lb_path, cards_path = write_public_snapshot(
                store, out_dir, tasks_dir="tasks", group=V2_CORE_SUITE
            )
            self.assertTrue(lb_path.exists())
            self.assertTrue(cards_path.exists())
            self.assertEqual(json.loads(lb_path.read_text(encoding="utf-8")), lb)
            self.assertEqual(json.loads(cards_path.read_text(encoding="utf-8")), cards)

    def test_cards_never_rank_a_pairing_that_missed_a_suite_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "runs")
            for i, tid in enumerate(self.suite):
                store.index_meta(_run(f"ten-{i}", tid, worker="worker/ten", passes=i % 2 == 0))
            for i, tid in enumerate(self.suite[:9]):
                store.index_meta(_run(f"nine-{i}", tid, worker="worker/nine"))
            store.index_meta(_run("nine-stray", "landing-page", worker="worker/nine"))
            for kind, target in (("group", V2_CORE_SUITE), ("pairing", "orch/pro|worker/ten")):
                card = card_payload(store, kind, target, group=V2_CORE_SUITE,
                                    tasks_dir="tasks", groups_file="groups.yaml")
                assert card is not None
                self.assertEqual(card["lens"]["selected_target"], "orch/pro|worker/ten", kind)
                self.assertNotIn("worker/nine", card["lens"]["reason"], kind)
                self.assertNotIn("worker/nine", card["story"]["claim"], kind)
                if kind == "group":
                    self.assertEqual((card["runs"], card["passed"], card["tasks"]), (19, 14, 10))
            ctx = thread_context(store, "group", V2_CORE_SUITE, groups_file="groups.yaml")
            self.assertEqual(ctx["top"]["worker"], "worker/ten")


if __name__ == "__main__":
    unittest.main()
