"""scripts/build-roster.py: tiers, the pin rule, dated rosters, wave configs."""

from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestral.config import load_models

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build-roster.py"
SNAPSHOT = ROOT / "tests" / "fixtures" / "roster" / "catalog-2026-12.json.gz"
_SPEC = importlib.util.spec_from_file_location("build_roster", SCRIPT)
assert _SPEC and _SPEC.loader
br = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(br)


def _ep(provider: str, quant: str | None, uptime: float = 99.0, out: str = "0.000001",
        tag: str | None = None) -> dict:
    return {"provider_name": provider, "tag": tag or provider.lower(), "quantization": quant,
            "status": 0, "uptime_last_1d": uptime, "pricing": {"completion": out}}


def _model(mid: str, created: int = 1_780_000_000, out: str = "0.000001") -> dict:
    return {"id": mid, "name": f"Vendor: {mid}", "created": created, "context_length": 1000,
            "is_open_weight": True, "reasoning": False,
            "pricing": {"prompt": "0.0000001", "completion": out},
            "architecture": {"output_modalities": ["text"]}}


class TestPinRule(unittest.TestCase):
    def test_vendor_endpoint_beats_better_precision_third_party(self) -> None:
        pin = br.pick_pin("deepseek/x", [_ep("DeepInfra", "bf16"), _ep("DeepSeek", "fp8")])
        self.assertEqual(pin["provider_name"], "DeepSeek")

    def test_fp8_beats_unknown_among_third_parties(self) -> None:
        pin = br.pick_pin("deepseek/x", [_ep("Novita", None), _ep("DeepInfra", "fp8")])
        self.assertEqual(pin["provider_name"], "DeepInfra")

    def test_standard_tier_beats_flex_and_priority_on_the_same_host(self) -> None:
        # flex/priority are service tiers with their own latency, throttling
        # and price; a benchmark pins the standard endpoint
        eps = [_ep("DeepInfra", "fp8", uptime=99.9, tag="deepinfra/fp8/flex"),
               _ep("DeepInfra", "fp8", uptime=98.0, tag="deepinfra/fp8"),
               _ep("DeepInfra", "fp8", uptime=99.9, tag="deepinfra/fp8/priority")]
        self.assertEqual(br.pick_pin("deepseek/x", eps)["tag"], "deepinfra/fp8")

    def test_service_tier_does_not_outrank_the_vendor(self) -> None:
        eps = [_ep("DeepInfra", "fp8", tag="deepinfra/fp8"),
               _ep("DeepSeek", "fp8", tag="deepseek/flex")]
        self.assertEqual(br.pick_pin("deepseek/x", eps)["tag"], "deepseek/flex")

    def test_fp4_beats_int4(self) -> None:
        pin = br.pick_pin("deepseek/x", [_ep("Chutes", "int4"), _ep("Together", "fp4")])
        self.assertEqual(pin["provider_name"], "Together")


class TestBuildRows(unittest.TestCase):
    def _rows(self, models: list[dict], eps: dict[str, list[dict]]) -> list[dict]:
        tier1 = ({m["id"] for m in models} & set(br.TIER1_ORCHESTRATORS + br.TIER1_WORKERS))
        return br.build_rows({"models": models, "endpoints": eps}, tier1=tier1)

    def test_single_host_is_flagged_only_host_in_markdown(self) -> None:
        rows = self._rows([_model("acme/solo-1")], {"acme/solo-1": [_ep("Acme", "bf16")]})
        md = br.render_markdown(rows, "2026-12-14")
        line = next(ln for ln in md.splitlines() if "`acme/solo-1`" in ln)
        self.assertIn("only host", line)

    def test_preview_with_ga_build_is_superseded(self) -> None:
        models = [_model("acme/m2"), _model("acme/m2-preview")]
        eps = {m["id"]: [_ep("Acme", "bf16"), _ep("Other", "fp8")] for m in models}
        row = next(r for r in self._rows(models, eps) if r["id"] == "acme/m2-preview")
        self.assertEqual(row["tier"], "X")
        self.assertIn("superseded", row["note"])

    def test_missing_tier1_id_exits_naming_it(self) -> None:
        snap = {"fetched": "2026-12-14", "models": [_model("acme/m2")],
                "endpoints": {"acme/m2": [_ep("Acme", "bf16")]}}
        with self.assertRaises(SystemExit) as cm:
            br.build_rows(snap)
        self.assertIn(br.TIER1_ORCHESTRATORS[0], str(cm.exception))


    def test_tier1_model_with_no_endpoint_exits_naming_it(self) -> None:
        mid = br.TIER1_WORKERS[0]
        with self.assertRaises(SystemExit) as cm:
            self._rows([_model(mid)], {mid: []})
        self.assertIn(mid, str(cm.exception))


class TestOutputs(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def _run(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--snapshot", str(SNAPSHOT), "--out", str(self.tmp),
             "--wave", "2026-12", *extra],
            capture_output=True, text=True, cwd=ROOT)

    def test_snapshot_reproduces_committed_csv_byte_for_byte(self) -> None:
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stderr)
        committed = (ROOT / "docs" / "models" / "roster-2026-12.csv").read_bytes()
        self.assertEqual((self.tmp / "roster-2026-12.csv").read_bytes(), committed)
        self.assertEqual((self.tmp / "roster.csv").read_bytes(), committed)
        self.assertEqual((self.tmp / "roster.md").read_bytes(),
                         (ROOT / "docs" / "models" / "roster.md").read_bytes())

    def test_existing_dated_roster_is_never_overwritten(self) -> None:
        (self.tmp / "roster-2026-12.csv").write_text("frozen\n")
        res = self._run()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("roster-2026-12.csv", res.stderr)
        self.assertEqual((self.tmp / "roster-2026-12.csv").read_text(), "frozen\n")

    def test_wave_config_loads_and_redefines_no_existing_slug(self) -> None:
        cfg_dir = self.tmp / "models"
        cfg_dir.mkdir()
        for f in (ROOT / "models").glob("*.yaml"):
            if f.name.startswith("wave-"):
                continue
            (cfg_dir / f.name).write_text(f.read_text())
        existing = {m.slug for m in load_models(cfg_dir)}
        out = cfg_dir / "wave-2026-12.yaml"
        res = self._run("--emit-wave-config", str(out), "--models-dir", str(cfg_dir))
        self.assertEqual(res.returncode, 0, res.stderr)
        wave = [m for m in load_models(cfg_dir) if m.slug not in existing]
        slugs = [m.slug for m in load_models(cfg_dir)]
        self.assertEqual(len(slugs), len(set(slugs)), "a slug is defined twice")
        self.assertGreater(len(wave), 20)
        self.assertEqual(out.read_bytes(), (ROOT / "models" / "wave-2026-12.yaml").read_bytes())
        with open(self.tmp / "roster.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        pins = {r["id"]: r["pin_tag"] for r in rows}
        orch = [r for r in rows if r["tier"] == "1" and r["role"] == "orchestrator"
                and float(r["in_usd_mtok"]) >= 0]
        top_out = max(float(r["out_usd_mtok"]) for r in orch)
        routers = [m for m in wave if m.slug.startswith("openrouter/")]
        self.assertTrue(routers)
        for m in wave:
            if m in routers:
                self.assertNotIn("provider_pin", m.metadata)
                self.assertIs(m.metadata.get("router"), True)
                self.assertEqual(m.output_price_per_mtok, top_out)
                continue
            self.assertEqual(m.metadata["provider_pin"], [pins[m.slug]])
            self.assertEqual(m.metadata["roster_wave"], "2026-12")
            self.assertGreater(m.output_price_per_mtok, 0)

    def test_wave_config_with_no_new_model_exits(self) -> None:
        cfg_dir = self.tmp / "models"
        cfg_dir.mkdir()
        for f in (ROOT / "models").glob("*.yaml"):
            name = "earlier.yaml" if f.name.startswith("wave-") else f.name
            (cfg_dir / name).write_text(f.read_text())
        res = self._run("--emit-wave-config", str(cfg_dir / "wave-2026-12.yaml"),
                        "--models-dir", str(cfg_dir))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("no Tier 1 model", res.stderr)


class TestSnapshotFixture(unittest.TestCase):
    def test_fixture_keeps_only_fields_the_script_reads(self) -> None:
        snap = json.loads(gzip.decompress(SNAPSHOT.read_bytes()))
        self.assertEqual(set(snap), {"fetched", "models", "endpoints"})
        self.assertNotIn("description", snap["models"][0])


if __name__ == "__main__":
    unittest.main()
