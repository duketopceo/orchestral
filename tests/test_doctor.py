"""Doctor preflight + the provider-env gate's isolated-runtime check."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import tempfile
import time
import types
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

import httpx

import harness
from orchestral.doctor import (
    _Check,
    _egress_check,
    _env_checks,
    _key_check,
    _Result,
    read_egress_state,
    run_doctor,
    write_egress_cache,
)


class TestIsolatedRuntimeEnvGate(unittest.TestCase):
    """_check_provider_envs must demand the E2B contract when the isolated
    runtime is configured — it fails closed mid-run otherwise."""

    def _args(self) -> argparse.Namespace:
        return argparse.Namespace(dry_run=False, allow_agent_exec=False)

    def test_isolated_runtime_requires_e2b_env(self) -> None:
        env = {"ORCHESTRAL_CODE_RUNTIME": "isolated"}
        with patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit):
            harness._check_provider_envs(self._args())

    def test_isolated_runtime_with_contract_passes(self) -> None:
        env = {
            "ORCHESTRAL_CODE_RUNTIME": "isolated",
            "E2B_DOMAIN": "cube.app",
            "E2B_API_KEY": "k",
        }
        with patch.dict(os.environ, env, clear=True):
            harness._check_provider_envs(self._args())  # no raise

    def test_runtime_unset_does_not_require_e2b_env(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            harness._check_provider_envs(self._args())  # no raise

    def test_dry_run_skips_the_gate(self) -> None:
        env = {"ORCHESTRAL_CODE_RUNTIME": "isolated"}
        with patch.dict(os.environ, env, clear=True):
            harness._check_provider_envs(
                argparse.Namespace(dry_run=True, allow_agent_exec=False)
            )


class TestDoctorEnvChecks(unittest.TestCase):
    def test_empty_env_fails_required_checks(self) -> None:
        result = _Result()
        with patch.dict(os.environ, {}, clear=True):
            _env_checks(result)
        failed = {c.name for c in result.failed}
        self.assertIn("ORCHESTRAL_CODE_RUNTIME", failed)
        self.assertIn("E2B_DOMAIN", failed)
        self.assertIn("E2B_API_KEY", failed)

    def test_self_hosted_domain_requires_ssl_cert_file(self) -> None:
        env = {
            "ORCHESTRAL_CODE_RUNTIME": "isolated",
            "E2B_DOMAIN": "cube.app",
            "E2B_API_KEY": "k",
        }
        result = _Result()
        with patch.dict(os.environ, env, clear=True):
            _env_checks(result)
        self.assertIn("SSL_CERT_FILE", {c.name for c in result.failed})

    def test_hosted_domain_does_not_require_ssl_cert_file(self) -> None:
        env = {
            "ORCHESTRAL_CODE_RUNTIME": "isolated",
            "E2B_DOMAIN": "e2b.dev",
            "E2B_API_KEY": "k",
        }
        result = _Result()
        with patch.dict(os.environ, env, clear=True):
            _env_checks(result)
        self.assertNotIn("SSL_CERT_FILE", {c.name for c in result.failed})
        self.assertFalse(result.failed)

    def test_doctor_exit_code(self) -> None:
        # No env + no probe request: every required env check fails -> 1.
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(run_doctor(probe=False, egress=False), 1)


class _CurlExit(Exception):
    def __init__(self, exit_code: int) -> None:
        super().__init__(f"Command exited with code {exit_code}")
        self.exit_code = exit_code


class _FakeSandbox:
    """Stands in for an e2b Sandbox: commands.run returns stdout or raises."""

    def __init__(self, outcome: object) -> None:
        self.killed = False
        self._outcome = outcome
        self.commands = self

    def run(self, cmd: str, request_timeout: float = 0.0) -> object:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return types.SimpleNamespace(stdout=self._outcome, exit_code=0)

    def kill(self, request_timeout: float = 0.0) -> bool:
        self.killed = True
        return True


def _loaded(
    sandbox: _FakeSandbox | None, create_error: Exception | None = None
) -> tuple[Any, Any, Any]:
    class _Sandbox:
        @staticmethod
        def create(**_kwargs: Any) -> _FakeSandbox:
            if create_error is not None:
                raise create_error
            assert sandbox is not None
            return sandbox

    return _Sandbox, TimeoutError, _CurlExit


class TestEgressCheck(unittest.TestCase):
    def _run(self, loaded: tuple[Any, Any, Any], required: bool = True) -> _Check:
        result = _Result()
        _egress_check(result, loaded, "tpl", required=required)
        (check,) = result.checks
        return check

    def test_connection_refused_is_closed_and_passes(self) -> None:
        sb = _FakeSandbox(_CurlExit(7))
        check = self._run(_loaded(sb))
        self.assertTrue(check.ok)
        self.assertIn("closed", check.detail)
        self.assertTrue(sb.killed)

    def test_http_200_is_open_and_fails_when_required(self) -> None:
        check = self._run(_loaded(_FakeSandbox("200")))
        self.assertFalse(check.ok)
        self.assertTrue(check.required)
        self.assertIn("OPEN", check.detail)

    def test_create_failure_is_unknown_not_closed(self) -> None:
        check = self._run(_loaded(None, create_error=RuntimeError("no capacity")))
        self.assertFalse(check.ok)
        self.assertIn("unknown", check.detail)
        self.assertIn("no capacity", check.detail)
        self.assertNotIn("closed", check.detail)

    def test_missing_curl_is_unknown(self) -> None:
        check = self._run(_loaded(_FakeSandbox(_CurlExit(127))))
        self.assertFalse(check.ok)
        self.assertIn("unknown", check.detail)

    def test_open_egress_is_a_warning_when_not_required(self) -> None:
        result = _Result()
        _egress_check(result, _loaded(_FakeSandbox("200")), "tpl", required=False)
        self.assertFalse(result.failed)


def _key_handler(status: int, payload: dict[str, Any]) -> Any:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload)

    handler.seen = seen  # type: ignore[attr-defined]
    return handler


class TestKeyCheck(unittest.TestCase):
    def test_missing_key_fails_naming_the_env_var_only(self) -> None:
        result = _Result()
        with patch.dict(os.environ, {}, clear=True):
            _key_check(result)
        (check,) = result.failed
        self.assertIn("OPENROUTER_API_KEY", check.name + check.detail)

    def test_prints_remaining_credit_and_never_the_key(self) -> None:
        secret = "sk-or-v1-supersecretvalue"
        handler = _key_handler(
            200, {"data": {"limit": 100.0, "usage": 12.5, "limit_remaining": 87.5}}
        )
        result = _Result()
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": secret}, clear=True):
            _key_check(result, transport=httpx.MockTransport(handler))
        self.assertFalse(result.failed)
        (check,) = result.checks
        self.assertIn("87.50", check.detail)
        self.assertIn("100.00", check.detail)
        self.assertNotIn(secret, check.detail + check.name)
        self.assertEqual(handler.seen[0].url.path, "/api/v1/key")

    def test_rejected_key_fails_without_echoing_it(self) -> None:
        secret = "sk-or-v1-rejectedvalue"
        handler = _key_handler(401, {"error": {"message": "no"}})
        result = _Result()
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": secret}, clear=True):
            _key_check(result, transport=httpx.MockTransport(handler))
        (check,) = result.failed
        self.assertIn("401", check.detail)
        self.assertNotIn(secret, check.detail)

    def test_doctor_output_never_contains_the_key(self) -> None:
        secret = "sk-or-v1-printedvalue"
        handler = _key_handler(
            200, {"data": {"limit": 100.0, "usage": 1.0, "limit_remaining": 99.0}}
        )
        buf = io.StringIO()
        with (
            patch.dict(os.environ, {"OPENROUTER_API_KEY": secret}, clear=True),
            patch("orchestral.doctor._KEY_TRANSPORT", httpx.MockTransport(handler)),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            run_doctor(probe=False, egress=False)
        self.assertNotIn(secret, buf.getvalue())
        self.assertIn("99.00", buf.getvalue())


class TestEgressCache(unittest.TestCase):
    def test_closed_is_fresh_for_the_same_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl", now=1000.0)
            self.assertEqual(
                read_egress_state(tmp, "cube.app", "tpl", now=1000.0 + 3599), "closed"
            )

    def test_older_than_one_hour_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl", now=1000.0)
            self.assertEqual(
                read_egress_state(tmp, "cube.app", "tpl", now=1000.0 + 3601), "unknown"
            )

    def test_other_endpoint_or_template_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl", now=1000.0)
            self.assertEqual(read_egress_state(tmp, "other.app", "tpl", now=1001.0), "unknown")
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl2", now=1001.0), "unknown")

    def test_missing_cache_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl"), "unknown")


_ISOLATED_ENV = {
    "ORCHESTRAL_CODE_RUNTIME": "isolated",
    "E2B_DOMAIN": "cube.app",
    "E2B_API_KEY": "k",
    "ORCHESTRAL_CUBE_TEMPLATE": "tpl",
    "OPENROUTER_API_KEY": "sk-test",
}


class TestRunEgressGate(unittest.TestCase):
    """`harness.py run` on an oracle-bearing task must stop before any model
    call unless the cached doctor result says egress is closed."""

    def _attempt(self, runs_dir: str, task: str = "v4-wide-mi-filters") -> tuple[MagicMock, Any]:
        args = harness.build_parser().parse_args(
            [
                "--runs-dir", runs_dir,
                "run", "--task", task,
                "--orchestrator", "vendor/orch", "--worker", "vendor/work",
                "--no-judge",
            ]
        )
        runner = MagicMock(side_effect=RuntimeError("stop: runner reached"))
        code: Any = None
        err = io.StringIO()
        with (
            patch.dict(os.environ, _ISOLATED_ENV, clear=True),
            patch.object(harness, "Runner", runner),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                harness.cmd_run(args)
            except SystemExit as exc:
                code = exc.code
        return runner, (code, err.getvalue())

    def test_cached_open_refuses_before_any_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            runner, (code, err) = self._attempt(tmp)
        runner.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("egress", err)

    def test_no_cache_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, (code, _err) = self._attempt(tmp)
        runner.assert_not_called()
        self.assertEqual(code, 1)

    def test_stale_closed_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl", now=time.time() - 3700)
            runner, (code, _err) = self._attempt(tmp)
        runner.assert_not_called()
        self.assertEqual(code, 1)

    def test_closed_for_another_endpoint_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "elsewhere.app", "tpl")
            runner, (code, _err) = self._attempt(tmp)
        runner.assert_not_called()
        self.assertEqual(code, 1)

    def test_fresh_closed_lets_the_run_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl")
            runner, _ = self._attempt(tmp)
        runner.assert_called()


if __name__ == "__main__":
    unittest.main()
