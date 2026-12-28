"""Doctor preflight + the provider-env gate's isolated-runtime check."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import tempfile
import time
import tomllib
import types
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx

import harness
from orchestral.doctor import (
    EGRESS_CACHE_NAME,
    _Check,
    _egress_check,
    _env_checks,
    _key_check,
    _Result,
    _sdk_check,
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

    def test_cube_extra_holds_the_sdk_to_v1(self) -> None:
        root = Path(__file__).resolve().parent.parent
        extras = tomllib.loads((root / "pyproject.toml").read_text())["project"][
            "optional-dependencies"]
        self.assertEqual(extras["cube"], ["e2b>=1.11,<2"])
        self.assertEqual(extras["e2b"], ["e2b>=1.11,<3"])

    def test_v2_sdk_on_cubesandbox_names_the_cube_extra(self) -> None:
        with patch("orchestral.doctor._load_sdk", return_value=(object, object, object)), \
                patch("importlib.metadata.version", return_value="2.68.0"):
            result = _Result()
            self.assertIsNone(_sdk_check(result, "cube.app"))
            self.assertIn(".[cube]", result.failed[0].detail)
            hosted = _Result()
            self.assertIsNotNone(_sdk_check(hosted, "e2b.dev"))
            self.assertFalse(hosted.failed)

    def test_missing_sdk_hint_works_with_and_without_a_clone(self) -> None:
        for domain, extra in (("cube.app", "cube"), ("e2b.dev", "e2b"), ("e2b.app", "e2b")):
            with self.subTest(domain=domain), \
                    patch("orchestral.doctor._load_sdk", return_value=None):
                result = _Result()
                self.assertIsNone(_sdk_check(result, domain))
                detail = result.failed[0].detail
                self.assertIn(f"-e '.[{extra}]' from the repository root", detail)
                self.assertIn(
                    f"'orchestral[{extra}] @ git+https://github.com/duketopceo/orchestral'", detail)

    def test_missing_sdk_without_a_domain_asks_for_the_domain(self) -> None:
        with patch("orchestral.doctor._load_sdk", return_value=None):
            result = _Result()
            self.assertIsNone(_sdk_check(result, ""))
        self.assertIn("set E2B_DOMAIN", result.failed[0].detail)

    def test_hosted_e2b_app_accepts_the_v2_sdk(self) -> None:
        with patch("orchestral.doctor._load_sdk", return_value=(object, object, object)), \
                patch("importlib.metadata.version", return_value="2.68.0"):
            result = _Result()
            self.assertIsNotNone(_sdk_check(result, "e2b.app"))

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

    def __init__(self, outcome: object, ip_outcome: object | None = None) -> None:
        self.killed = False
        self._outcome = outcome
        # the literal-IP probe answers separately when given, else like the host probe
        self._ip_outcome = outcome if ip_outcome is None else ip_outcome
        self.commands = self
        self.cmds: list[str] = []

    def run(self, cmd: str, request_timeout: float = 0.0) -> object:
        self.cmds.append(cmd)
        outcome = self._ip_outcome if "1.1.1.1" in cmd else self._outcome
        if isinstance(outcome, BaseException):
            raise outcome
        return types.SimpleNamespace(stdout=outcome, exit_code=0)

    def kill(self, request_timeout: float = 0.0) -> bool:
        self.killed = True
        return True


def _loaded(
    sandbox: _FakeSandbox | None,
    create_error: Exception | None = None,
    seen_kwargs: list[dict[str, Any]] | None = None,
) -> tuple[Any, Any, Any]:
    class _Sandbox:
        @staticmethod
        def create(**_kwargs: Any) -> _FakeSandbox:
            if seen_kwargs is not None:
                seen_kwargs.append(_kwargs)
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

    def test_dns_failure_alone_is_not_closed(self) -> None:
        # exit 6 on the hostname with the IP literal still reachable: open
        check = self._run(_loaded(_FakeSandbox(_CurlExit(6), ip_outcome="200")))
        self.assertFalse(check.ok)
        self.assertIn("OPEN", check.detail)

    def test_dns_failure_and_ip_refused_is_closed(self) -> None:
        for ip_exit in (7, 28):
            with self.subTest(ip_exit=ip_exit):
                check = self._run(_loaded(_FakeSandbox(_CurlExit(6), _CurlExit(ip_exit))))
                self.assertTrue(check.ok)
                self.assertIn("closed", check.detail)

    def test_ip_dns_style_exit_alone_does_not_prove_closed(self) -> None:
        # exit 6 on the IP literal makes no sense and proves nothing
        check = self._run(_loaded(_FakeSandbox(_CurlExit(7), _CurlExit(6))))
        self.assertFalse(check.ok)
        self.assertIn("unknown", check.detail)

    def test_host_timeout_and_ip_timeout_is_closed(self) -> None:
        check = self._run(_loaded(_FakeSandbox(_CurlExit(28))))
        self.assertTrue(check.ok)

    def test_ip_open_while_host_refused_is_open(self) -> None:
        check = self._run(_loaded(_FakeSandbox(_CurlExit(7), ip_outcome="301")))
        self.assertFalse(check.ok)
        self.assertIn("OPEN", check.detail)

    def test_host_open_wins_even_if_ip_refused(self) -> None:
        check = self._run(_loaded(_FakeSandbox("200", _CurlExit(7))))
        self.assertIn("OPEN", check.detail)

    def test_other_nonzero_exit_is_unknown(self) -> None:
        # 35 is a TLS handshake failure: a connection was made, so not closed
        check = self._run(_loaded(_FakeSandbox(_CurlExit(35))))
        self.assertFalse(check.ok)
        self.assertIn("unknown", check.detail)
        self.assertNotIn("closed", check.detail)

    def test_probe_sandbox_sets_allow_internet_access_false(self) -> None:
        seen: list[dict[str, Any]] = []
        sb = _FakeSandbox(_CurlExit(7))
        self._run(_loaded(sb, seen_kwargs=seen))
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0].get("allow_internet_access"), False)

    def test_probe_runs_a_hostname_and_a_literal_ip_command(self) -> None:
        sb = _FakeSandbox(_CurlExit(7))
        self._run(_loaded(sb))
        self.assertEqual(len(sb.cmds), 2)
        self.assertTrue(any("pypi.org" in c for c in sb.cmds))
        self.assertTrue(any("https://1.1.1.1" in c for c in sb.cmds))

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


class TestEgressCacheRobustness(unittest.TestCase):
    def test_corrupt_cache_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for body in ("{not json", "[]", "null", '{"state": "closed"}', ""):
                with self.subTest(body=body):
                    with open(os.path.join(tmp, EGRESS_CACHE_NAME), "w", encoding="utf-8") as fh:
                        fh.write(body)
                    self.assertEqual(read_egress_state(tmp, "cube.app", "tpl"), "unknown")

    def test_future_timestamp_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "closed", "cube.app", "tpl", now=5000.0)
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl", now=4000.0), "unknown")

    def test_unrecognised_state_reads_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "bogus", "cube.app", "tpl", now=1000.0)
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl", now=1001.0), "unknown")


class TestRunDoctorCache(unittest.TestCase):
    """run_doctor must write the verdict under the key the harness gate reads."""

    def _doctor(self, tmp: str, sandbox: _FakeSandbox, env: dict[str, str]) -> int:
        loaded = _loaded(sandbox)
        with (
            patch.dict(os.environ, env, clear=True),
            patch("orchestral.doctor._load_sdk", return_value=loaded),
            patch("orchestral.doctor.importlib.metadata.version", return_value="1.9.0"),
            patch("orchestral.doctor._dns_check"),
            patch("orchestral.doctor._tls_check"),
            patch("orchestral.doctor._key_check"),
            patch(
                "orchestral.doctor.run_unittest_suite",
                return_value={
                    "executed": True, "ok": True, "tests_run": 1,
                    "sandbox_image": "tpl", "sandbox_cleanup": "ok",
                },
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return run_doctor(runs_dir=tmp)

    def test_closed_is_cached_under_the_gate_key_and_exits_zero(self) -> None:
        env = dict(_ISOLATED_ENV, SSL_CERT_FILE="/ca.pem")
        with tempfile.TemporaryDirectory() as tmp:
            code = self._doctor(tmp, _FakeSandbox(_CurlExit(7)), env)
            self.assertEqual(code, 0)
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl"), "closed")

    def test_default_template_key_matches_the_harness_default(self) -> None:
        from orchestral.cubeexec import DEFAULT_TEMPLATE

        env = {k: v for k, v in _ISOLATED_ENV.items() if k != "ORCHESTRAL_CUBE_TEMPLATE"}
        env["SSL_CERT_FILE"] = "/ca.pem"
        with tempfile.TemporaryDirectory() as tmp:
            self._doctor(tmp, _FakeSandbox(_CurlExit(7)), env)
            self.assertEqual(read_egress_state(tmp, "cube.app", DEFAULT_TEMPLATE), "closed")

    def test_open_egress_fails_when_isolated_and_caches_open(self) -> None:
        env = dict(_ISOLATED_ENV, SSL_CERT_FILE="/ca.pem")
        with tempfile.TemporaryDirectory() as tmp:
            code = self._doctor(tmp, _FakeSandbox("200"), env)
            self.assertEqual(code, 1)
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl"), "open")

    def test_open_egress_is_a_warning_when_runtime_not_isolated(self) -> None:
        env = dict(_ISOLATED_ENV, SSL_CERT_FILE="/ca.pem")
        env["ORCHESTRAL_CODE_RUNTIME"] = "disabled"
        with tempfile.TemporaryDirectory() as tmp:
            # the runtime env check itself still fails; only the egress check is optional
            code = self._doctor(tmp, _FakeSandbox("200"), env)
            self.assertEqual(code, 1)
            self.assertEqual(read_egress_state(tmp, "cube.app", "tpl"), "open")

    def test_runtime_value_is_normalised(self) -> None:
        env = dict(_ISOLATED_ENV, SSL_CERT_FILE="/ca.pem")
        env["ORCHESTRAL_CODE_RUNTIME"] = " Isolated "
        with tempfile.TemporaryDirectory() as tmp:
            # the egress check must be required, so open fails the run
            self.assertEqual(self._doctor(tmp, _FakeSandbox("200"), env), 1)
            result = _Result()
            with patch.dict(os.environ, env, clear=True):
                _env_checks(result)
            runtime = next(c for c in result.checks if c.name == "ORCHESTRAL_CODE_RUNTIME")
            self.assertTrue(runtime.ok)


class TestOracleBearing(unittest.TestCase):
    def test_table(self) -> None:
        def task(meta: Any) -> Any:
            return types.SimpleNamespace(metadata=meta)

        cases: list[tuple[Any, bool]] = [
            ({"tests": "import unittest"}, True),
            ({"test_files": {"t.py": "x"}}, True),
            ({"tests": "", "test_files": {}}, False),
            ({"tests": None}, False),
            ({"other": 1}, False),
            ({}, False),
            (None, False),
        ]
        for meta, expected in cases:
            with self.subTest(meta=meta):
                self.assertIs(harness._oracle_bearing(task(meta)), expected)


class _GateHarness(unittest.TestCase):
    """Shared driver: call a cmd_* with a stubbed Runner and report how it ended."""

    def _call(
        self, argv: list[str], runs_dir: str, env: dict[str, str] | None = None
    ) -> tuple[MagicMock, Any, str]:
        args = harness.build_parser().parse_args(["--runs-dir", runs_dir, *argv])
        runner = MagicMock(side_effect=RuntimeError("stop: runner reached"))
        code: Any = None
        err = io.StringIO()
        with (
            patch.dict(os.environ, _ISOLATED_ENV if env is None else env, clear=True),
            patch.object(harness, "Runner", runner),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                args.func(args)
            except SystemExit as exc:
                code = exc.code
            except Exception:  # the stubbed Runner blowing up means the gate let it through
                code = "passed"
        return runner, code, err.getvalue()


_RUN_FLAGS = ["--orchestrator", "vendor/orch", "--worker", "vendor/work", "--no-judge"]
_ORACLE = "v4-wide-mi-filters"
_PLAIN = "api-order-lookup"


class TestGateBypasses(_GateHarness):
    def _run_argv(self, task: str, *extra: str) -> list[str]:
        return ["run", "--task", task, *_RUN_FLAGS, *extra]

    def test_dry_run_with_open_cache_is_not_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            runner, _code, err = self._call(self._run_argv(_ORACLE, "--dry-run"), tmp)
        self.assertNotIn("egress", err)
        runner.assert_called()

    def test_runtime_unset_is_not_blocked(self) -> None:
        env = {k: v for k, v in _ISOLATED_ENV.items() if k != "ORCHESTRAL_CODE_RUNTIME"}
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            runner, _code, err = self._call(self._run_argv(_ORACLE), tmp, env=env)
        self.assertNotIn("egress", err)
        runner.assert_called()

    def test_non_oracle_task_without_cache_is_not_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner, _code, err = self._call(self._run_argv(_PLAIN), tmp)
        self.assertNotIn("egress", err)
        runner.assert_called()

    def test_runtime_value_is_case_and_space_insensitive(self) -> None:
        env = dict(_ISOLATED_ENV, ORCHESTRAL_CODE_RUNTIME=" Isolated ")
        with tempfile.TemporaryDirectory() as tmp:
            runner, code, _err = self._call(self._run_argv(_ORACLE), tmp, env=env)
        runner.assert_not_called()
        self.assertEqual(code, 1)


class TestGateRefusesEveryRunCommand(_GateHarness):
    """Each command that can ship an oracle suite to a sandbox must exit 1
    before any Runner call when the cached verdict is open."""

    def _matrix(self, tmp: str) -> str:
        path = os.path.join(tmp, "matrix.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                "name: gate-test\norchestrators: [vendor/orch]\n"
                f"workers: [vendor/work]\ntasks: [{_ORACLE}]\n"
            )
        return path

    def _refused(self, argv: list[str], tmp: str) -> None:
        write_egress_cache(tmp, "open", "cube.app", "tpl")
        runner, code, err = self._call(argv, tmp)
        runner.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("egress", err)

    def test_grid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._refused(
                ["grid", "--task", _ORACLE, "--orchestrators", "vendor/orch",
                 "--workers", "vendor/work", "--no-judge"],
                tmp,
            )

    def test_batch_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._refused(["batch", "--batch-tasks", _ORACLE, *_RUN_FLAGS], tmp)

    def test_batch_mixed_with_a_non_oracle_task_still_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._refused(["batch", "--batch-tasks", _PLAIN, _ORACLE, *_RUN_FLAGS], tmp)

    def test_experiment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._refused(["experiment", "--matrix", self._matrix(tmp), "--no-judge-cache"], tmp)

    def test_ablate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._refused(
                ["ablate", "--task", _ORACLE, "--sweep", "retry_limit=0,1", *_RUN_FLAGS], tmp
            )

    def _meta(self, tmp: str, dry_run: bool) -> Any:
        return types.SimpleNamespace(
            run_id="r-orphan", status="running", task_id=_ORACLE,
            orchestrator="vendor/orch", worker="vendor/work",
            dry_run=dry_run, config={}, run_group=None, replicate=None, seed=None,
            run_dir=tmp,
        )

    def _recover(self, tmp: str, dry_run: bool) -> tuple[MagicMock, Any, str]:
        store = MagicMock()
        store.get_run.return_value = self._meta(tmp, dry_run)
        store.annotations.return_value = []
        with (
            patch.object(harness, "_run_preamble", return_value=(store, {}, None, [])),
            patch.object(harness, "run_is_stale", return_value=True),
        ):
            return self._call(["recover", "r-orphan", "--force"], tmp)

    def test_recover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            runner, code, err = self._recover(tmp, dry_run=False)
        runner.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("egress", err)

    def test_recover_of_a_dry_run_orphan_skips_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            runner, _code, err = self._recover(tmp, dry_run=True)
        self.assertNotIn("egress", err)
        runner.assert_called()

    def test_revalidate_refuses_before_any_validator_runs(self) -> None:
        from orchestral.storage import RunStore

        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            store = RunStore(tmp)
            meta = types.SimpleNamespace(run_id="r1", status="finished", task_id=_ORACLE)
            with (
                patch.object(RunStore, "list_runs", return_value=[meta]),
                patch("orchestral.revalidate.revalidate_runs") as revalidate,
            ):
                runner, code, err = self._call(["revalidate"], tmp)
            del store
        runner.assert_not_called()
        revalidate.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("egress", err)

    def test_revalidate_dry_run_is_still_gated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_egress_cache(tmp, "open", "cube.app", "tpl")
            meta = types.SimpleNamespace(run_id="r1", status="finished", task_id=_ORACLE)
            from orchestral.storage import RunStore

            with (
                patch.object(RunStore, "list_runs", return_value=[meta]),
                patch("orchestral.revalidate.revalidate_runs") as revalidate,
            ):
                _runner, code, err = self._call(["revalidate", "--dry-run", "--json"], tmp)
        # --dry-run only skips writes; the oracle suites still run in the sandbox
        self.assertEqual(code, 1)
        self.assertIn("egress", err)
        revalidate.assert_not_called()

    def test_revalidate_non_oracle_runs_are_not_blocked(self) -> None:
        from orchestral.storage import RunStore

        with tempfile.TemporaryDirectory() as tmp:
            meta = types.SimpleNamespace(run_id="r1", status="finished", task_id=_PLAIN)
            with (
                patch.object(RunStore, "list_runs", return_value=[meta]),
                patch("orchestral.revalidate.revalidate_runs") as revalidate,
            ):
                _runner, _code, err = self._call(["revalidate", "--json"], tmp)
        self.assertNotIn("egress", err)
        revalidate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
