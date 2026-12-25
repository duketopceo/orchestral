#!/usr/bin/env python3
"""Render deterministic Paper-theme SVG showcase cards from scrubbed public JSON.

Reads only ``v2-leaderboard.json`` and ``v2-cards.json`` (never raw transcripts
or model-authored fields). Optionally builds a silent 5-second H.264 landing
clip via ``ffmpeg`` when ``--clip`` is passed.
"""

from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

WIDTH = 1200
HEIGHT = 675

BG = "#F7F8F8"
SURFACE = "#FFFFFF"
BORDER = "#D7DCE0"
INK = "#0E1012"
MUTED = "#5A626A"
PASS = "#1B7F4B"
FAIL = "#B83227"
ACCENT = "#1D5FA7"

FONT_SANS = "'Instrument Sans', -apple-system, BlinkMacSystemFont, sans-serif"
FONT_MONO = "'IBM Plex Mono', ui-monospace, SFMono-Regular, monospace"


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.1f}%"


def _fmt_usd(value: Any, decimals: int = 2) -> str:
    if value is None:
        return "n/a"
    return f"${float(value):.{decimals}f}"


def _svg_shell(title: str, subtitle: str, body: str, footer: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}">\n'
        f'  <rect width="{WIDTH}" height="{HEIGHT}" fill="{BG}"/>\n'
        f'  <rect x="36" y="36" width="{WIDTH - 72}" height="{HEIGHT - 72}" '
        f'fill="{SURFACE}" stroke="{BORDER}" stroke-width="1.5"/>\n'
        f'  <rect x="36" y="36" width="{WIDTH - 72}" height="4" fill="{INK}"/>\n'
        f'  <text x="76" y="96" font-family="{FONT_MONO}" font-size="15" '
        f'fill="{MUTED}" letter-spacing="1.5">{_esc(subtitle)}</text>\n'
        f'  <text x="76" y="148" font-family="{FONT_SANS}" font-size="40" '
        f'font-weight="700" fill="{INK}">{_esc(title)}</text>\n'
        f'  <line x1="76" y1="172" x2="{WIDTH - 76}" y2="172" stroke="{BORDER}" stroke-width="1"/>\n'
        f'{body}\n'
        f'  <line x1="76" y1="{HEIGHT - 96}" x2="{WIDTH - 76}" y2="{HEIGHT - 96}" '
        f'stroke="{BORDER}" stroke-width="1"/>\n'
        f'  <text x="76" y="{HEIGHT - 64}" font-family="{FONT_MONO}" font-size="14" '
        f'fill="{MUTED}">{_esc(footer)}</text>\n'
        f'  <text x="{WIDTH - 76}" y="{HEIGHT - 64}" text-anchor="end" '
        f'font-family="{FONT_MONO}" font-size="14" fill="{INK}">'
        f'github.com/duketopceo/orchestral</text>\n'
        f'</svg>\n'
    )


def render_headline_card(leaderboard: dict[str, Any]) -> str:
    suite = str(leaderboard.get("suite") or "v2-core-10")
    totals = leaderboard.get("totals") or {}
    stats = [
        ("TOTAL RUNS", str(int(totals.get("runs") or 0))),
        ("FINISHED", str(int(totals.get("finished") or 0))),
        ("PASSED", str(int(totals.get("passed") or 0))),
        ("PAIRINGS", str(int(totals.get("pairings") or 0))),
        ("ELIGIBLE", str(int(totals.get("eligible_pairings") or 0))),
        ("ALL-RUNS SPEND", _fmt_usd(totals.get("cost_total_usd") or 0.0)),
    ]
    parts: list[str] = []
    for idx, (label, value) in enumerate(stats):
        col = idx % 3
        row = idx // 3
        x = 76 + col * 360
        y = 248 + row * 155
        parts.append(
            f'  <text x="{x}" y="{y}" font-family="{FONT_MONO}" font-size="14" '
            f'fill="{MUTED}" letter-spacing="1.2">{_esc(label)}</text>'
        )
        parts.append(
            f'  <text x="{x}" y="{y + 62}" font-family="{FONT_MONO}" font-size="52" '
            f'font-weight="600" fill="{INK}">{_esc(value)}</text>'
        )
    return _svg_shell(
        title="Cheap planner + cheap worker, measured.",
        subtitle=f"ORCHESTRAL · {suite.upper()} · HEADLINE",
        body="\n".join(parts),
        footer=f"Source: {suite} scrubbed public snapshot (all-runs cost basis)",
    )


def render_pairings_card(leaderboard: dict[str, Any]) -> str:
    suite = str(leaderboard.get("suite") or "v2-core-10")
    rows = list(leaderboard.get("rows") or [])
    rows.sort(
        key=lambda r: (
            bool(r.get("low_sample")),
            -(float(r.get("pass_rate") or 0.0)),
            float(r.get("cost_per_pass") if r.get("cost_per_pass") is not None else 1e9),
            str(r.get("orchestrator") or ""),
            str(r.get("worker") or ""),
        )
    )
    top = rows[:5]
    parts: list[str] = []
    bar_x = 560
    bar_w = 340
    if not top:
        parts.append(
            f'  <text x="76" y="340" font-family="{FONT_MONO}" font-size="20" '
            f'fill="{MUTED}">No pairing rows in snapshot yet.</text>'
        )
    for idx, row in enumerate(top):
        y = 228 + idx * 70
        pair = f"{row.get('orchestrator', '?')} -> {row.get('worker', '?')}"
        raw_pass = row.get("pass_rate")
        macro_pass = row.get("macro_pass_rate")
        frac = max(0.0, min(1.0, float(raw_pass or 0.0)))
        fill = MUTED if row.get("low_sample") else PASS
        cpp = _fmt_usd(row.get("cost_per_pass"), decimals=4) if row.get("cost_per_pass") is not None else "n/a"
        meta = f"n={int(row.get('runs') or 0)}  t={int(row.get('tasks_covered') or 0)}  {cpp}/pass"
        parts.append(
            f'  <text x="76" y="{y}" font-family="{FONT_MONO}" font-size="14" '
            f'fill="{INK}">{_esc(pair[:52])}</text>'
        )
        parts.append(
            f'  <text x="76" y="{y + 20}" font-family="{FONT_MONO}" font-size="12" '
            f'fill="{MUTED}">{_esc(meta)}</text>'
        )
        parts.append(
            f'  <rect x="{bar_x}" y="{y - 12}" width="{bar_w}" height="22" fill="{BG}" stroke="{BORDER}"/>'
        )
        parts.append(
            f'  <rect x="{bar_x}" y="{y - 12}" width="{int(bar_w * frac)}" height="22" fill="{fill}"/>'
        )
        parts.append(
            f'  <text x="{bar_x + bar_w + 18}" y="{y + 5}" font-family="{FONT_MONO}" font-size="15" '
            f'fill="{INK}">{_esc(_fmt_pct(raw_pass))} / {_esc(_fmt_pct(macro_pass))}</text>'
        )
    return _svg_shell(
        title="Planner x worker pass rate (raw / macro).",
        subtitle=f"ORCHESTRAL · {suite.upper()} · TOP PAIRINGS",
        body="\n".join(parts),
        footer="Gray bars = incomplete/low-sample; dollars and n share all-runs basis",
    )


def render_failures_card(leaderboard: dict[str, Any]) -> str:
    suite = str(leaderboard.get("suite") or "v2-core-10")
    totals = leaderboard.get("totals") or {}
    failures = dict(totals.get("failures_by_reason") or {})
    total_f = sum(int(v) for v in failures.values())
    ranked = sorted(failures.items(), key=lambda kv: (-int(kv[1]), str(kv[0])))[:6]
    parts: list[str] = []
    bar_x = 460
    bar_w = 500
    if not ranked:
        parts.append(
            f'  <text x="76" y="340" font-family="{FONT_MONO}" font-size="20" '
            f'fill="{PASS}">0 failure records in this snapshot.</text>'
        )
    for idx, (reason, count) in enumerate(ranked):
        c = int(count)
        frac = (c / total_f) if total_f else 0.0
        y = 228 + idx * 58
        parts.append(
            f'  <text x="76" y="{y + 4}" font-family="{FONT_MONO}" font-size="15" '
            f'fill="{INK}">{_esc(reason[:38])}</text>'
        )
        parts.append(
            f'  <rect x="{bar_x}" y="{y - 12}" width="{bar_w}" height="22" fill="{BG}" stroke="{BORDER}"/>'
        )
        parts.append(
            f'  <rect x="{bar_x}" y="{y - 12}" width="{int(bar_w * frac)}" height="22" fill="{FAIL}"/>'
        )
        parts.append(
            f'  <text x="{bar_x + bar_w + 18}" y="{y + 4}" font-family="{FONT_MONO}" font-size="15" '
            f'fill="{INK}">{c} ({frac * 100:.1f}%)</text>'
        )
    return _svg_shell(
        title=f"Where {total_f} failures actually happened.",
        subtitle=f"ORCHESTRAL · {suite.upper()} · FAILURE TAXONOMY",
        body="\n".join(parts),
        footer="Taxonomy derived from structured failure_reason records only",
    )


def render_methodology_card(cards: dict[str, Any]) -> str:
    suite = str(cards.get("suite") or "v2-core-10")
    eligible = int(cards.get("eligible_count") or 0)
    pillars = [
        ("FIXED SUITE", f"{suite}: 6 real-repo bugfixes + 4 wide decomposition tasks"),
        ("ISOLATION", "Verifier-owned test oracle; isolated sandbox required for eligibility"),
        ("TELEMETRY", "OpenRouter Broadcast OTLP spans -> Cloudflare D1/R2 (bodies stripped)"),
        ("OPEN DATA", f"{eligible} eligible pairing(s) mirrored openly; holdouts stay private"),
    ]
    parts: list[str] = []
    for idx, (label, detail) in enumerate(pillars):
        y = 236 + idx * 80
        parts.append(
            f'  <rect x="76" y="{y - 26}" width="6" height="44" fill="{ACCENT}"/>'
        )
        parts.append(
            f'  <text x="102" y="{y - 4}" font-family="{FONT_MONO}" font-size="14" '
            f'fill="{ACCENT}" letter-spacing="1.2">{_esc(label)}</text>'
        )
        parts.append(
            f'  <text x="102" y="{y + 22}" font-family="{FONT_SANS}" font-size="22" '
            f'fill="{INK}">{_esc(detail)}</text>'
        )
    return _svg_shell(
        title="Open-source alternative to closed routing evals.",
        subtitle="ORCHESTRAL · METHODOLOGY",
        body="\n".join(parts),
        footer="AGPL-3.0 · Self-hostable · Official OpenRouter SDK + Pi Agent / OpenCode",
    )


def render_cards(
    leaderboard: dict[str, Any],
    cards: dict[str, Any],
    out_dir: Path,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rendered = [
        ("01-headline.svg", render_headline_card(leaderboard)),
        ("02-planner-delta.svg", render_pairings_card(leaderboard)),
        ("03-failures.svg", render_failures_card(leaderboard)),
        ("04-methodology.svg", render_methodology_card(cards)),
    ]
    paths: list[Path] = []
    for filename, svg in rendered:
        dest = out_dir / filename
        dest.write_text(svg, encoding="utf-8")
        paths.append(dest)
    return paths


def render_clip(svg_paths: list[Path], clip_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for --clip")
    rsvg = shutil.which("rsvg-convert")
    if not rsvg:
        raise RuntimeError("rsvg-convert is required to rasterize SVG cards for --clip")
    clip_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="orch-clip-") as tmp:
        tmp_dir = Path(tmp)
        for idx, svg in enumerate(svg_paths):
            png = tmp_dir / f"card-{idx:02d}.png"
            subprocess.run(
                [rsvg, "-w", str(WIDTH), "-h", str(HEIGHT), str(svg), "-o", str(png)],
                check=True,
            )
        # 4 cards x 1.25s = 5.0s silent H.264 landing clip
        subprocess.run(
            [
                ffmpeg, "-y",
                "-framerate", "0.8",
                "-i", str(tmp_dir / "card-%02d.png"),
                "-vf", "fps=30,format=yuv420p",
                "-t", "5",
                "-c:v", "libx264",
                "-movflags", "+faststart",
                "-an",
                str(clip_path),
            ],
            check=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render Wrapped-style SVG showcase cards")
    parser.add_argument("--leaderboard", required=True, help="Path to v2-leaderboard.json")
    parser.add_argument("--cards", required=True, help="Path to v2-cards.json")
    parser.add_argument("--out", required=True, help="Output directory for SVG cards")
    parser.add_argument("--clip", default=None, help="Optional 5-second H.264 MP4 output path")
    args = parser.parse_args(argv)

    leaderboard = json.loads(Path(args.leaderboard).read_text(encoding="utf-8"))
    cards = json.loads(Path(args.cards).read_text(encoding="utf-8"))
    paths = render_cards(leaderboard, cards, Path(args.out))
    for p in paths:
        print(p)
    if args.clip:
        render_clip(paths, Path(args.clip))
        print(args.clip)
    return 0


if __name__ == "__main__":
    sys.exit(main())
