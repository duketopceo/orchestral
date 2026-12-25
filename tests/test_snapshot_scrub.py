"""U11: the snapshot builder's no-`run_ids` path renders run keys from the scrubbed copy.

`build_snapshot` over an unscrubbed store must not carry answer-key material,
hidden-test names, completion text or home paths into any published key.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from orchestral.privacy import _names_graded_key, scrub_all, withhold_graded_keys
from orchestral.storage import RunStore
from orchestral.web import snapshot

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "observatory"
_SPEC = importlib.util.spec_from_file_location(
    "build_fixture_corpus", ROOT / "scripts" / "build-fixture-corpus.py")
assert _SPEC and _SPEC.loader
corpus = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(corpus)

HIDDEN_TEST_SOURCE = "def test_member_hidden_oracle(): assert HIDDEN_ORACLE_SOURCE"
REFERENCE_BODY = "REFERENCE_SOLUTION_BODY_9731"
COMPLETION = "CANDIDATE_COMPLETION_TEXT_4412"
PROMPT = "TASK_PROMPT_TEXT_5520"
HOME_PATH = "/home/someone/secret-project"


class TestSnapshotRunKeysAreScrubbed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        root = cls.tmp / "runs"
        corpus.build_corpus(root, "single")
        store = RunStore(root)
        cls.run_id = store.list_runs(limit=None)[0].run_id
        run_dir = Path(store.get_run(cls.run_id).run_dir)
        (run_dir / "report.json").write_text(json.dumps({
            "passes": True,
            "execution": {
                "ok": True,
                "fail_to_pass": ["test_member_hidden_oracle"],
                "test_files": {"tests/test_hidden.py": HIDDEN_TEST_SOURCE},
                "reference": REFERENCE_BODY,
                "expected": REFERENCE_BODY,
                "output_tail": f"ran in {HOME_PATH}",
            },
        }))
        with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "llm_call",
                "input": {"messages": [{"role": "user", "content": PROMPT}]},
                "output": {"content": COMPLETION, "finish_reason": "stop"},
            }) + "\n")
        with zipfile.ZipFile(run_dir / "artifact.zip", "w") as zf:
            zf.writestr("repo/app.py", "print('changed')\n")
        cls.snap = snapshot.build_snapshot(
            store, FIXTURES / "tasks", FIXTURES / "models",
            groups_file=FIXTURES / "groups.yaml", run_ids=None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run_text(self) -> str:
        rid = snapshot.enc(self.run_id)
        keys = [k for k in self.snap if k.startswith(f"run/{rid}")]
        self.assertTrue(keys, "no per-run keys rendered")
        return json.dumps({k: self.snap[k] for k in keys})

    def test_run_keys_carry_no_answer_key_or_hidden_test_material(self):
        text = self._run_text()
        for needle in (REFERENCE_BODY, HIDDEN_TEST_SOURCE, "test_member_hidden_oracle",
                       "fail_to_pass", "test_files"):
            self.assertNotIn(needle, text)

    def test_run_keys_carry_no_message_content_or_home_paths(self):
        text = self._run_text()
        for needle in (COMPLETION, PROMPT, HOME_PATH, "/home/someone"):
            self.assertNotIn(needle, text)
        self.assertNotIn('"content"', text)


HIDDEN_STEM = "member_parser_9042"
HIDDEN_PATH = f"tests/test_member_{HIDDEN_STEM}.py"
ASSERT_TEXT = "assert 3 == 5 SECRET_ASSERT_7781"


class TestRepoSuiteReportIsScrubbed(unittest.TestCase):
    """A v4-wide repo-suite report echoes hidden test names and assertion text
    through `output_tail`, `member_results` keys and `verify_command`."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        runs = cls.tmp / "runs"
        corpus.build_corpus(runs, "single")
        store = RunStore(runs)
        run_id = store.list_runs(limit=None)[0].run_id
        run_dir = Path(store.get_run(run_id).run_dir)
        cls.tail = (
            f"FAILED {HIDDEN_PATH}::test_y - {ASSERT_TEXT}\n"
            f"E   {ASSERT_TEXT}\n1 failed, 4 passed in 0.3s")
        execution = {
            "ok": False,
            "granularity": "command",
            "fixture_id": "fx1",
            "verify_command": ["python", "-m", "pytest", HIDDEN_PATH],
            "fail_to_pass": [f"test_member_{HIDDEN_STEM}"],
            "output_tail": cls.tail,
            "member_results": {HIDDEN_STEM: {"passed": False, "targeted": True, "tests": 2,
                                             "failures": 1, "errors": 0, "skipped": 0}},
            "members_total": 1,
            "members_passed": 0,
            "members_orchestrator_miss": 0,
            "members_worker_miss": 1,
            "tests_run": 2,
        }
        (run_dir / "report.json").write_text(json.dumps({"passes": False, "execution": execution}))
        with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "execution", "report": execution}) + "\n")
        cls.pub = cls.tmp / "pub"
        scrub_all(runs, cls.pub)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_no_hidden_name_path_or_assertion_text_published(self):
        files = [p for p in self.pub.rglob("*") if p.is_file()]
        self.assertTrue(files)
        text = "\n".join(p.read_text(encoding="utf-8") for p in files
                         if p.name != "manifest.json")
        for needle in (HIDDEN_STEM, HIDDEN_PATH, ASSERT_TEXT, "SECRET_ASSERT_7781",
                       "test_member_"):
            self.assertNotIn(needle, text)

    def test_aggregate_counts_survive_and_tail_length_is_recorded(self):
        report = next(self.pub.rglob("report.json"))
        execution = json.loads(report.read_text())["execution"]
        self.assertEqual(execution["members_total"], 1)
        self.assertEqual(execution["members_passed"], 0)
        self.assertEqual(execution["members_worker_miss"], 1)
        self.assertNotIn("output_tail", execution)
        self.assertEqual(execution["output_tail_withheld"], {"chars": len(self.tail)})

    def test_each_withheld_field_is_named_in_manifest(self):
        manifest = json.loads((self.pub / "manifest.json").read_text())
        names = {k for item in manifest[0]["scrub_withheld"] if item["file"] == "report.json"
                 for k in item.get("graded_keys", [])}
        self.assertTrue({"member_results", "verify_command", "output_tail",
                         "fail_to_pass"} <= names, names)

    def test_non_repo_suite_output_tail_is_untouched(self):
        plain = {"ok": True, "output_tail": "Ran 3 tests\nOK", "tests_run": 3}
        self.assertEqual(withhold_graded_keys(plain), plain)


class TestRepoSuiteErrorTextIsWithheld(unittest.TestCase):
    ERROR = f"ExceptionError: {HIDDEN_PATH} {ASSERT_TEXT}"

    def test_error_text_and_its_copy_in_the_report_are_withheld(self):
        report = {"errors": ["stale: " + self.ERROR, self.ERROR],
                  "revalidated": {"errors_was": [self.ERROR], "score_was": 0.5}, "execution": {
            "fail_to_pass": [], "error": self.ERROR, "member_results_error": self.ERROR,
            "errors": 2}}
        found: set[str] = set()
        out = withhold_graded_keys(report, found)
        self.assertNotIn(HIDDEN_STEM, json.dumps(out))
        self.assertEqual(out["execution"]["error_withheld"], {"chars": len(self.ERROR)})
        self.assertEqual(out["execution"]["errors"], 2)
        self.assertEqual(len(out["errors"]), 2)
        self.assertEqual(out["revalidated"]["score_was"], 0.5)
        self.assertTrue({"error", "errors", "member_results_error"} <= found)

    def test_error_text_outside_a_repo_suite_is_untouched(self):
        plain = {"errors": ["boom"], "execution": {"error": "boom", "ok": False}}
        self.assertEqual(withhold_graded_keys(plain), plain)

    def test_escaped_answer_key_name_in_unparseable_json_is_recognised(self):
        self.assertTrue(_names_graded_key('{"expecte\\u0064": "ANSWER"'))
        self.assertFalse(_names_graded_key('{"note": "ANSWER"'))

    def test_unparseable_json_naming_an_answer_key_is_not_published_as_text(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "runs" / "r1"
            run.mkdir(parents=True)
            (run / "run.json").write_text("{}")
            (run / "report.json").write_text('{"fail_to_pass": ["' + HIDDEN_STEM)
            (run / "events.jsonl").write_text(
                '{"type": "ok"}\n{"fail_to_pass": ["' + HIDDEN_STEM + "\n")
            pub = Path(td) / "pub"
            scrub_all(Path(td) / "runs", pub)
            self.assertFalse((pub / "r1/report.json").exists())
            self.assertEqual((pub / "r1/events.jsonl").read_text().splitlines()[0], '{"type": "ok"}')
            for path in pub.rglob("*.json*"):
                self.assertNotIn(HIDDEN_STEM, path.read_text())


class TestScrubbedArtifactReachesMirror(unittest.TestCase):
    def test_artifact_dir_members_map_to_worker_member_keys(self):
        from orchestral import cf
        tmp = Path(tempfile.mkdtemp())
        try:
            run = tmp / "run"
            (run / "artifact" / "repo").mkdir(parents=True)
            (run / "artifact" / "repo" / "app.py").write_text("x = 1\n")
            (run / "report.json").write_text("{}")
            files = cf._collect_files(run)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertIn("artifact.members/repo/app.py", files)
        self.assertIn("report.json", files)
        self.assertFalse([k for k in files if k.startswith("artifact/")])


if __name__ == "__main__":
    unittest.main()
