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


if __name__ == "__main__":
    unittest.main()
