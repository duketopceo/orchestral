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
from unittest.mock import MagicMock

import httpx

import harness
from orchestral.config import ModelConfig, TaskSpec
from orchestral.openrouter import OpenRouterClient, ProviderConfigError
from orchestral.pins import PinError, load_pin_csv, parse_pin_overrides
from orchestral.runner import LabeledProvider, Runner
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


class TestRouterNeverPinned(unittest.TestCase):
    def test_roster_entry_for_a_router_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [
                _row("openrouter/auto-code", "hostR/fp8"),
                _row("acme/worker", "hostB/bf16")])
            args = _args(runs_dir=tmp, pin_from=roster,
                         orchestrator="openrouter/auto-code")
            with redirect_stdout(io.StringIO()):
                harness.cmd_run(args)
            pins = _pins_by_slug(tmp)
        self.assertIsNone(pins["openrouter/auto-code"])
        self.assertEqual(pins["acme/worker"], ["hostB/bf16"])

    def test_explicit_pin_for_a_router_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/worker", "hostB/bf16")])
            args = _args(runs_dir=tmp, pin_from=roster,
                         orchestrator="openrouter/auto-code",
                         pin=["openrouter/auto-code=hostR/fp8"])
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_run(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("openrouter/auto-code", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])


class TestNonOpenRouterNeverPinned(unittest.TestCase):
    def test_client_rejects_pin_on_other_backend(self):
        client = OpenRouterClient(
            api_key="k", base_url="http://127.0.0.1:8090/v1",
            provider="openai-compatible")
        with self.assertRaises(ProviderConfigError):
            client.chat(model="m", messages=[], provider_pin=["hostA/fp8"])

    def test_client_unpinned_call_on_other_backend_unchanged(self):
        bodies = []

        def handler(request):
            bodies.append(json.loads(request.content))
            return _ok(request)

        client = OpenRouterClient(
            api_key="k", base_url="http://127.0.0.1:8090/v1",
            provider="openai-compatible")
        client.client = httpx.Client(
            base_url="http://127.0.0.1:8090/v1",
            transport=httpx.MockTransport(handler))
        client.chat(model="m", messages=[])
        self.assertNotIn("provider", bodies[0])

    def test_pin_from_skips_non_openrouter_worker_without_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8")])
            args = _args(runs_dir=tmp, pin_from=roster,
                         worker="laya/local-decision")
            with redirect_stdout(io.StringIO()):
                harness.cmd_run(args)
            pins = _pins_by_slug(tmp)
        self.assertEqual(pins["acme/orch"], ["hostA/fp8"])
        self.assertIsNone(pins["laya/local-decision"])

    def test_explicit_pin_for_non_openrouter_model_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8")])
            args = _args(runs_dir=tmp, pin_from=roster,
                         worker="laya/local-decision",
                         pin=["laya/local-decision=hostA/fp8"])
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_run(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("laya/local-decision", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])

    def test_executor_worker_is_exempt_and_refuses_explicit_pin(self):
        executor = ModelConfig(
            slug="acme/agent", name="agent", role="worker",
            input_price_per_mtok=0.0, output_price_per_mtok=0.0,
            metadata={"executor": "codex"})
        orch = ModelConfig(
            slug="acme/orch", name="o", role="orchestrator",
            input_price_per_mtok=0.0, output_price_per_mtok=0.0)
        a = argparse.Namespace(pin_map={"acme/orch": "hostA/fp8"},
                               pin_from="roster.csv", pin=[])
        out = harness._pin_models(a, orch, executor)
        self.assertEqual(out[0].metadata["provider_pin"], ["hostA/fp8"])
        self.assertNotIn("provider_pin", out[1].metadata)
        b = argparse.Namespace(
            pin_map={"acme/orch": "hostA/fp8", "acme/agent": "hostX"},
            pin_from=None, pin=["acme/agent=hostX"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            harness._pin_models(b, orch, executor)


class TestMediaWorkerNeverPinned(unittest.TestCase):
    """image/video delegation bypasses chat(), so a worker pin cannot be sent."""

    def _image_args(self, tmp, **over):
        return _args(runs_dir=tmp, task="image-hero-coffee",
                     worker="google/gemini-2.5-flash-image", **over)

    def test_explicit_worker_pin_exits_1_before_any_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = self._image_args(
                tmp, pin=["google/gemini-2.5-flash-image=hostW/fp8"])
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_run(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("google/gemini-2.5-flash-image", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])

    def test_pin_from_exempts_worker_and_never_records_its_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [
                _row("acme/orch", "hostA/fp8"),
                _row("google/gemini-2.5-flash-image", "hostW/fp8")])
            args = self._image_args(tmp, pin_from=roster)
            with redirect_stdout(io.StringIO()):
                harness.cmd_run(args)
            pins = _pins_by_slug(tmp)
        self.assertEqual(pins["acme/orch"], ["hostA/fp8"])
        self.assertIsNone(pins["google/gemini-2.5-flash-image"])

    def test_pin_from_without_worker_row_does_not_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8")])
            args = self._image_args(tmp, pin_from=roster)
            with redirect_stdout(io.StringIO()):
                harness.cmd_run(args)
            self.assertEqual(len(RunStore(tmp).list_runs(limit=None)), 1)

    def test_batch_with_a_media_task_refuses_worker_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(
                runs_dir=tmp, worker="google/gemini-2.5-flash-image",
                batch_dir=None, batch_tasks=["code-fizzbuzz", "image-hero-coffee"],
                pin=["google/gemini-2.5-flash-image=hostW/fp8"])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                harness.cmd_batch(args)
            self.assertEqual(ctx.exception.code, 1)


    def test_mixed_batch_refuses_roster_pins_instead_of_dropping_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [
                _row("acme/orch", "hostA/fp8"),
                _row("google/gemini-2.5-flash-image", "hostW/fp8")])
            args = _args(
                runs_dir=tmp, worker="google/gemini-2.5-flash-image",
                batch_dir=None, batch_tasks=["code-fizzbuzz", "image-hero-coffee"],
                pin_from=roster)
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                harness.cmd_batch(args)
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("launch them separately", err.getvalue())
            self.assertEqual(RunStore(tmp).list_runs(limit=None), [])

    def test_unpinned_media_worker_is_announced(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = _write_roster(tmp, [_row("acme/orch", "hostA/fp8")])
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                harness.cmd_run(self._image_args(tmp, pin_from=roster))
            self.assertIn("google/gemini-2.5-flash-image runs unpinned", err.getvalue())


class TestConfigPins(unittest.TestCase):
    """A pin written in models/*.yaml follows the same rules as a flag."""

    def _model(self, slug, **metadata):
        return ModelConfig(slug=slug, name="m", role="worker", input_price_per_mtok=1,
                           output_price_per_mtok=1,
                           metadata={"provider_pin": ["hostA/fp8"], **metadata})

    def test_exempt_models_lose_a_config_pin_with_and_without_flags(self):
        models = [self._model("acme/orch"), self._model("openrouter/auto"),
                  self._model("local/m", provider="openai", base_url="http://localhost:1/v1"),
                  self._model("acme/img")]
        for pin_map in (None, {"acme/orch": "hostA/fp8"}):
            args = _args(pin_map=pin_map)
            with redirect_stderr(io.StringIO()):
                out = harness._pin_models(args, *models, blocked={3: "media"})
            self.assertEqual([(m.metadata or {}).get("provider_pin") for m in out],
                             [["hostA/fp8"], None, None, None])

    def test_mixed_tasks_with_a_config_pinned_worker_are_refused(self):
        tasks = [MagicMock(type="image"), MagicMock(type="code")]
        plain = harness._with_pin(self._model("acme/w"), None)
        harness._refuse_mixed_pins(_args(), tasks, [plain])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            harness._refuse_mixed_pins(_args(), tasks, [self._model("acme/w")])

    def test_runs_record_the_pins_they_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = _args(runs_dir=tmp, pin=["acme/orch=hostA/fp8"])
            with redirect_stdout(io.StringIO()):
                harness.cmd_run(args)
            run = RunStore(tmp).list_runs(limit=None)[0]
        self.assertEqual(run.config["sent_pins"],
                         {"orchestrator": ["hostA/fp8"], "worker": None})


class TestGatewayWarning(unittest.TestCase):
    def test_pinned_launch_through_the_gateway_warns(self):
        from unittest.mock import patch
        plain = ModelConfig(slug="acme/orch", name="o", role="orchestrator",
                            input_price_per_mtok=1, output_price_per_mtok=1)
        pinned = harness.replace(plain, metadata={"provider_pin": ["hostA/fp8"]})
        env = {"OPENROUTER_API_KEY": "x", "ORCHESTRAL_AIG_GATEWAY": "acct/gw"}
        for model, expected in ((plain, False), (pinned, True)):
            err = io.StringIO()
            with patch.dict("os.environ", env), redirect_stderr(err):
                harness._check_provider_envs(_args(dry_run=False), model)
            self.assertEqual("unverified" in err.getvalue(), expected)


class TestPinMismatches(unittest.TestCase):
    """Resuming a matrix must not pool runs from different endpoints."""

    def test_only_changed_pins_are_reported(self):
        from unittest.mock import patch

        from orchestral.experiment import Matrix, pin_mismatches
        matrix = Matrix(name="m", orchestrators=["a/o"], workers=["a/w"], tasks=["t"])
        real = {"status": "finished", "dry_run": False, "passes": True}
        run = MagicMock(config={"sent_pins": {"orchestrator": ["h1"], "worker": None}}, **real)
        failed = MagicMock(config={"sent_pins": {"orchestrator": ["typo"]}},
                           status="failed", dry_run=False, passes=None)
        # before pins were sent, a config pin was stored but had no effect
        legacy = MagicMock(config={"orchestrator": {"metadata": {"provider_pin": ["h1"]}}}, **real)
        o, w = ("orchestrator", "a/o"), ("worker", "a/w")
        with patch("orchestral.experiment.cell_runs",
                   return_value={"baseline": [run], "jev": []}):
            self.assertEqual(pin_mismatches(MagicMock(), matrix, {o: ["h1"], w: None}), [])
            unpinned = pin_mismatches(MagicMock(), matrix, {o: None, w: None})
            repinned = pin_mismatches(MagicMock(), matrix, {o: ["h1"], w: ["h2"]})
        with patch("orchestral.experiment.cell_runs", return_value={"baseline": [legacy]}):
            self.assertEqual(len(pin_mismatches(MagicMock(), matrix, {o: ["h1"], w: None})), 1)
        with patch("orchestral.experiment.cell_runs", return_value={"baseline": [failed]}):
            self.assertEqual(pin_mismatches(MagicMock(), matrix, {o: ["h1"], w: None}), [])
        self.assertEqual(len(unpinned), 1)
        self.assertIn("orchestrator a/o", unpinned[0])
        self.assertEqual(len(repinned), 1)
        self.assertIn("worker a/w", repinned[0])


def _pin_client(content: str) -> MagicMock:
    client = MagicMock()
    client.supports_provider_pin = True
    client.supports_labels = True
    client.chat.return_value = {
        "content": content,
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "latency_ms": 1, "id": "m"}
    return client


class TestRunnerDeliversPins(unittest.TestCase):
    """Non-dry-run: each role's pin reaches its own chat() call; the judge,
    on a client shared with the worker, gets none."""

    def test_distinct_pins_reach_chat_and_judge_gets_none(self):
        plan = {"subtasks": [{"id": 0, "description": "hero"}]}
        orch = _pin_client("")
        orch.chat.side_effect = [
            {"content": json.dumps(plan),
             "usage": {"prompt_tokens": 10, "completion_tokens": 5},
             "latency_ms": 1, "id": "p"},
            {"content": "<html><head><title>T</title></head><body>ok</body></html>",
             "usage": {"prompt_tokens": 10, "completion_tokens": 5},
             "latency_ms": 1, "id": "a"},
        ]
        shared = _pin_client("<section>hero</section>")
        shared.chat.side_effect = None
        shared.chat.return_value = {
            "content": "<section>hero</section>",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "latency_ms": 1, "id": "w"}

        def mk(slug, role, pin=None):
            meta = {"provider_pin": [pin]} if pin else {}
            return ModelConfig(
                slug=slug, name=slug, role=role,
                input_price_per_mtok=0.1, output_price_per_mtok=0.4,
                metadata=meta)

        judge_reply = json.dumps({"score": 9, "passed": True, "reasoning": "ok"})
        calls = []

        def worker_or_judge(*args, **kwargs):
            calls.append(kwargs)
            if kwargs.get("model") == "j/m":
                return {"content": judge_reply,
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                        "latency_ms": 1, "id": "j"}
            return shared.chat.return_value

        shared.chat.side_effect = worker_or_judge
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner(
                runs_dir=tmp, store=RunStore(tmp),
                clients={"orchestrator": orch, "worker": shared, "judge": shared})
            meta = runner.run(
                TaskSpec(id="t1", type="html", prompt="build a page"),
                mk("o/m", "orchestrator", "hostO/fp8"),
                mk("w/m", "worker", "hostW/bf16"),
                mk("j/m", "judge"))
        self.assertEqual(meta.status, "finished")
        for call in orch.chat.call_args_list:
            self.assertEqual(call.kwargs.get("provider_pin"), ["hostO/fp8"])
        worker_calls = [c for c in calls if c.get("model") == "w/m"]
        judge_calls = [c for c in calls if c.get("model") == "j/m"]
        self.assertTrue(worker_calls)
        self.assertTrue(judge_calls)
        for c in worker_calls:
            self.assertEqual(c.get("provider_pin"), ["hostW/bf16"])
        for c in judge_calls:
            self.assertNotIn("provider_pin", c)


if __name__ == "__main__":
    unittest.main()


class TestExperimentPinsByRole(unittest.TestCase):
    """A slug listed as both orchestrator and media worker keeps its
    orchestrator pin; only the worker instance goes unpinned."""

    def test_overlapping_slug_keeps_orchestrator_pin(self):
        from unittest.mock import patch
        img = "google/gemini-2.5-flash-image"
        seen: dict[str, ModelConfig] = {}

        class _FakeRunner:
            def __init__(self, **_kw):
                pass

            def run(self, task, orchestrator, worker, judge, extra_judges=None):
                seen["orchestrator"], seen["worker"] = orchestrator, worker
                return MagicMock()

        def _fake_experiment(store, matrix, *, launch, tasks, **_kw):
            cell = matrix.cells[0]
            launch(cell, "baseline", 1, "g", None)
            return {"matrix": matrix.name, "spend": 0.0, "stopped": None, "cells": {}}

        with tempfile.TemporaryDirectory() as tmp:
            mpath = Path(tmp) / "m.yaml"
            mpath.write_text(
                f"name: m\norchestrators: [{img}]\nworkers: [{img}]\n"
                "tasks: [image-hero-coffee]\n", encoding="utf-8")
            args = argparse.Namespace(
                matrix=str(mpath), tasks_dir="tasks", models_dir="models",
                runs_dir=tmp, budget=1.0, daily_cap=None, batch_size=1,
                diff_eps=0.15, seed=None, jobs=1, dry_run=False, json=False,
                retry_limit=None, pin_from="roster.csv",
                pin_map={img: "hostO/fp8"}, pin=[])
            with patch.object(harness, "_run_preamble",
                              return_value=(RunStore(tmp), {}, None, [])), \
                    patch.object(harness, "_check_provider_envs"), \
                    patch.object(harness, "_check_egress_gate"), \
                    patch.object(harness, "_runner_kwargs", return_value={}), \
                    patch.object(harness, "Runner", _FakeRunner), \
                    patch.object(harness, "run_experiment", _fake_experiment), \
                    redirect_stdout(io.StringIO()):
                harness.cmd_experiment(args)
        self.assertEqual(seen["orchestrator"].metadata.get("provider_pin"), ["hostO/fp8"])
        self.assertNotIn("provider_pin", seen["worker"].metadata or {})
