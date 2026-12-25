"""Tests for scrub/publish: binary passthrough, widened redaction, allowlist, manifest.

The publication policy is a fail-closed allow, so it is tested in both
directions: content that cannot be redacted is withheld even when its name says
otherwise, and approved media is never withheld because a signature check
reached too far.
"""

from __future__ import annotations

import bz2
import contextlib
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from orchestral import privacy
from orchestral.apistub import check_api
from orchestral.extract import check_extraction
from orchestral.planners import TINY_PNG as PNG_BYTES
from orchestral.privacy import scrub_all, scrub_run, scrub_text
from orchestral.sqlexec import run_sql_check


def _make_run(runs_dir: Path, name: str = "o/t/w/abc123", files: dict[str, bytes] | None = None) -> Path:
    run_dir = runs_dir / name
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "abc123",
        "orchestrator": "org/orch",
        "task_id": "t",
        "worker": "org/work",
        "status": "finished",
        "score": 8.5,
        "passes": True,
        "total_cost_usd": 0.01,
    }))
    for fname, data in (files or {}).items():
        (run_dir / fname).write_bytes(data)
    return run_dir


def _fake_key(prefix: str, body: str) -> str:
    """Assemble credential-shaped test input at runtime.

    Key-shaped literals in source trip secret scanners even when fake,
    so tests build them from prefix + body fragments.
    """
    return prefix + body


def manifest_blocked(out_dir: Path) -> dict[str, dict[str, str]]:
    """Blocked-file records from the first run's manifest entry, keyed by filename."""
    manifest = json.loads((out_dir / "manifest.json").read_text())
    return {item["file"]: item for item in manifest[0]["scrub_blocked"]}


class TestScrubText(unittest.TestCase):
    def test_redacts_widened_credential_patterns(self):
        text = (
            "keys: "
            + _fake_key("sk-or-", "abcdef1234567890abcdef1234") + " "
            + _fake_key("sk-", "abcdef1234567890abcdef1234") + " "
            + _fake_key("sk-ant-", "api03-abcdef1234567890abcdef") + " "
            + _fake_key("ghp_", "abcdef1234567890abcdef1234567890ab") + " "
            + _fake_key("github_pat_", "11ABCDEFG0abcdef1234567890_abcdef1234567890abcdef1234567890abcdef") + " "
            + _fake_key("AKIA", "IOSFODNN7EXAMPLE") + " "
            + _fake_key("AIza", "SyD4iE2xVSpkLLOXoyq2uexnFX1XvvWWi70") + " "
            + _fake_key("gsk_", "abcdef1234567890abcdef1234567890") + " "
            + _fake_key("xai-", "abcdef1234567890abcdef1234567890")
        )
        out = scrub_text(text)
        for token in ("sk-or-abc", "sk-abcdef", "sk-ant", "ghp_", "github_pat_",
                      "AKIA", "AIza", "gsk_", "xai-"):
            self.assertNotIn(token, out, token)
        self.assertIn("[REDACTED_api_key]", out)

    def test_redacts_pem_and_windows_paths(self):
        pem = "-----BEGIN PRIVATE " + "KEY-----\nMIIabc\n-----END PRIVATE " + "KEY-----"
        out = scrub_text(pem + " at C:\\Users\\alice\\secret.txt")
        self.assertNotIn("MIIabc", out)
        self.assertNotIn("C:\\Users\\alice", out)

    def test_strips_url_userinfo(self):
        out = scrub_text("base_url=https://user:pass@llm.internal.corp/v1")
        self.assertNotIn("user:pass", out)
        self.assertIn("[REDACTED_AUTH]@", out)

    def test_redacts_internal_hostnames(self):
        out = scrub_text("endpoint llm.internal.corp resolved")
        self.assertNotIn("llm.internal.corp", out)


class TestScrubRun(unittest.TestCase):
    def test_binary_png_roundtrips_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"screenshot.png": PNG_BYTES})
            out = scrub_run(src, Path(td) / "pub")
            self.assertEqual((out / "screenshot.png").read_bytes(), PNG_BYTES)

    def test_png_with_secret_bytes_not_rewritten(self):
        payload = PNG_BYTES + _fake_key("sk-or-", "abcdef1234567890abcdef1234").encode()
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"artifact.png": payload})
            out = scrub_run(src, Path(td) / "pub")
            self.assertEqual((out / "artifact.png").read_bytes(), payload)

    def test_jsonl_secrets_redacted(self):
        line = json.dumps({"key": _fake_key("sk-or-", "abcdef1234567890abcdef1234"), "p": "/home/u/x"})
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"events.jsonl": (line + "\n").encode()})
            out = scrub_run(src, Path(td) / "pub")
            text = (out / "events.jsonl").read_text()
            self.assertNotIn("sk-or-abc", text)
            self.assertNotIn("/home/u", text)

    def test_url_userinfo_stripped_in_run_json(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs")
            meta = json.loads((src / "run.json").read_text())
            meta["config"] = {"worker": {"base_url": "https://user:pass@llm.internal.corp/v1"}}
            (src / "run.json").write_text(json.dumps(meta))
            out = scrub_run(src, Path(td) / "pub")
            text = (out / "run.json").read_text()
            self.assertNotIn("user:pass", text)
            self.assertNotIn("internal.corp", text)

    def test_non_allowlisted_files_stay_behind(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={
                "notes.txt": b"do not publish",
                ".env": b"SECRET=1",
                "artifact.html": b"<html></html>",
            })
            out = scrub_run(src, Path(td) / "pub")
            self.assertFalse((out / "notes.txt").exists())
            self.assertFalse((out / ".env").exists())
            self.assertTrue((out / "artifact.html").exists())

    def test_review_json_is_published(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={
                "review.json": b'{"run_quality": "clean", "key": "sk-or-abc123456789012345678901234"}',
            })
            out = scrub_run(src, Path(td) / "pub")
            self.assertTrue((out / "review.json").exists())
            self.assertNotIn("sk-or-", (out / "review.json").read_text())

    def test_malformed_json_falls_back_to_text_scrub(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs")
            (src / "report.json").write_text('{"partial": true, "key": "' + _fake_key("sk-or-", "abcdef1234567890abcdef1234") + '"')
            out = scrub_run(src, Path(td) / "pub")
            text = (out / "report.json").read_text()
            self.assertNotIn("sk-or-abc", text)
            self.assertIn("partial", text)


class TestScrubAllManifest(unittest.TestCase):
    def test_manifest_indexes_runs(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1")
            _make_run(runs_dir, "o2/t2/w2/run2")
            out_dir = Path(td) / "pub"
            copied = scrub_all(runs_dir, out_dir)
            self.assertEqual(len(copied), 2)
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertEqual(len(manifest), 2)
            self.assertEqual(manifest[0]["run_id"], "abc123")
            self.assertIn("run", manifest[0])

    def test_manifest_tolerates_malformed_run_json(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/bad")
            (run_dir / "run.json").write_text("{not json")
            out_dir = Path(td) / "pub"
            copied = scrub_all(runs_dir, out_dir)
            self.assertEqual(len(copied), 1)
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertEqual(len(manifest), 1)
            self.assertNotIn("run_id", manifest[0])


class TestScrubArchivePolicy(unittest.TestCase):
    def test_archive_omitted_and_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.zip").write_bytes(b"PK\x03\x04 not a readable zip")
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.zip").exists())
            manifest = json.loads((out_dir / "manifest.json").read_text())
            omissions = manifest[0]["scrub_omissions"]
            self.assertEqual([o["file"] for o in omissions], ["artifact.zip"])
            self.assertIn("cannot be redacted", omissions[0]["reason"])
            self.assertIn("o/t/w/run1", stderr.getvalue())

    def test_unapproved_archive_extensions_are_omitted(self):
        for suffix in (".7z", ".bz2", ".xz", ".rar"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as td:
                runs_dir = Path(td) / "runs"
                run_dir = _make_run(runs_dir, "o/t/w/run1")
                (run_dir / f"artifact{suffix}").write_bytes(b"harmless archive fixture")
                out_dir = Path(td) / "pub"

                with contextlib.redirect_stderr(io.StringIO()):
                    scrub_all(runs_dir, out_dir)

                self.assertFalse((out_dir / "o/t/w/run1" / f"artifact{suffix}").exists())
                manifest = json.loads((out_dir / "manifest.json").read_text())
                self.assertEqual(
                    [item["file"] for item in manifest[0]["scrub_omissions"]],
                    [f"artifact{suffix}"],
                )
                self.assertEqual(manifest[0]["scrub_blocked"][0]["status"], "blocked")

    def test_database_extensions_are_omitted(self):
        for suffix in (".db", ".sqlite", ".sqlite3"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as td:
                runs_dir = Path(td) / "runs"
                run_dir = _make_run(runs_dir, "o/t/w/run1")
                (run_dir / f"artifact{suffix}").write_bytes(b"harmless database fixture")
                out_dir = Path(td) / "pub"

                with contextlib.redirect_stderr(io.StringIO()):
                    scrub_all(runs_dir, out_dir)

                self.assertFalse((out_dir / "o/t/w/run1" / f"artifact{suffix}").exists())
                manifest = json.loads((out_dir / "manifest.json").read_text())
                self.assertEqual(
                    [item["file"] for item in manifest[0]["scrub_omissions"]],
                    [f"artifact{suffix}"],
                )

    def test_unknown_binary_is_omitted(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.bin").write_bytes(b"harmless\x00binary fixture")
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.bin").exists())
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertEqual(manifest[0]["scrub_omissions"][0]["file"], "artifact.bin")
            self.assertIn("binary", manifest[0]["scrub_omissions"][0]["reason"])

    def test_archive_signature_blocks_approved_binary_name(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.png").write_bytes(b"PK\x03\x04harmless archive fixture")
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.png").exists())
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertIn("archive", manifest[0]["scrub_omissions"][0]["reason"])

    def test_other_binaries_still_copied(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                scrub_all(runs_dir, out_dir)

            self.assertTrue((out_dir / "o/t/w/run1" / "artifact.png").exists())
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertNotIn("scrub_omissions", manifest[0])
            self.assertEqual(stderr.getvalue(), "")

    def test_manifest_requires_manual_inspection_and_second_scanner(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1")
            out_dir = Path(td) / "pub"

            scrub_all(runs_dir, out_dir)

            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertEqual(manifest[0]["scrub_policy"], "fail_closed")
            self.assertTrue(manifest[0]["publication_review"]["manual_inspection_required"])
            self.assertTrue(manifest[0]["publication_review"]["second_scanner_required"])

    def test_scrub_all_removes_stale_blocked_output(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1")
            out_dir = Path(td) / "pub"
            stale = out_dir / "o/t/w/run1/artifact.db"
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b"stale database fixture")
            scrub_all(runs_dir, out_dir)
            self.assertFalse(stale.exists())

    def test_text_redaction_still_applies_alongside_archive_skip(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.zip").write_bytes(b"PK\x03\x04 not a readable zip")
            secret = "sk-or-" + "a" * 30
            (run_dir / "worker-0.json").write_text(json.dumps({"completion": {"content": secret}}))
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.zip").exists())
            scrubbed = (out_dir / "o/t/w/run1" / "worker-0.json").read_text()
            self.assertNotIn(secret, scrubbed)
            self.assertIn("REDACTED", scrubbed)



class TestScrubWithholdsTheAnswerKey(unittest.TestCase):
    """A published run must not carry the graded answer.

    The report fixtures below are produced by the real validators from a wrong
    candidate, so every one of them took the mismatch path — the path that used
    to write the expected values into `report.json`. Each test then reads every
    byte the publish path wrote and asserts the known answer value is in none of
    it.
    """

    EXTRACT_KEY = "ZX-9911-Q"
    EXTRACT_TOTAL = "8812.5"
    SQL_ANSWER = "424.0"
    API_KEY_VALUE = "KETTLE-9000"

    def _extract_report(self) -> dict:
        metadata = {
            "fields": {
                "invoice_id": {"type": "str", "required": True},
                "total": {"type": "number", "required": True},
            },
            "expected": {"invoice_id": self.EXTRACT_KEY, "total": 8812.5},
        }
        wrong = json.dumps({"invoice_id": "ZX-0000-X", "total": 1.0})
        report = check_extraction(metadata, wrong)
        self.assertFalse(report["passes"])
        return report

    def _sql_report(self) -> dict:
        metadata = {
            "schema": ["CREATE TABLE t (grp TEXT, val REAL)"],
            "seed": ["INSERT INTO t VALUES ('alpha', 424.0), ('beta', 7.5)"],
            "reference_sql": "SELECT grp, val FROM t ORDER BY grp",
        }
        wrong = "SELECT grp, val FROM t ORDER BY grp DESC LIMIT 1"
        report = run_sql_check(metadata, wrong)
        self.assertFalse(report["match"])
        return report

    def _api_report(self) -> dict:
        metadata = {
            "calls": [
                {"method": "POST", "path": "/v1/orders", "json": {"sku": self.API_KEY_VALUE}},
                {"method": "GET", "path": "/v1/inventory/kettles"},
            ],
            "stub": [
                {"method": "POST", "path": "/v1/orders", "status": 201, "json": {"id": 77}},
                {"method": "GET", "path": "/v1/inventory/kettles", "status": 200, "json": {"n": 3}},
                {"method": "GET", "path": "/v1/health", "status": 200, "json": {"ok": True}},
            ],
            "strict": True,
        }
        # the candidate calls a route the task never expected, so the expected
        # routes appear only through the report's `missing` field
        candidate = json.dumps([{"method": "GET", "path": "/v1/health"}])
        report = check_api(metadata, candidate)
        self.assertFalse(report["passes"])
        return report

    def _publish(self, report: dict, extra_files: dict[str, bytes] | None = None) -> tuple[Path, str]:
        """Scrub a run carrying `report` and return the published tree + its text."""
        td = self._tempdir()
        runs_dir = Path(td) / "runs"
        run_dir = _make_run(runs_dir, files=extra_files)
        (run_dir / "report.json").write_text(json.dumps(report))
        out_dir = Path(td) / "pub"
        with contextlib.redirect_stderr(io.StringIO()):
            scrub_all(runs_dir, out_dir)
        published = out_dir / "o/t/w/abc123"
        text = "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(published.rglob("*"))
            if p.is_file()
        )
        return published, text

    def _tempdir(self) -> str:
        """A temp dir that outlives the helper that created it, cleaned at teardown."""
        td = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        return td

    def _assert_absent(self, text: str, *values: str) -> None:
        for value in values:
            self.assertNotIn(value, text, f"published artifact leaked {value!r}")

    def test_extract_expected_values_never_published(self):
        report = self._extract_report()
        _, text = self._publish(report, {"artifact.json": b'{"invoice_id": "ZX-0000-X"}'})
        self._assert_absent(text, self.EXTRACT_KEY, self.EXTRACT_TOTAL)
        # the grade survives: a reader learns which field failed, not the answer
        self.assertIn("invoice_id", text)
        self.assertIn("value mismatch", text)

    def test_sql_reference_rows_never_published(self):
        report = self._sql_report()
        _, text = self._publish(report, {"artifact.sql": b"SELECT grp, val FROM t ORDER BY grp DESC LIMIT 1"})
        self._assert_absent(text, self.SQL_ANSWER)
        # rows_expected is a count, which is the shape of the answer, not the answer
        self.assertIn("rows_expected", text)

    def test_api_expected_call_never_published(self):
        report = self._api_report()
        _, text = self._publish(report)
        # the expected routes as well as the expected body: `missing` used to
        # name the method and path of every expected call the candidate missed,
        # which is the request plan this task is graded on
        self._assert_absent(
            text, self.API_KEY_VALUE, "POST /v1/orders", "GET /v1/inventory/kettles"
        )
        # the count of missed calls survives, and so does the candidate's own
        # traffic — the report says what the model did, not what it should have
        self.assertIn("GET /v1/health", text)
        self.assertIn("calls_made", text)

    def test_graded_keys_stripped_from_a_legacy_run(self):
        """A run written by an older harness is gated even if its report is."""
        report = {
            "score": 0.5,
            "passes": False,
            "expected": {"invoice_id": self.EXTRACT_KEY},
            "expected_preview": "[('alpha', 424.0)]",
            "metadata": {"reference_sql": "SELECT 1", "calls": [{"path": "/v1/orders"}]},
        }
        published, text = self._publish(report)
        self._assert_absent(text, self.EXTRACT_KEY, self.SQL_ANSWER, "reference_sql", "/v1/orders")
        kept = json.loads((published / "report.json").read_text())
        self.assertEqual(kept["score"], 0.5)
        self.assertEqual(kept["metadata"], {})

    def test_call_counts_outside_metadata_survive(self):
        """`calls` is an llm-call count in metrics.json, not only an api key.

        Scoping the strip to `metadata` is what keeps the per-phase call counts
        in a published run's metrics.
        """
        metrics = {
            "schema_version": "1",
            "events": 3,
            "phases": {"plan": {"orchestrator": {"calls": 2, "input_tokens": 10, "output_tokens": 5}}},
        }
        published, _ = self._publish({"score": 1.0}, {"metrics.json": json.dumps(metrics).encode()})
        kept = json.loads((published / "metrics.json").read_text())
        self.assertEqual(kept["phases"]["plan"]["orchestrator"]["calls"], 2)

    def test_withheld_fields_are_named_in_the_manifest(self):
        report = {"expected": {"invoice_id": self.EXTRACT_KEY}, "score": 0.0}
        td = self._tempdir()
        runs_dir = Path(td) / "runs"
        _make_run(runs_dir)
        (runs_dir / "o/t/w/abc123" / "report.json").write_text(json.dumps(report))
        out_dir = Path(td) / "pub"
        with contextlib.redirect_stderr(io.StringIO()):
            scrub_all(runs_dir, out_dir)
        manifest = json.loads((out_dir / "manifest.json").read_text())
        withheld = manifest[0]["scrub_withheld"]
        self.assertEqual([w["file"] for w in withheld], ["report.json"])
        self.assertEqual(withheld[0]["graded_keys"], ["expected"])
        self.assertEqual(withheld[0]["status"], "withheld")


class TestScrubWithholdsCallBodies(unittest.TestCase):
    PROMPT = "Extract the invoice number from: INVOICE ZX-4417-P total 8812.5"
    COMPLETION = '{"invoice_id": "ZX-4417-P", "total": 8812.5}'

    def _event(self) -> str:
        return json.dumps({
            "event_id": "e1",
            "schema_version": "2",
            "run_id": "abc123",
            "sequence": 1,
            "timestamp": "2026-01-01T00:00:00+00:00",
            "phase": "delegate",
            "step": 1,
            "type": "llm_call",
            "role": "worker",
            "worker_id": None,
            "model": "org/worker-1",
            "input": {"messages": [
                {"role": "system", "content": "You are a worker."},
                {"role": "user", "content": self.PROMPT},
            ]},
            "output": {
                "content": self.COMPLETION,
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                "id": "gen-1",
            },
            "reasoning": "",
            "cost": {"input_tokens": 120, "output_tokens": 40, "usd": 0.002, "pricing_source": "openrouter"},
            "latency_ms": 812.0,
            "error": None,
            "metadata": {},
        })

    def _published_event(self) -> dict:
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"events.jsonl": (self._event() + "\n").encode()})
            out = scrub_run(src, Path(td) / "pub")
            return json.loads((out / "events.jsonl").read_text().splitlines()[0])

    def test_prompt_and_completion_are_dropped(self):
        event = self._published_event()
        self.assertNotIn("messages", event["input"])
        self.assertNotIn("content", event["output"])
        self.assertNotIn(self.PROMPT, json.dumps(event))
        self.assertNotIn(self.COMPLETION, json.dumps(event))

    def test_measurement_survives_the_withholding(self):
        event = self._published_event()
        self.assertEqual(event["input"]["messages_withheld"]["count"], 2)
        self.assertEqual(
            event["input"]["messages_withheld"]["chars"],
            len("You are a worker.") + len(self.PROMPT),
        )
        self.assertEqual(event["output"]["content_withheld"], {"chars": len(self.COMPLETION)})
        self.assertEqual(event["output"]["usage"], {"prompt_tokens": 120, "completion_tokens": 40})
        self.assertEqual(event["output"]["id"], "gen-1")
        self.assertEqual(event["cost"]["usd"], 0.002)
        self.assertEqual(event["cost"]["input_tokens"], 120)
        self.assertEqual(event["latency_ms"], 812.0)
        self.assertEqual(event["model"], "org/worker-1")

    def test_non_call_events_keep_their_payloads(self):
        """Only `llm_call` bodies are withheld. Lifecycle events are evidence."""
        lifecycle = json.dumps({
            "event_id": "e2", "schema_version": "2", "run_id": "abc123", "sequence": 2,
            "timestamp": "2026-01-01T00:00:01+00:00", "phase": "validate", "step": 4,
            "type": "evaluation.completed", "role": "harness", "worker_id": None, "model": "",
            "input": {}, "output": {"passes": True, "score": 1.0}, "reasoning": "",
            "cost": {}, "latency_ms": 0.0, "error": None, "metadata": {},
        })
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"events.jsonl": (lifecycle + "\n").encode()})
            out = scrub_run(src, Path(td) / "pub")
            event = json.loads((out / "events.jsonl").read_text().splitlines()[0])
        self.assertEqual(event["output"], {"passes": True, "score": 1.0})
class TestScrubRunPolicy(unittest.TestCase):
    def test_direct_scrub_run_blocks_all_unapproved_file_types(self):
        files = {
            "artifact.7z": b"harmless archive fixture",
            "artifact.bz2": b"harmless archive fixture",
            "artifact.xz": b"harmless archive fixture",
            "artifact.rar": b"harmless archive fixture",
            "artifact.db": b"harmless database fixture",
            "artifact.bin": b"harmless\x00binary fixture",
        }
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files=files)
            out = scrub_run(src, Path(td) / "pub")

            for name in files:
                self.assertFalse((out / name).exists(), name)
            self.assertTrue((out / "run.json").exists())

    def test_direct_scrub_run_removes_stale_blocked_output(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs")
            out_dir = Path(td) / "pub"
            stale = out_dir / src.name / "artifact.db"
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b"stale database fixture")

            out = scrub_run(src, out_dir)

            self.assertFalse(stale.exists())
            self.assertTrue((out / "run.json").exists())

    def test_direct_scrub_run_blocks_allowlisted_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs")
            target = src / "outside.txt"
            target.write_text("harmless fixture", encoding="utf-8")
            (src / "artifact.link").symlink_to(target)
            out = scrub_run(src, Path(td) / "pub")

            self.assertFalse((out / "artifact.link").exists())


class TestPublicationPolicyBothDirections(unittest.TestCase):
    """A block that is never lifted is a regression; so is a block that never fires.

    Every case here pairs a file the policy must withhold with a file it must
    let through. The let-through cases are the ones that catch an over-broad
    signature check, which is the failure mode that silently drops a user's
    artifacts.
    """

    # -- must block: content that cannot be redacted, whatever it is called --

    def test_renamed_archive_is_blocked_by_content_not_extension(self):
        renamed = {
            "artifact.png": b"PK\x03\x04" + b"\x00" * 64,
            "worker-0.mp4": b"\x1f\x8b\x08\x00" + b"\x00" * 64,
            "worker-0.webm": b"Rar!\x1a\x07\x00" + b"\x00" * 64,
            "screenshot.png": b"7z\xbc\xaf\x27\x1c" + b"\x00" * 64,
            "artifact.png.gz": b"harmless bytes, archive extension",
        }
        for name, data in renamed.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                runs_dir = Path(td) / "runs"
                run_dir = _make_run(runs_dir, "o/t/w/run1")
                (run_dir / name).write_bytes(data)
                out_dir = Path(td) / "pub"

                with contextlib.redirect_stderr(io.StringIO()):
                    scrub_all(runs_dir, out_dir)

                self.assertFalse((out_dir / "o/t/w/run1" / name).exists(), name)
                self.assertEqual(manifest_blocked(out_dir)[name]["status"], "blocked")

    def test_real_bzip2_stream_is_blocked_under_a_text_name(self):
        payload = bz2.compress(b"SECRET_IN_ARCHIVE" * 64)
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "worker-0.log").write_bytes(payload)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "worker-0.log").exists())
            self.assertEqual(
                manifest_blocked(out_dir)["worker-0.log"]["status"], "blocked"
            )

    def test_renamed_sqlite_database_is_blocked(self):
        payload = b"SQLite format 3\x00" + b"\x00" * 64
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "artifact.png").write_bytes(payload)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.png").exists())
            self.assertIn("database", manifest_blocked(out_dir)["artifact.png"]["reason"])

    def test_non_utf8_text_is_blocked_rather_than_published_mangled(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "worker-0.log").write_bytes(b"caf\xe9 notes\n")
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "worker-0.log").exists())
            self.assertIn("non-text", manifest_blocked(out_dir)["worker-0.log"]["reason"])

    def test_blocked_symlink_is_recorded_in_the_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            outside = run_dir / "outside.txt"
            outside.write_text("harmless fixture", encoding="utf-8")
            (run_dir / "artifact.link").symlink_to(outside)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertFalse((out_dir / "o/t/w/run1" / "artifact.link").exists())
            self.assertIn("symbolic link", manifest_blocked(out_dir)["artifact.link"]["reason"])

    # -- must publish: approved media is a narrow allow, not a general one --

    def test_approved_png_with_archive_bytes_at_offset_publishes_byte_identical(self):
        """A real PNG that happens to embed a ZIP local header deeper in the file.

        The signature check is anchored at offset 0. If it ever becomes a
        substring scan, this stops publishing and a real screenshot is dropped.
        """
        self.assertGreater(len(PNG_BYTES), 32, "fixture too small to splice into")
        payload = PNG_BYTES[:20] + b"PK\x03\x04" + PNG_BYTES[20:]
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "screenshot.png").write_bytes(payload)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                scrub_all(runs_dir, out_dir)

            self.assertEqual(
                (out_dir / "o/t/w/run1" / "screenshot.png").read_bytes(), payload
            )
            self.assertEqual(stderr.getvalue(), "")

    def test_approved_media_headers_all_publish(self):
        approved = {
            "screenshot.png": PNG_BYTES,
            "screenshot.jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 32,
            "screenshot.gif": b"GIF89a" + b"\x00" * 32,
            "screenshot.webp": b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32,
            "screenshot.bmp": b"BM" + b"\x00" * 32,
            "screenshot.ico": b"\x00\x00\x01\x00" + b"\x00" * 32,
            "worker-0.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32,
            "worker-0.mov": b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 32,
            "artifact.woff": b"wOFF" + b"\x00" * 32,
            "artifact.woff2": b"wOF2" + b"\x00" * 32,
            "artifact.ttf": b"\x00\x01\x00\x00" + b"\x00" * 32,
            "artifact.otf": b"OTTO" + b"\x00" * 32,
        }
        for name, data in approved.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                runs_dir = Path(td) / "runs"
                run_dir = _make_run(runs_dir, "o/t/w/run1")
                (run_dir / name).write_bytes(data)
                out_dir = Path(td) / "pub"

                with contextlib.redirect_stderr(io.StringIO()) as stderr:
                    scrub_all(runs_dir, out_dir)

                self.assertEqual(
                    (out_dir / "o/t/w/run1" / name).read_bytes(), data, name
                )
                self.assertEqual(stderr.getvalue(), "", name)

    def test_text_file_starting_with_bzip2_magic_bytes_still_publishes(self):
        """`BZh` is three ASCII characters, and a text log may open with them.

        The bzip2 signature has to match the real stream header, not just its
        first three bytes, or a prose log gets withheld as an archive.
        """
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            payload = b"BZh was the first word of this line, not a stream header\n"
            (run_dir / "worker-0.log").write_bytes(payload)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                scrub_all(runs_dir, out_dir)

            published = out_dir / "o/t/w/run1" / "worker-0.log"
            self.assertTrue(published.exists())
            self.assertEqual(published.read_bytes(), payload)
            self.assertEqual(stderr.getvalue(), "")

    def test_text_file_mentioning_archive_magic_publishes(self):
        payload = b"we saw PK\\x03\\x04 and 1f8b and BZh in the log stream\n"
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            run_dir = _make_run(runs_dir, "o/t/w/run1")
            (run_dir / "worker-0.log").write_bytes(payload)
            out_dir = Path(td) / "pub"

            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)

            self.assertEqual(
                (out_dir / "o/t/w/run1" / "worker-0.log").read_bytes(), payload
            )


class TestScrubRunBlockedEvidence(unittest.TestCase):
    """`scrub_run` has no manifest, so a silent withhold is an invisible hole."""

    def test_scrub_run_names_every_blocked_file_on_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={
                "artifact.zip": b"harmless archive fixture",
                "artifact.db": b"harmless database fixture",
                "screenshot.png": PNG_BYTES,
            })

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                out = scrub_run(src, Path(td) / "pub")

            self.assertFalse((out / "artifact.zip").exists())
            self.assertFalse((out / "artifact.db").exists())
            self.assertTrue((out / "screenshot.png").exists())
            warning = stderr.getvalue()
            self.assertIn("artifact.zip", warning)
            self.assertIn("artifact.db", warning)
            self.assertIn("scrub", warning)

    def test_scrub_run_stays_quiet_when_nothing_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"screenshot.png": PNG_BYTES})

            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                scrub_run(src, Path(td) / "pub")

            self.assertEqual(stderr.getvalue(), "")


class TestScrubOutputContainment(unittest.TestCase):
    """A scrub destination that overlaps the source would delete the source.

    `_scrub_dir` clears its destination before writing, so a destination equal
    to the source run directory is data loss, not a cosmetic bug.
    """

    def test_scrub_all_refuses_to_write_over_its_own_source(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1")

            with self.assertRaises(ValueError):
                scrub_all(runs_dir, runs_dir)

    def test_scrub_all_refuses_a_destination_containing_the_source(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1")

            with self.assertRaises(ValueError):
                scrub_all(runs_dir, Path(td) / "pub" / "..")

    def test_scrub_run_refuses_to_write_over_its_own_source(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={"screenshot.png": PNG_BYTES})

            with self.assertRaises(ValueError):
                scrub_run(src, src.parent)

    def test_scrub_run_leaves_the_source_intact_after_a_blocked_file(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_run(Path(td) / "runs", files={
                "screenshot.png": PNG_BYTES,
                "artifact.db": b"harmless database fixture",
            })

            with contextlib.redirect_stderr(io.StringIO()):
                out = scrub_run(src, Path(td) / "pub")

            self.assertFalse((out / "artifact.db").exists())
            self.assertTrue((src / "artifact.db").exists())
            self.assertEqual((src / "screenshot.png").read_bytes(), PNG_BYTES)


class TestScrubCommandExitStatus(unittest.TestCase):
    """`harness.py scrub` must fail when the published record has a hole.

    The manifest records every withheld file, but a CI publish step reads the
    exit status, not the manifest. If a withheld file still exits 0, the only
    way to notice is a human reading stderr, and that is the invisible hole
    this publication policy exists to avoid.
    """

    def _run_cmd(self, runs_dir: Path, out_dir: Path) -> tuple[int, str]:
        import argparse
        from contextlib import redirect_stderr, redirect_stdout

        from harness import cmd_scrub

        args = argparse.Namespace(runs_dir=str(runs_dir), scrub_dir=str(out_dir))
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = cmd_scrub(args)
        return int(rc or 0), stderr.getvalue()

    def test_scrub_command_exits_nonzero_when_a_file_is_withheld(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, files={
                "artifact.screenshot.png": b"PK\x03\x04" + b"not really a png",
            })
            out_dir = Path(td) / "pub"

            rc, stderr = self._run_cmd(runs_dir, out_dir)

            self.assertNotEqual(rc, 0, "a withheld file must not report success")
            self.assertIn("artifact.screenshot.png", stderr)

    def test_scrub_command_names_the_withheld_run_and_file(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, "o/t/w/run1", files={"artifact.db": b"SQLite format 3\x00"})
            out_dir = Path(td) / "pub"

            _, stderr = self._run_cmd(runs_dir, out_dir)

            self.assertIn("o/t/w/run1", stderr)
            self.assertIn("artifact.db", stderr)

    def test_scrub_command_exits_zero_when_nothing_is_withheld(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, files={"screenshot.png": PNG_BYTES})
            out_dir = Path(td) / "pub"

            rc, _ = self._run_cmd(runs_dir, out_dir)

            self.assertEqual(rc, 0, "the clean path must stay green")

    def test_scrub_command_exits_zero_for_an_omitted_but_not_blocked_run(self):
        """`debug.jsonl` is omitted by policy and is not a withheld artifact."""
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            _make_run(runs_dir, files={"screenshot.png": PNG_BYTES, "debug.jsonl": b"{}"})
            out_dir = Path(td) / "pub"

            rc, _ = self._run_cmd(runs_dir, out_dir)

            self.assertEqual(rc, 0)

    def test_scrub_command_exits_nonzero_when_there_are_no_runs(self):
        """An empty source published as success is a hole in the record."""
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            runs_dir.mkdir()
            out_dir = Path(td) / "pub"

            rc, stderr = self._run_cmd(runs_dir, out_dir)

            self.assertNotEqual(rc, 0)
            self.assertIn("no runs found", stderr)


class TestScrubExpandsArtifactArchive(unittest.TestCase):
    """KTD9: a run's `artifact.zip` publishes as approved text members in `artifact/`."""

    def _scrub(self, members: dict[str, bytes], **patches):
        td = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        self.td = Path(td)
        runs_dir = self.td / "runs"
        run_dir = _make_run(runs_dir, "o/t/w/run1")
        with zipfile.ZipFile(run_dir / "artifact.zip", "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        out_dir = self.td / "pub"
        with contextlib.ExitStack() as stack:
            for attr, value in patches.items():
                stack.enter_context(mock.patch(f"orchestral.privacy.{attr}", value))
            with contextlib.redirect_stderr(io.StringIO()):
                scrub_all(runs_dir, out_dir)
        manifest = json.loads((out_dir / "manifest.json").read_text())
        return out_dir / "o/t/w/run1", manifest[0]

    def _zip_entry(self, entry: dict) -> dict:
        return next(w for w in entry["scrub_withheld"] if w["file"] == "artifact.zip")

    def test_text_members_expand_and_binary_member_is_withheld_by_name(self):
        pub, entry = self._scrub({
            "repo/a.py": b"print('a')\n",
            "repo/b.py": b"print('b')\n",
            "repo/native.so": b"\x7fELF\x00\x01",
        })
        self.assertEqual((pub / "artifact/repo/a.py").read_text(), "print('a')\n")
        self.assertEqual((pub / "artifact/repo/b.py").read_text(), "print('b')\n")
        self.assertFalse((pub / "artifact/repo/native.so").exists())
        self.assertFalse((pub / "artifact.zip").exists())
        zip_entry = self._zip_entry(entry)
        self.assertEqual(zip_entry["status"], "withheld")
        self.assertEqual(zip_entry["expanded"], ["repo/a.py", "repo/b.py"])
        self.assertEqual([m["name"] for m in zip_entry["withheld_members"]], ["repo/native.so"])
        self.assertNotIn("scrub_blocked", entry)

    def test_scrub_command_exits_zero_when_only_the_archive_was_expanded(self):
        import argparse

        from harness import cmd_scrub

        td = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        runs_dir = _make_run(Path(td) / "runs", "o/t/w/run1")
        with zipfile.ZipFile(runs_dir / "artifact.zip", "w") as archive:
            archive.writestr("a.py", "x = 1\n")
            archive.writestr("native.so", b"\x00\x01")
        args = argparse.Namespace(runs_dir=str(Path(td) / "runs"), scrub_dir=str(Path(td) / "pub"))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = cmd_scrub(args)
        self.assertEqual(rc, 0)

    def test_member_over_the_size_cap_is_withheld_and_the_rest_still_expand(self):
        pub, entry = self._scrub(
            {"big.py": b"x = 1\n" * 100, "small.py": b"y = 2\n"},
            ARTIFACT_MEMBER_MAX_BYTES=64,
        )
        self.assertFalse((pub / "artifact/big.py").exists())
        self.assertTrue((pub / "artifact/small.py").exists())
        zip_entry = self._zip_entry(entry)
        self.assertEqual([m["name"] for m in zip_entry["withheld_members"]], ["big.py"])

    def test_total_size_cap_withholds_later_members(self):
        pub, entry = self._scrub(
            {"a.py": b"x" * 40, "b.py": b"y" * 40}, ARTIFACT_TOTAL_MAX_BYTES=60)
        self.assertTrue((pub / "artifact/a.py").exists())
        self.assertFalse((pub / "artifact/b.py").exists())
        self.assertEqual([m["name"] for m in self._zip_entry(entry)["withheld_members"]], ["b.py"])

    def test_parent_directory_member_is_rejected_and_never_written_outside(self):
        pub, entry = self._scrub({"../evil.py": b"x = 1\n", "ok.py": b"y = 2\n"})
        self.assertFalse((pub / "evil.py").exists())
        self.assertFalse((pub.parent / "evil.py").exists())
        self.assertFalse((pub / "artifact/evil.py").exists())
        self.assertTrue((pub / "artifact/ok.py").exists())
        names = [m["name"] for m in self._zip_entry(entry)["withheld_members"]]
        self.assertEqual(len(names), 1)
        self.assertIn("evil.py", names[0])

    def test_answer_key_named_members_are_withheld(self):
        pub, entry = self._scrub({
            "repo/tests/reference.py": b"ANSWER = 1\n",
            "repo/tests/test_hidden.py": b"def test_x(): pass\n",
            "repo/solution.py": b"ANSWER = 1\n",
            "repo/app.py": b"print('kept')\n",
        })
        self.assertEqual(sorted(p.name for p in (pub / "artifact").rglob("*") if p.is_file()),
                         ["app.py"])
        withheld = [m["name"] for m in self._zip_entry(entry)["withheld_members"]]
        self.assertEqual(sorted(withheld), [
            "repo/solution.py", "repo/tests/reference.py", "repo/tests/test_hidden.py"])

    def test_member_text_carrying_hidden_test_markers_is_withheld(self):
        pub, _ = self._scrub({
            "notes.md": b"fail_to_pass: test_member_x\n",
            "readme.md": b"hello\n",
        })
        self.assertFalse((pub / "artifact/notes.md").exists())
        self.assertTrue((pub / "artifact/readme.md").exists())

    def test_member_text_is_redacted_like_any_published_text(self):
        secret = "sk-or-" + "a" * 30
        pub, _ = self._scrub({
            "cfg.json": json.dumps({"key": secret, "expected": "ANSWER_VALUE"}).encode(),
            "run.sh": b"cd /home/someone/project\n",
        })
        published = (pub / "artifact/cfg.json").read_text() + (pub / "artifact/run.sh").read_text()
        self.assertNotIn(secret, published)
        self.assertNotIn("ANSWER_VALUE", published)
        self.assertNotIn("/home/someone", published)

    def test_unapproved_extension_and_nested_archive_members_are_withheld(self):
        pub, entry = self._scrub({
            "img.png": PNG_BYTES,
            "inner.zip": b"PK\x03\x04 nested",
            "data.py": b"PK\x03\x04 disguised archive",
            "noext": b"plain text\n",
        })
        self.assertFalse((pub / "artifact").exists())
        self.assertEqual(len(self._zip_entry(entry)["withheld_members"]), 4)

    def _reasons(self, entry: dict) -> dict[str, str]:
        return {m["name"]: m["reason"] for m in self._zip_entry(entry)["withheld_members"]}

    def test_corrupt_deflate_member_does_not_abort_the_batch(self):
        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            for run in ("run1", "run2"):
                path = _make_run(runs_dir, f"o/t/w/{run}") / "artifact.zip"
                with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("a.py", "x = 1\n" * 500)
                raw = bytearray(path.read_bytes())
                raw[34:44] = b"\xff" * 10
                path.write_bytes(raw)
            out_dir = Path(td) / "pub"
            with contextlib.redirect_stderr(io.StringIO()):
                copied = scrub_all(runs_dir, out_dir)
            manifest = json.loads((out_dir / "manifest.json").read_text())
            self.assertEqual(len(copied), 2)
            for entry in manifest:
                self.assertEqual(self._reasons(entry), {"a.py": "member could not be read"})

    def test_file_and_directory_member_collision_is_withheld(self):
        pub, entry = self._scrub({"a.py": b"x = 1\n", "a.py/b.py": b"y = 2\n"})
        self.assertEqual((pub / "artifact/a.py").read_text(), "x = 1\n")
        self.assertEqual(self._reasons(entry), {"a.py/b.py": "conflicts with another member path"})

    def test_equivalent_member_paths_never_overwrite_each_other(self):
        for first, second in (("a/./b.py", "a/b.py"), ("a/b.py", "a\\b.py"), ("A.py", "a.py")):
            with self.subTest(second=second):
                pub, entry = self._scrub({first: b"first\n", second: b"second\n"})
                files = [p for p in (pub / "artifact").rglob("*") if p.is_file()]
                self.assertEqual([p.read_text() for p in files], ["first\n"])
                self.assertEqual(self._zip_entry(entry)["expanded"], [first])
                self.assertEqual(self._reasons(entry), {second: "duplicate member name"})

    def test_member_whose_path_carries_private_text_is_withheld(self):
        pub, entry = self._scrub({"notes/someone@example.com.md": b"hi\n", "ok.py": b"x = 1\n"})
        self.assertEqual([p.name for p in (pub / "artifact").rglob("*")], ["ok.py"])
        self.assertNotIn("someone@example.com", json.dumps(entry))

    def test_member_that_cannot_be_written_or_parsed_is_withheld(self):
        pub, entry = self._scrub({
            "x" * 300 + ".py": b"x = 1\n",
            "digits.json": b"9" * 5000,
            "ok.py": b"y = 2\n",
        })
        self.assertEqual([p.name for p in (pub / "artifact").rglob("*")], ["ok.py"])
        self.assertEqual(set(self._reasons(entry).values()), {"member could not be scrubbed"})

    def test_unicode_equivalent_paths_never_overwrite_or_delete_a_published_member(self):
        nfc, nfd = "caf\u00e9.py", "cafe\u0301.py"
        for first, second in ((nfd, nfc), (nfd + "/x.py", nfc)):
            with self.subTest(first=first):
                pub, entry = self._scrub({first: b"first\n", second: b"second\n"})
                files = [p for p in (pub / "artifact").rglob("*") if p.is_file()]
                self.assertEqual([p.read_text() for p in files], ["first\n"])
                self.assertEqual(self._zip_entry(entry)["expanded"], [first])

    def test_member_with_an_undecodable_local_name_is_withheld(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "artifact.zip"
            with zipfile.ZipFile(src, "w") as archive:
                archive.writestr("a.py", "x = 1\n")
            raw = bytearray(src.read_bytes())
            raw[7] |= 0x08
            raw[30] = 0xFF
            src.write_bytes(raw)
            result = privacy._expand_artifact_zip(src, Path(td) / "out")
            self.assertEqual(result["expanded"], [])
            self.assertEqual(result["withheld_members"][0]["reason"], "member could not be read")

    def test_private_text_in_json_keys_is_redacted_without_losing_entries(self):
        pub, _ = self._scrub({"a.json": json.dumps(
            {"one@example.com": 1, "two@example.com": 2, "/Users/bob/x": 3}).encode()})
        text = (pub / "artifact/a.json").read_text()
        self.assertNotIn("@example.com", text)
        self.assertNotIn("/Users/bob", text)
        self.assertEqual(sorted(json.loads(text).values()), [1, 2, 3])

    def test_many_colliding_json_keys_are_numbered_once_each(self):
        class CountingKey(str):
            hashes = 0

            def __hash__(self) -> int:
                CountingKey.hashes += 1
                return super().__hash__()

        source = {f"a{i}@example.com": i for i in range(3000)}
        source["[REDACTED_email]#2"] = -1
        with mock.patch.object(privacy, "scrub_text", lambda text: CountingKey(
                text if text.startswith("[") else "[REDACTED_email]")):
            out = privacy.scrub_dict(source)
        self.assertEqual(len(out), 3001)
        self.assertEqual(out["[REDACTED_email]#2"], -1)
        self.assertLess(CountingKey.hashes, 20 * len(source))

    def test_unloadable_top_level_json_is_blocked_and_the_batch_continues(self):
        for name, body in (("artifact.json", b"9" * 5000), ("artifact.json", b"[" * 100000 + b"]" * 100000),
                           ("artifact.jsonl", b"9" * 5000)):
            with self.subTest(name=name, start=body[:1]), tempfile.TemporaryDirectory() as td:
                runs_dir = Path(td) / "runs"
                _make_run(runs_dir, "o/t/w/run1", files={name: body})
                with contextlib.redirect_stderr(io.StringIO()):
                    scrub_all(runs_dir, Path(td) / "pub")
                entry = json.loads((Path(td) / "pub/manifest.json").read_text())[0]
                self.assertEqual([b["file"] for b in entry["scrub_blocked"]], [name])
                self.assertFalse((Path(td) / "pub/o/t/w/run1" / name).exists())

    def test_corrupt_archive_is_still_blocked(self):
        td = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, td, ignore_errors=True)
        runs_dir = Path(td) / "runs"
        _make_run(runs_dir, "o/t/w/run1", files={"artifact.zip": b"PK\x03\x04 not a zip"})
        with contextlib.redirect_stderr(io.StringIO()):
            scrub_all(runs_dir, Path(td) / "pub")
        manifest = json.loads((Path(td) / "pub/manifest.json").read_text())
        self.assertEqual([b["file"] for b in manifest[0]["scrub_blocked"]], ["artifact.zip"])



if __name__ == "__main__":
    unittest.main()
