import tempfile
import unittest
from pathlib import Path

from orchestral.config import (
    V2_CORE_SUITE,
    ConfigError,
    find_task,
    load_group_tasks,
    load_groups,
    load_task,
)
from orchestral.stats import pairing_leaderboard
from orchestral.storage import RunMeta, RunStore
from orchestral.web.state import pairings_payload


def _make_run(
    run_id: str,
    task_id: str,
    *,
    orchestrator: str = "orch/a",
    worker: str = "worker/b",
    passes: bool | None = True,
    cost: float = 0.01,
    group: str = V2_CORE_SUITE,
    status: str = "finished",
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
        passes=passes,
        run_group=group,
        dry_run=False,
    )


class V2CoreSuiteConfigTests(unittest.TestCase):
    def test_v2_core_10_exists_and_all_specs_load(self) -> None:
        groups = load_groups("groups.yaml")
        self.assertIn(V2_CORE_SUITE, groups)
        self.assertIn("label", groups[V2_CORE_SUITE])
        self.assertIn("description", groups[V2_CORE_SUITE])

        suite_map = load_group_tasks("groups.yaml")
        self.assertIn(V2_CORE_SUITE, suite_map)
        suite = suite_map[V2_CORE_SUITE]
        self.assertEqual(len(suite), 10)
        self.assertEqual(len(set(suite)), 10)
        self.assertEqual(sum(1 for t in suite if t.startswith("v3-")), 6)
        self.assertEqual(sum(1 for t in suite if t.startswith("v4-wide-")), 4)

        for task_id in suite:
            path = find_task(task_id, "tasks")
            self.assertIsNotNone(path, f"missing task spec for {task_id}")
            assert path is not None
            spec = load_task(path)
            self.assertEqual(spec.id, task_id)

    def test_load_groups_and_tasks_fail_closed_on_invalid_tasks(self) -> None:
        cases = {
            "empty": "groups:\n  s:\n    label: S\n    tasks: []\n",
            "duplicate": "groups:\n  s:\n    label: S\n    tasks: [a, a]\n",
            "non_string": "groups:\n  s:\n    label: S\n    tasks: [a, 123]\n",
            "blank": "groups:\n  s:\n    label: S\n    tasks: ['  ']\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in cases.items():
                p = Path(tmp) / f"{name}.yaml"
                p.write_text(body, encoding="utf-8")
                with self.subTest(case=name):
                    with self.assertRaises(ConfigError):
                        load_groups(p)
                    with self.assertRaises(ConfigError):
                        load_group_tasks(p)


class V2CoreSuiteLeaderboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.suite = load_group_tasks("groups.yaml")[V2_CORE_SUITE]

    def test_incomplete_9_of_10_pairing_is_ineligible_even_with_many_runs(self) -> None:
        runs: list[RunMeta] = []
        # 9/10 tasks x 2 replicates = 18 evidence runs (well above MIN_LEADERBOARD_SAMPLES)
        for rep in (1, 2):
            for idx, tid in enumerate(self.suite[:9]):
                runs.append(_make_run(f"p9-{rep}-{idx}", tid, worker="worker/incomplete"))
        # Complete 10/10 tasks x 1 replicate = 10 evidence runs
        for idx, tid in enumerate(self.suite):
            runs.append(_make_run(f"p10-{idx}", tid, worker="worker/complete", cost=0.02))

        board = pairing_leaderboard(runs, required_tasks=self.suite)
        by_worker = {r.worker: r for r in board}

        self.assertTrue(by_worker["worker/incomplete"].low_sample)
        self.assertFalse(by_worker["worker/incomplete"].on_frontier)
        self.assertEqual(by_worker["worker/incomplete"].tasks_covered, 9)

        self.assertFalse(by_worker["worker/complete"].low_sample)
        self.assertTrue(by_worker["worker/complete"].on_frontier)
        self.assertEqual(by_worker["worker/complete"].tasks_covered, 10)
        self.assertEqual(board[0].worker, "worker/complete")

    def test_legacy_v1_tasks_are_excluded_from_v2_metrics(self) -> None:
        runs = [
            _make_run(f"v2-{idx}", tid, passes=True, cost=0.01)
            for idx, tid in enumerate(self.suite)
        ]
        runs.extend([
            _make_run("v1-1", "landing-page", passes=False, cost=9.99, group="v1-legacy"),
            _make_run("v1-2", "code-fizzbuzz", passes=False, cost=5.00, group=V2_CORE_SUITE),
        ])

        board = pairing_leaderboard(runs, required_tasks=self.suite)
        self.assertEqual(len(board), 1)
        row = board[0]
        self.assertEqual(row.runs, 10)
        self.assertEqual(row.tasks_covered, 10)
        self.assertEqual(row.passed, 10)
        self.assertAlmostEqual(row.cost_total, 0.10, places=6)
        self.assertFalse(row.low_sample)

    def test_pairings_payload_enforces_complete_suite_and_population_basis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "runs")
            # 9/10 tasks x 2 reps = 18 evidence runs for this pairing
            for rep in (1, 2):
                for idx, tid in enumerate(self.suite[:9]):
                    store.index_meta(
                        _make_run(
                            f"inc-{rep}-{idx}",
                            tid,
                            orchestrator="orch/x",
                            worker="worker/nine",
                            cost=0.01,
                        )
                    )
            # Stray non-suite task mistakenly tagged with v2-core-10 group
            store.index_meta(
                _make_run(
                    "stray-1",
                    "landing-page",
                    orchestrator="orch/x",
                    worker="worker/nine",
                    passes=False,
                    cost=4.50,
                )
            )

            payload = pairings_payload(store, tasks_dir="tasks", group=V2_CORE_SUITE)
            self.assertEqual(len(payload["rows"]), 1)
            row = payload["rows"][0]
            self.assertEqual(row["runs"], 18)
            self.assertEqual(row["tasks_covered"], 9)
            self.assertAlmostEqual(row["cost_total"], 0.18, places=6)
            self.assertTrue(row["low_sample"])
            self.assertTrue(row["low_n_best"])
            self.assertEqual(payload["summary"]["best_eligible"], 0)
            self.assertEqual(payload["lenses"][0]["ranking"], [])


if __name__ == "__main__":
    unittest.main()
