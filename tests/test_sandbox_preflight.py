from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from orchestral.agentexec import (
    ADAPTERS,
    ExecutorPreflightError,
    ExecutorTimeoutError,
    _minimal_env,
    launch_gate,
    run_attempt,
)
from orchestral.codeexec import CODE_RUNTIME_ENV, ISOLATED_CODE_RUNTIME
from orchestral.config import V2_CORE_SUITE, ModelConfig, TaskSpec
from orchestral.doctor import check_isolated_sandbox_ready
from orchestral.runner import Runner
from orchestral.storage import RunStore

PI_STUB = f"#!{sys.executable}\n" + """import json, os, sys, time

args = sys.argv[1:]
mode = args[-1] if args else ""
if mode == "write":
    with open("sol.py", "w", encoding="utf-8") as fh:
        fh.write("answer = 42\\n")
    print(json.dumps({
        "type": "result",
        "env_seen": {
            "ORCHESTRAL_AGENT_API_KEY": os.environ.get("ORCHESTRAL_AGENT_API_KEY", ""),
            "OPENROUTER_API_KEY": os.environ.get("OPENROUTER_API_KEY", ""),
        },
        "argv": args,
    }))
    usage = {"input": 100, "output": 30, "cacheRead": 20, "cacheWrite": 0,
             "totalTokens": 150, "cost": {"total": 0.0009734574}}
    print(json.dumps({"type": "message_update", "usage": usage}))
    print(json.dumps({"type": "message_end", "message": {
        "role": "toolResult", "content": '{"tokens": 999999}'}}))
    print(json.dumps({"type": "message_end", "message": {
        "role": "assistant", "usage": usage}}))
elif mode == "sleep":
    time.sleep(60)
else:
    print(json.dumps({"type": "text", "text": "reading /repo/tasks/secret.yaml"}))
    with open("sol.py", "w", encoding="utf-8") as fh:
        fh.write("x = 1\\n")
"""


class SandboxPreflightTests(unittest.TestCase):
    def test_fails_closed_when_runtime_unset_or_missing_env(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            ok, reasons = check_isolated_sandbox_ready(probe=False)
            self.assertFalse(ok)
            joined = " ".join(reasons)
            self.assertIn(CODE_RUNTIME_ENV, joined)
            self.assertIn("E2B_DOMAIN", joined)
            self.assertIn("E2B_API_KEY", joined)

    def test_probe_passes_with_healthy_isolated_stub_and_fails_on_bad_probe(self) -> None:
        env = {
            CODE_RUNTIME_ENV: ISOLATED_CODE_RUNTIME,
            "E2B_DOMAIN": "e2b.dev",
            "E2B_API_KEY": "test-key",
        }
        fake_sdk = (object(), object(), object())
        good_report = {
            "executed": True,
            "ok": True,
            "sandbox_image": "code-interpreter",
            "tests_run": 1,
            "sandbox_cleanup": "ok",
        }
        bad_report = {
            "executed": False,
            "ok": False,
            "error": "sandbox create failed",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("orchestral.doctor._load_sdk", return_value=fake_sdk),
            patch("orchestral.doctor.importlib.metadata.version", return_value="1.11.0"),
            patch("orchestral.doctor.run_unittest_suite", return_value=good_report),
        ):
            ok, reasons = check_isolated_sandbox_ready(probe=True)
            self.assertTrue(ok)
            self.assertEqual(reasons, [])

        with (
            patch.dict(os.environ, env, clear=True),
            patch("orchestral.doctor._load_sdk", return_value=fake_sdk),
            patch("orchestral.doctor.importlib.metadata.version", return_value="1.11.0"),
            patch("orchestral.doctor.run_unittest_suite", return_value=bad_report),
        ):
            ok, reasons = check_isolated_sandbox_ready(probe=True)
            self.assertFalse(ok)
            self.assertTrue(any("sandbox probe" in r for r in reasons))

    def test_runner_refuses_v2_core_10_code_run_without_isolated_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp) / "runs")
            runner = Runner(store=store, run_group=V2_CORE_SUITE, dry_run=False)
            task = TaskSpec(id="v3-mi-chunked-by", type="code", prompt="implement")
            orch = ModelConfig(
                slug="orch/a",
                name="Orch A",
                role="orchestrator",
                input_price_per_mtok=0.1,
                output_price_per_mtok=0.2,
            )
            worker = ModelConfig(
                slug="worker/b",
                name="Worker B",
                role="worker",
                input_price_per_mtok=0.1,
                output_price_per_mtok=0.2,
            )
            resolve_spy = MagicMock(side_effect=AssertionError("should not resolve clients"))
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(runner, "_resolve_clients", resolve_spy),
                self.assertRaises(RuntimeError) as ctx,
            ):
                runner.run(task, orch, worker)
            self.assertIn(V2_CORE_SUITE, str(ctx.exception))
            resolve_spy.assert_not_called()


class PiAdapterParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.bin_dir = Path(self.tmp.name) / "bin"
        self.bin_dir.mkdir()
        self.pi_bin = self.bin_dir / "pi"
        self.pi_bin.write_text(PI_STUB, encoding="utf-8")
        self.pi_bin.chmod(self.pi_bin.stat().st_mode | stat.S_IXUSR)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pi_adapter_registered_and_unknown_executor_rejected(self) -> None:
        self.assertIn("pi", ADAPTERS)
        self.assertIn("opencode", ADAPTERS)
        task = TaskSpec(
            id="t1",
            type="code",
            prompt="do work",
            metadata={"requires_executor": True},
        )
        pi_worker = ModelConfig(
            slug="agent/pi-test",
            name="Pi Test",
            role="worker",
            input_price_per_mtok=0.0,
            output_price_per_mtok=0.0,
            metadata={"executor": "pi", "executor_model": "z-ai/glm-5.3-flash"},
        )
        bad_worker = ModelConfig(
            slug="agent/unknown",
            name="Unknown",
            role="worker",
            input_price_per_mtok=0.0,
            output_price_per_mtok=0.0,
            metadata={"executor": "does-not-exist"},
        )
        env = {"PATH": str(self.bin_dir), "ORCHESTRAL_AGENT_API_KEY": "agent-secret-123"}
        with patch.dict(os.environ, env, clear=True):
            adapter = launch_gate(pi_worker, task, allow_agent_exec=True, probe=True)
            assert adapter is not None
            argv = adapter.run_argv("pi", "-starts with a dash")
            self.assertEqual(argv[argv.index("--model") + 1], "z-ai/glm-5.3-flash")
            self.assertIn("--no-context-files", argv)
            self.assertEqual(argv[-2:], ["--", "-starts with a dash"])
            self.assertFalse(adapter.run_argv("pi", "@tasks/key.yaml")[-1].startswith("@"))
            pi_worker.metadata.pop("executor_model")
            with self.assertRaises(ExecutorPreflightError) as no_model:
                launch_gate(pi_worker, task, allow_agent_exec=True, probe=True)
            self.assertIn("executor_model", str(no_model.exception))
            with self.assertRaises(ExecutorPreflightError) as ctx:
                launch_gate(bad_worker, task, allow_agent_exec=True, probe=True)
            self.assertIn("unknown executor adapter", str(ctx.exception))

    def test_minimal_env_maps_only_agent_key_never_harness_openrouter_key(self) -> None:
        adapter = ADAPTERS["pi"]
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        env = {
            "PATH": str(self.bin_dir),
            "ORCHESTRAL_AGENT_API_KEY": "dedicated-agent-key",
            "OPENROUTER_API_KEY": "harness-key-must-never-leak",
        }
        with patch.dict(os.environ, env, clear=True):
            child_env = _minimal_env(adapter, ws)
        self.assertEqual(child_env["OPENROUTER_API_KEY"], "dedicated-agent-key")
        self.assertEqual(child_env["ORCHESTRAL_AGENT_API_KEY"], "dedicated-agent-key")
        self.assertNotIn("harness-key-must-never-leak", child_env.values())

    def test_run_attempt_harvests_diff_parses_usage_and_redacts_secret(self) -> None:
        adapter = ADAPTERS["pi"]
        env = {
            "PATH": str(self.bin_dir),
            "ORCHESTRAL_AGENT_API_KEY": "dedicated-agent-key",
            "OPENROUTER_API_KEY": "harness-key-must-never-leak",
        }
        with patch.dict(os.environ, env, clear=True):
            res = run_attempt(
                adapter,
                prompt="write",
                files={"seed.py": "x = 0\n"},
                timeout=15.0,
            )
        self.assertEqual(res.changed_paths, ["sol.py"])
        self.assertIn("answer = 42", res.files["sol.py"])
        self.assertEqual(res.usage, {"input_tokens": 120, "output_tokens": 30, "usd": 0.0009734574})
        self.assertNotIn("dedicated-agent-key", res.transcript_text)
        self.assertNotIn("harness-key-must-never-leak", res.transcript_text)
        self.assertGreater(res.redactions, 0)
        self.assertFalse(res.group_survivors)

    def test_run_attempt_kills_timed_out_pi_process_and_keeps_oracle_text(self) -> None:
        adapter = ADAPTERS["pi"]
        env = {"PATH": str(self.bin_dir), "ORCHESTRAL_AGENT_API_KEY": "agent-key"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ExecutorTimeoutError):
                run_attempt(adapter, prompt="sleep", timeout=1.0)
            res = run_attempt(adapter, prompt="oracle", timeout=15.0)
        self.assertIn("/repo/tasks/secret.yaml", res.transcript_text)


if __name__ == "__main__":
    unittest.main()
