"""Provider pinning (U3): the `--pin-from` roster CSV, `--pin MODEL=PIN`
overrides, and the pin riding on each role's wrapper into the chat payload.

No live calls: httpx.MockTransport stands in for the wire; harness commands
run with --dry-run and read the pin back from the recorded run config.
"""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import httpx

import harness
from orchestral.openrouter import OpenRouterClient
from orchestral.pins import PinError, load_pin_csv, parse_pin_overrides
from orchestral.runner import LabeledProvider
from orchestral.storage import RunStore

HEADER = (
    "tier,role,id,name,vendor,released,in_usd_mtok,out_usd_mtok,context,"
    "open_weight,reasoning,providers,pin_provider,pin_tag,pin_precision,"
    "pin_uptime_1d,note"
)


def _row(model_id: str, pin_tag: str) -> str:
    return f"1,orchestrator,{model_id},n,v,2026-01,1,2,1000,yes,yes,3,P,{pin_tag},fp8,99,"


def _write_roster(root: str, rows: list[str]) -> str:
    path = Path(root) / "roster.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    return str(path)


def _client_with(handler) -> OpenRouterClient:
    client = OpenRouterClient(api_key="k")
    client.client = httpx.Client(
        base_url="https://openrouter.ai/api/v1",
        transport=httpx.MockTransport(handler))
    return client


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
        "usage": {}})


class TestPayload(unittest.TestCase):
    def test_pin_in_request_json(self):
        bodies = []

        def handler(request):
            bodies.append(json.loads(request.content))
            return _ok(request)

        lp = LabeledProvider(_client_with(handler), {"role": "worker"},
                             provider_pin=["deepinfra/fp8"])
        lp.chat(model="org/m", messages=[])
        self.assertEqual(bodies[0]["provider"], {
            "order": ["deepinfra/fp8"],
            "allow_fallbacks": False,
            "require_parameters": True,
        })

    def test_no_pin_no_provider_key(self):
        bodies = []

        def handler(request):
            bodies.append(json.loads(request.content))
            return _ok(request)

        lp = LabeledProvider(_client_with(handler), {"role": "worker"})
        lp.chat(model="org/m", messages=[])
        self.assertNotIn("provider", bodies[0])

    def test_strict_signature_fake_still_runs(self):
        class Strict:
            def chat(self, model, messages, max_tokens=4096, temperature=0.4):
                return {"content": "ok"}

        lp = LabeledProvider(Strict(), {"role": "worker"},
                             provider_pin=["deepinfra/fp8"])
        self.assertEqual(lp.chat(model="m", messages=[])["content"], "ok")


class TestPinFiles(unittest.TestCase):
    def test_load_reads_pin_tag_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_roster(tmp, [
                _row("acme/orch", "deepinfra/fp8/flex"),
                _row("acme/nopin", ""),
            ])
            self.assertEqual(load_pin_csv(path), {"acme/orch": "deepinfra/fp8/flex"})

    def test_overrides_parse(self):
        self.assertEqual(
            parse_pin_overrides(["a/b=hostB/fp8", "c/d=x"]),
            {"a/b": "hostB/fp8", "c/d": "x"})
        with self.assertRaises(PinError):
            parse_pin_overrides(["no-equals-sign"])


def _args(**over):
    base = {
        "task": "code-fizzbuzz",
        "orchestrator": "acme/orch",
        "worker": "acme/worker",
        "orchestrators": None,
        "workers": None,
        "planner": "raw",
        "judge": None,
        "no_judge": True,
        "no_judge_cache": False,
        "retry_limit": None,
        "prompt_variant": None,
        "jobs": 1,
        "dry_run": True,
        "json": False,
        "verbose": False,
        "group": None,
        "replicate": None,
        "replicates": 1,
        "seed": None,
        "runs_dir": None,
        "tasks_dir": "tasks",
        "models_dir": "models",
        "pin_from": None,
        "pin": [],
    }
    base.update(over)
    return argparse.Namespace(**base)


def _pins_by_slug(runs_dir: str) -> dict[str, list | None]:
    """role slug -> recorded provider_pin (None when unpinned)."""
    out: dict[str, list | None] = {}
    for run in RunStore(runs_dir).list_runs(limit=None):
        for role in ("orchestrator", "worker"):
            cfg = run.config[role]
            out[cfg["slug"]] = (cfg.get("metadata") or {}).get("provider_pin")
    return out


class TestPinFrom(unittest.TestCase):
    def _run(self, cmd, **over):
        with tempfile.TemporaryDirectory() as tmp:
            rows = over.pop("rows", None) or [
                _row("acme/orch", "hostA/fp8"), _row("acme/worker", "hostB/bf16")]
            roster = _write_roster(tmp, rows)
            args = _args(runs_dir=tmp, pin_from=roster, **over)
            with redirect_stdout(io.StringIO()):
                cmd(args)
            return _pins_by_slug(tmp)

    def test_pin_from_sets_provider_pin_on_both_roles(self):
        pins = self._run(harness.cmd_run)
        self.assertEqual(pins["acme/orch"], ["hostA/fp8"])
        self.assertEqual(pins["acme/worker"], ["hostB/bf16"])

    def test_missing_worker_pin_exits_before_any_run_and_names_slug(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8")])
            args = _args(runs_dir=tmp, pin_from=roster)
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_run(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("acme/worker", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])

    def test_router_orchestrator_allowed_and_unpinned(self):
        pins = self._run(
            harness.cmd_run, orchestrator="openrouter/auto-code",
            rows=[_row("acme/worker", "hostB/bf16")])
        self.assertIsNone(pins["openrouter/auto-code"])
        self.assertEqual(pins["acme/worker"], ["hostB/bf16"])

    def test_override_replaces_one_model_only(self):
        pins = self._run(harness.cmd_run, pin=["acme/worker=hostC/fp8"])
        self.assertEqual(pins["acme/worker"], ["hostC/fp8"])
        self.assertEqual(pins["acme/orch"], ["hostA/fp8"])

    def test_override_for_a_model_not_in_the_run_exits_naming_it(self):
        # a typo in a provider-study --pin would otherwise run the roster host
        # and file the result under the study host's group
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8"),
                                         _row("acme/worker", "hostB/bf16")])
            args = _args(runs_dir=tmp, pin_from=roster, pin=["acme/wroker=hostC/fp8"])
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_run(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("acme/wroker", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])

    def test_judge_needs_no_pin(self):
        # a judge left on resolves ad hoc with no roster row and no error
        pins = self._run(harness.cmd_run, no_judge=False, judge="acme/judge")
        self.assertEqual(pins["acme/orch"], ["hostA/fp8"])

    def test_grid_cells_carry_their_own_pins(self):
        rows = [_row(m, f"host-{m.split('/')[1]}/fp8")
                for m in ("a/o1", "a/o2", "a/w1", "a/w2")]
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, rows)
            args = _args(
                runs_dir=tmp, pin_from=roster, jobs=4,
                orchestrators="a/o1,a/o2", workers="a/w1,a/w2")
            with redirect_stdout(io.StringIO()):
                harness.cmd_grid(args)
            runs = RunStore(tmp).list_runs(limit=None)
            self.assertEqual(len(runs), 4)
            for run in runs:
                for role in ("orchestrator", "worker"):
                    cfg = run.config[role]
                    self.assertEqual(
                        cfg["metadata"]["provider_pin"],
                        [f"host-{cfg['slug'].split('/')[1]}/fp8"])


if __name__ == "__main__":
    unittest.main()
