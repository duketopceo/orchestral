"""Interactive TUI for orchestral runs (textual).

Optional extra: `pip install -e '.[tui]'` — the base stack stays
pyyaml/httpx/rich. `run_tui` keeps the old signature and adds
tasks_dir/models_dir so the launch modal can enumerate them.
"""

from __future__ import annotations

from pathlib import Path

from orchestral.extras import install_hint


def run_tui(
    runs_dir: str | Path = "runs",
    tasks_dir: str | Path = "tasks",
    models_dir: str | Path = "models",
    reports_dir: str | Path = "reports",
    refresh: bool = False,
    allow_agent_exec: bool = False,
) -> None:
    try:
        from orchestral.tui.app import OrchestralApp
    except ImportError:
        raise SystemExit(
            f"The TUI needs textual. Install with: {install_hint('tui')}"
        ) from None
    app = OrchestralApp(
        runs_dir=Path(runs_dir),
        tasks_dir=Path(tasks_dir),
        models_dir=Path(models_dir),
        reports_dir=Path(reports_dir),
        allow_agent_exec=allow_agent_exec,
    )
    app.run()
