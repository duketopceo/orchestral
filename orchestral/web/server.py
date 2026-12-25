"""http.server app for the web observatory.

All reads go through ``web.state`` (RunStore + run-dir files); all writes
are POST routes that delegate to ``JobRegistry``. GET never mutates.
The handler holds no state of its own — per-request work is small, so the
stdlib ThreadingHTTPServer is sufficient.

The UI is a static single-page app in ``ui/`` (hash-routed, no build step):
``GET /`` and any unknown non-API path serve ``app.html``; ``/static/*``
serves the app's assets. ``/api/*`` is the JSON surface the SPA polls.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import parse_qs, unquote, urlparse

from orchestral.storage import RunStore
from orchestral.web import catalog, render, snapshot, state

# Static SPA assets live in <repo>/ui — server.py is orchestral/web/server.py.
UI_DIR = Path(__file__).resolve().parents[2] / "ui"

_ARTIFACT_TYPES = {
    "html": "text/html; charset=utf-8",
    "htm": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "json": "application/json",
    "svg": "image/svg+xml",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}

# Static SPA assets (KTD6). Explicit so CPython without /etc/mime.types still
# serves woff2 as font/woff2 rather than application/octet-stream.
_STATIC_TYPES = {
    **_ARTIFACT_TYPES,
    "mjs": "text/javascript; charset=utf-8",
    "woff2": "font/woff2",
    "woff": "font/woff",
    "webmanifest": "application/manifest+json",
    "ico": "image/x-icon",
}
_CARD_WITHHELD = ("This card is withheld: it belongs to the holdout arm, which is never "
                  "published as a card, an image or a preview.")
_VERSION_TOKEN = "__V__"


def _asset_version() -> str:
    """Short cache-busting token for ``?v=``: newest mtime under ``ui/``."""
    try:
        newest = max(p.stat().st_mtime_ns for p in UI_DIR.rglob("*") if p.is_file())
    except (OSError, ValueError):
        return "0"
    return format(newest // 1000 & 0xFFFFFFFFFF, "x")


IDEMPOTENCY_TTL_S = 600.0


class IdempotencyCache:
    """In-memory replay cache for paid POSTs (KTD10).

    A client-generated key maps to the response of the first request that
    carried it, for ten minutes, so a retry after a dropped connection returns
    the same job instead of starting (and billing) a second one. Only
    successful results are kept: a refused or failed attempt leaves the key
    free to be retried. The lock is held while the first request runs, so two
    concurrent requests with one key also start one job.
    """

    def __init__(self, ttl: float = IDEMPOTENCY_TTL_S, clock: Any = time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._mu = threading.Lock()
        self._entries: dict[str, tuple[float, Any]] = {}

    def run(self, key: str, fn: Any, cacheable: Any = lambda value: True) -> Any:
        with self._mu:
            now = self._clock()
            self._entries = {k: v for k, v in self._entries.items() if v[0] >= now}
            hit = self._entries.get(key)
            if hit is not None:
                return hit[1]
            value = fn()
            if cacheable(value):
                self._entries[key] = (now + self._ttl, value)
            return value


class Observatory:
    """Bundles the server's dependencies so the handler stays thin."""

    def __init__(self, runs_dir: Path, tasks_dir: Path, models_dir: Path,
                 allow_agent_exec: bool = False):
        self.store = RunStore(runs_dir)
        self.registry = state.JobRegistry(
            runs_dir, tasks_dir, models_dir, self.store,
            allow_agent_exec=allow_agent_exec,
        )
        self.idempotency = IdempotencyCache()
        self.tasks_dir = Path(tasks_dir)
        self.models_dir = Path(models_dir)
        self.groups_file = Path(tasks_dir).parent / "groups.yaml"

    def run_dir(self, run_id: str) -> Path | None:
        meta = self.store.get_run(run_id)
        if meta is None:
            return None
        return state.resolve_run_dir(self.store, meta)


def published_observatory(obs: Observatory) -> Observatory:
    """The same observatory reading the published view of its store: holdout
    runs are not listed, so no aggregate, card or screenshot taken from it can
    carry one. Captures are always taken from this view."""
    import copy
    pub = copy.copy(obs)
    pub.store = cast(RunStore, snapshot.PublishedStore(obs.store))
    return pub


def _provider_ready(slug: str) -> bool:
    """True when the slug's provider is configured and its API-key env var is
    set — lets POST /api/thread degrade to templates instead of 500ing."""
    from orchestral.config import ModelConfig
    from orchestral.providers import provider_key

    _, base_url, env = provider_key(ModelConfig(
        slug=slug, name=slug, role="writer",
        input_price_per_mtok=0.0, output_price_per_mtok=0.0,
    ))
    return bool(base_url and env and os.environ.get(env))


def _internal_error(exc: BaseException) -> str:
    """One readable line for an unexpected server error — never a traceback.

    The exception text is kept (truncated) because it is usually the only
    clue, but it is framed so the UI never shows a bare ``'key'`` or repr.
    """
    logging.getLogger(__name__).exception("observatory request failed")
    kind = type(exc).__name__
    return (f"The observatory server hit an unexpected error ({kind}). "
            "Check the server terminal for details.")


def _safe_member(name: str) -> str | None:
    """Reject zip members that would escape the archive (../, absolute)."""
    normalized = name.replace("\\", "/")
    if (
        not name
        or "\x00" in name
        or normalized.startswith("/")
        or ".." in Path(normalized).parts
    ):
        return None
    return name


def make_handler(obs: Observatory) -> type[BaseHTTPRequestHandler]:
    capture_server: dict[str, ThreadingHTTPServer] = {}
    capture_lock = threading.Lock()

    def capture_port() -> int:
        """Port of a private loopback server over the published store. Every
        screenshot is taken from it, never from the local, holdout-bearing view."""
        with capture_lock:
            if "srv" not in capture_server:
                srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(published_observatory(obs)))
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                capture_server["srv"] = srv
            return capture_server["srv"].server_port


    class Handler(BaseHTTPRequestHandler):
        server_version = "orchestral-observatory"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass  # quiet by default; the observatory's own logs live in runs/

        # -- helpers ------------------------------------------------------

        def _send(self, body: str | bytes, status: int = 200,
                  content_type: str = "text/html; charset=utf-8",
                  headers: dict[str, str] | None = None) -> None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, payload: Any, status: int = 200) -> None:
            self._send(json.dumps(payload, default=str), status, "application/json")

        def _redirect(self, location: str) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.end_headers()

        def _not_found(self, what: str) -> None:
            if what.startswith("/api/"):
                self._json({"error": f"not found: {what}"}, 404)
            else:
                self._send(render.render_not_found(what), 404)

        def _spa(self) -> None:
            """The single-page app shell — hash routing means every page
            path lands here and the client decides what to render."""
            app = UI_DIR / "app.html"
            if app.exists():
                html = app.read_text(encoding="utf-8").replace(_VERSION_TOKEN, _asset_version())
                self._send(html.encode("utf-8"))
            else:
                self._send(render.render_server_error("ui/app.html is missing"), 500)

        def _static(self, path: str) -> None:
            name = path.removeprefix("/static/")
            if ".." in Path(name).parts or name.startswith("/"):
                return self._not_found(path)
            f = UI_DIR / name
            if not f.is_file():
                return self._not_found(path)
            ext = f.suffix.lstrip(".").lower()
            ctype = (_STATIC_TYPES.get(ext) or mimetypes.guess_type(name)[0]
                     or "application/octet-stream")
            self._send(f.read_bytes(), 200, ctype)

        # -- GET ----------------------------------------------------------

        def do_GET(self) -> None:
            url = urlparse(self.path)
            path, qs = url.path, parse_qs(url.query)
            try:
                self._route_get(path, qs)
            except Exception as exc:  # never leak a stacktrace to the browser
                if path.startswith("/api/"):
                    self._json({"error": _internal_error(exc)}, 500)
                else:
                    self._send(render.render_server_error(_internal_error(exc)), 500)

        def _route_get(self, path: str, qs: dict[str, list[str]]) -> None:
            if path.startswith("/api/"):
                self._api_get(path, qs)
            elif path.startswith("/static/"):
                self._static(path)
            elif path == "/":
                self._spa()
            elif path == "/favicon.ico":
                # Browsers request /favicon.ico regardless of <link rel=icon>;
                # answer with the real 16/32/48 ICO (ui/favicon.ico).
                self._static("/static/favicon.ico")
            elif path in (
                "/runs", "/leaderboard", "/compare", "/new",
                "/experiment", "/cards", "/card", "/models", "/pricing", "/about",
            ):
                # legacy bookmarks → hash equivalents (hash isn't sent to
                # the server, so the SPA itself must own the target path)
                self._redirect(f"/#{path}")
            elif path.startswith("/run/"):
                parts = path.strip("/").split("/")
                if len(parts) >= 2 and obs.store.get_run(parts[1]) is not None:
                    self._redirect(f"/#/run/{parts[1]}")
                else:
                    self._not_found(path)
            else:
                self._not_found(path)

        @staticmethod
        def _q1(qs: dict[str, list[str]], key: str, default: str | None = None) -> str | None:
            vals = qs.get(key)
            return vals[0] if vals else default

        def _api_get(self, path: str, qs: dict[str, list[str]]) -> None:
            if path == "/api/meta":
                self._json(state.meta_payload())
            elif path == "/api/overview":
                self._json(state.overview_payload(
                    obs.store, obs.registry, tasks_dir=obs.tasks_dir,
                    groups_file=obs.groups_file))
            elif path == "/api/runs":
                self._json(state.runs_payload(
                    obs.store,
                    group=self._q1(qs, "group"),
                    task=self._q1(qs, "task"),
                    status=self._q1(qs, "status"),
                    q=self._q1(qs, "q", "") or "",
                    tasks_dir=obs.tasks_dir,
                    pairing=self._q1(qs, "pairing"),
                    judge=self._q1(qs, "judge"),
                    outcome=self._q1(qs, "outcome"),
                    type=self._q1(qs, "type"),
                    difficulty=self._q1(qs, "difficulty"),
                    sort=self._q1(qs, "sort"),
                    direction=self._q1(qs, "dir"),
                    groups_file=obs.groups_file,
                ))
            elif path == "/api/groups":
                published = (self._q1(qs, "published", "") or "") == "1"
                self._json(state.groups_payload(
                    cast(RunStore, snapshot.PublishedStore(obs.store)) if published else obs.store,
                    obs.groups_file))
            elif path == "/api/matrix":
                self._json(state.task_matrix_payload(obs.store, obs.tasks_dir))
            elif path == "/api/compare":
                a, b = self._q1(qs, "a", "") or "", self._q1(qs, "b", "") or ""
                if not a or not b:
                    return self._json({"error": "compare needs ?a=<group>&b=<group>"}, 400)
                self._json(state.compare_payload(obs.store, a, b))
            elif path == "/api/experiment":
                # ?matrix=<name> resolves to experiments/<name>.yaml —
                # id-shaped names only, so the param can't wander the fs
                name = self._q1(qs, "matrix", "jev-ab") or "jev-ab"
                if not re.fullmatch(r"[A-Za-z0-9._-]+", name) or ".." in name:
                    return self._json({"error": "matrix must be a spec name under experiments/"}, 400)
                payload = state.experiment_payload(
                    obs.store, obs.tasks_dir.parent / "experiments" / f"{name}.yaml",
                    tasks_dir=obs.tasks_dir)
                if payload is None:
                    return self._json({"error": f"no experiment matrix '{name}'"}, 404)
                self._json(payload)
            elif path == "/api/experiments":
                self._json(state.experiments_list(
                    obs.store, obs.tasks_dir.parent / "experiments", tasks_dir=obs.tasks_dir))
            elif path == "/api/flags":
                self._json(obs.store.annotations())
            elif path == "/api/cards":
                flagged = (self._q1(qs, "flagged", "0") or "0").lower() in {"1", "true", "yes"}
                self._json(state.card_catalog_payload(
                    snapshot.PublishedStore(obs.store),  # type: ignore[arg-type]
                    tasks_dir=obs.tasks_dir,
                    groups_file=obs.groups_file,
                    group=self._q1(qs, "group"),
                    scope=self._q1(qs, "scope", "all") or "all",
                    lens=self._q1(qs, "lens", "overall") or "overall",
                    flagged=flagged,
                ))
            elif path == "/api/card":
                kind = self._q1(qs, "kind", "group") or "group"
                target = self._q1(qs, "target", "") or ""
                if kind == "run" and snapshot.withheld_run(obs.store, target):
                    return self._json({"error": _CARD_WITHHELD}, 404)
                payload = state.card_payload(
                    cast(RunStore, snapshot.PublishedStore(obs.store)), kind, target,
                    group=self._q1(qs, "group"), tasks_dir=obs.tasks_dir,
                    groups_file=obs.groups_file,
                    lens=self._q1(qs, "lens", "overall") or "overall",
                )
                if payload is None:
                    return self._json({"error": f"no {kind} '{target}'"}, 404)
                self._json(payload)
            elif path == "/api/pairings":
                self._json(state.pairings_payload(
                    obs.store, tasks_dir=obs.tasks_dir,
                    group=self._q1(qs, "group"),
                ))
            elif path == "/api/leaderboard":
                self._json(state.leaderboard_rows(obs.store, self._q1(qs, "sort", "cost_per_pass") or "cost_per_pass"))
            elif path == "/api/shot.png":
                self._shot_png(qs)
            elif path == "/api/tasks":
                self._json(state.task_choices(obs.tasks_dir))
            elif path == "/api/task-picker":
                self._json(state.task_picker_payload(obs.store, obs.tasks_dir))
            elif path == "/api/models":
                self._json(state.model_choices(obs.models_dir, self._q1(qs, "role")))
            elif path == "/api/estimate":
                self._json(state.launch_estimate(obs.store, obs.models_dir, {
                    "task": self._q1(qs, "task"),
                    "orchestrator": self._q1(qs, "orchestrator"),
                    "worker": self._q1(qs, "worker"),
                    "judge": self._q1(qs, "judge"),
                    "replicates": self._q1(qs, "replicates"),
                    "dry_run": self._q1(qs, "dry_run") == "1",
                }))
            elif path == "/api/thread-estimate":
                model = (self._q1(qs, "model", "") or "").strip()
                self._json(state.thread_estimate(
                    obs.models_dir, model, provider_ready=bool(model) and _provider_ready(model),
                    store=obs.store))
            elif path == "/api/models-catalog":
                self._json(catalog.models_catalog_payload(obs.store, obs.models_dir))
            elif path.startswith("/api/run/"):
                self._api_run(path, qs)
            else:
                self._json({"error": f"not found: {path}"}, 404)

        def _shot_png(self, qs: dict[str, list[str]]) -> None:
            """PNG of an SPA view, taken by playwright from the live page this
            same server is hosting. Cards load in capture mode (``capture=1``)
            and capture just the ``.xcard`` node at its fixed 1200x675 size,
            2x; other routes capture the settled ``#view``.
            """
            route = self._q1(qs, "route", "/") or "/"
            if not route.startswith("/") or route.startswith("//"):
                return self._json({"error": "route must be an app path like /card?kind=..."}, 400)
            is_card = route.startswith("/card")
            if not self._route_publishable(route):
                return self._json({"error": _CARD_WITHHELD, "code": "withheld"}, 404)
            from orchestral import shots
            try:
                port = capture_port()
                if is_card:
                    sep = "&" if "?" in route else "?"
                    png = shots.optimize_png(shots.capture_page(
                        f"http://127.0.0.1:{port}/#{route}{sep}capture=1",
                        element=".xcard", scale=shots.CARD_SCALE,
                        width=shots.CARD_VIEWPORT[0], height=shots.CARD_VIEWPORT[1]))
                else:
                    png = shots.capture_page(f"http://127.0.0.1:{port}/#{route}", element=None)
            except shots.ScreenshotUnavailable as exc:
                return self._json({
                    "error": str(exc), "code": exc.code,
                    "install": shots.INSTALL_COMMAND.get(exc.code, "")}, 503)
            except shots.CaptureError as exc:
                return self._json(
                    {"error": str(exc), "code": exc.code}, 504 if exc.code == "timeout" else 502)
            name = shots.shot_name(route)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(png)))
            self.end_headers()
            self.wfile.write(png)

        def _route_publishable(self, route: str) -> bool:
            """A route is capturable only when the published view of the store
            can build it: holdout runs, and groups or pairings made only of
            them, are withheld before any browser starts."""
            path = route.partition("?")[0]
            if path.startswith("/run/"):
                return not snapshot.withheld_run(obs.store, unquote(path.split("/")[2]))
            if not path.startswith("/card"):
                return True
            params = parse_qs(route.partition("?")[2])
            kind = (params.get("kind") or ["group"])[0]
            target = (params.get("target") or [""])[0]
            if kind == "run" and snapshot.withheld_run(obs.store, target):
                return False
            return state.card_payload(
                cast(RunStore, snapshot.PublishedStore(obs.store)), kind, target,
                group=(params.get("group") or [""])[0] or None, tasks_dir=obs.tasks_dir,
                groups_file=obs.groups_file,
            ) is not None

        def _api_run(self, path: str, qs: dict[str, list[str]]) -> None:
            parts = path.strip("/").split("/")  # api/run/<id>[/<sub>[/<member>]]
            if len(parts) < 3:
                return self._json({"error": f"not found: {path}"}, 404)
            run_id = parts[2]
            run_dir = obs.run_dir(run_id)
            if run_dir is None:
                return self._json({"error": f"unknown run {run_id}"}, 404)
            meta = obs.store.get_run(run_id)

            if len(parts) == 3:
                payload = state.run_detail_payload(
                    obs.store, run_id,
                    tasks_dir=obs.tasks_dir, groups_file=obs.groups_file,
                    registry=obs.registry,
                )
                if payload is None:
                    return self._json({"error": f"unknown run {run_id}"}, 404)
                payload["cancellable"] = payload["liveness"]["cancellable"]
                return self._json(payload)
            if parts[3] == "live":
                try:
                    after = int((qs.get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                payload = state.live_payload(
                    run_dir, after, started_at=meta.started_at if meta else None, meta=meta,
                )
                job = obs.registry.job_for_run(run_id)
                payload["cancellable"] = bool(job and job.active)
                return self._json(payload)
            if parts[3] == "evidence" and len(parts) == 4:
                try:
                    max_bytes = int((qs.get("max_bytes") or ["6000"])[0])
                except ValueError:
                    max_bytes = 6000
                try:
                    max_lines = int((qs.get("max_lines") or ["80"])[0])
                except ValueError:
                    max_lines = 80
                payload = state.run_evidence_payload(
                    obs.store, run_id, max_bytes=max_bytes, max_lines=max_lines,
                )
                if payload is None:
                    return self._json({"error": f"unknown run {run_id}"}, 404)
                return self._json(payload)
            if parts[3] == "artifact":
                member = unquote("/".join(parts[4:])) if len(parts) > 4 else None
                return self._artifact(run_dir, member)
            self._json({"error": f"not found: {path}"}, 404)

        # Model-authored HTML/JS must never execute in the observatory
        # origin — CSP sandbox applies whether the artifact is iframed or
        # navigated to directly.
        _ARTIFACT_HEADERS: ClassVar[dict[str, str]] = {
            "Content-Security-Policy": "sandbox allow-scripts",
            "X-Content-Type-Options": "nosniff",
        }

        def _artifact(self, run_dir: Path, member: str | None) -> None:
            """Serve artifact bytes. Top-level file by extension; a member
            path reads that file out of artifact.zip. Model output is treated
            as display content — the SPA sandboxes it in an iframe."""
            artifacts = sorted(run_dir.glob("artifact.*"))
            if not artifacts:
                return self._expanded_member(run_dir, member)
            p = artifacts[0]
            if member is not None:
                safe = _safe_member(member)
                if safe is None or p.suffix != ".zip":
                    return self._json({"error": "bad member"}, 400)
                try:
                    with zipfile.ZipFile(p) as zf:
                        body = zf.read(safe)
                except (KeyError, zipfile.BadZipFile):
                    return self._json({"error": f"no member {safe}"}, 404)
                ctype = _ARTIFACT_TYPES.get(safe.rsplit(".", 1)[-1].lower(), "text/plain; charset=utf-8")
                return self._send(body, 200, ctype, headers=self._ARTIFACT_HEADERS)
            ctype = _ARTIFACT_TYPES.get(p.suffix.lstrip(".").lower(), "application/octet-stream")
            self._send(p.read_bytes(), 200, ctype, headers=self._ARTIFACT_HEADERS)

        def _expanded_member(self, run_dir: Path, member: str | None) -> None:
            """Serve one file of a scrubbed run's `artifact/` directory."""
            if member is None:
                return self._json({"error": "no artifact"}, 404)
            safe = _safe_member(member)
            if safe is None:
                return self._json({"error": "bad member"}, 400)
            if safe not in {name for name, _ in state._artifact_dir_members(run_dir)}:
                return self._json({"error": f"no member {safe}"}, 404)
            ctype = _ARTIFACT_TYPES.get(safe.rsplit(".", 1)[-1].lower(), "text/plain; charset=utf-8")
            self._send((run_dir / "artifact" / safe).read_bytes(), 200, ctype,
                       headers=self._ARTIFACT_HEADERS)

        # -- POST ---------------------------------------------------------

        _LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

        def _same_origin(self) -> bool:
            """CSRF guard for the unauthenticated POST surface.

            A cross-site form post carries the attacker's Origin — require a
            local Host (a foreign Host smells like DNS rebinding) and, when
            Origin is present, a local origin on this server's port. A
            missing Origin means a non-browser client, which can't be driven
            cross-origin by a page the user visits.
            """
            host = self.headers.get("Host")
            if not host or host.split(":", 1)[0].lower() not in self._LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            o = urlparse(origin)
            if o.scheme not in ("http", "https") or (o.hostname or "").lower() not in self._LOCAL_HOSTS:
                return False
            port = o.port or (443 if o.scheme == "https" else 80)
            return port == cast(ThreadingHTTPServer, self.server).server_port

        def do_POST(self) -> None:
            url = urlparse(self.path)
            try:
                if not self._same_origin():
                    return self._json({"error": "cross-origin POST rejected"}, 403)
                self._route_post(url.path)
            except Exception as exc:
                self._json({"error": _internal_error(exc)}, 500)

        def _form(self) -> dict[str, str]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 64 * 1024))  # forms are small; cap hard
            return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace")).items()}

        def _route_post(self, path: str) -> None:
            parts = path.strip("/").split("/")
            if path in ("/run", "/api/run"):
                return self._post_run(json_out=path.startswith("/api/"))
            if len(parts) == 3 and parts[2] == "cancel" and parts[0] == "run":
                obs.registry.cancel_run(parts[1])
                return self._redirect(f"/#/run/{parts[1]}")
            if len(parts) == 4 and parts[3] == "cancel" and parts[0] == "api" and parts[1] == "run":
                run_id = parts[2]
                if obs.registry.job_for_run(run_id) is None:
                    if obs.store.get_run(run_id) is None:
                        return self._json({"error": f"unknown run {run_id}", "cancelled": False}, 404)
                    return self._json({
                        "error": (f"Run {run_id} was not started by this server, possibly by another "
                                  "process, so it cannot be cancelled here. Stop it where it was "
                                  "started, or abandon it if it has stalled."),
                        "cancelled": False,
                    }, 409)
                return self._json({"cancelled": obs.registry.cancel_run(run_id)})
            if len(parts) == 4 and parts[3] == "abandon" and parts[0] == "api" and parts[1] == "run":
                try:
                    return self._json(state.abandon_run(obs.store, obs.registry, parts[2]))
                except state.LivenessRefusal as exc:
                    return self._json({"error": str(exc), "abandoned": False}, exc.status)
            if path == "/api/flag":
                form = self._form()
                try:
                    return self._json(obs.store.set_annotation(
                        form.get("kind", ""), form.get("target", ""),
                        form.get("flag", ""), form.get("note", ""),
                    ))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
            if path == "/api/thread":
                return self._post_thread()
            self._json({"error": f"not found: {path}"}, 404)

        def _post_thread(self) -> None:
            """Draft X follow-up posts for a card. Uses the writer model when
            configured; falls back to honest templates so the button never
            dead-ends on a missing key."""
            from orchestral.config import ModelConfig
            from orchestral.judge import draft_thread
            from orchestral.providers import provider_for

            form = self._form()
            kind = form.get("kind", "group")
            target = form.get("target", "")
            card = state.card_payload(
                obs.store, kind, target,
                group=form.get("group") or None, tasks_dir=obs.tasks_dir,
                groups_file=obs.groups_file,
                lens=form.get("lens") or "overall",
            )
            if card is None:
                return self._json({"error": f"no {kind} '{target}'"}, 404)
            # A card whose judge axis is missing because report.json could not
            # be read must not reach a public post: "nothing judged yet" on a
            # cohort that was judged is a false claim about real work.
            unreadable = int(card.get("judge_reports_unreadable") or 0)
            if card.get("judge_state") == "unreadable":
                unreadable = max(unreadable, 1)
            if unreadable:
                return self._json({
                    "error": (f"{unreadable} judge report(s) could not be read, so this card's "
                              "judge numbers are incomplete and it is not publishable"),
                    "judge_reports_unreadable": unreadable,
                    "recoverable": "restore or re-run the affected run(s), then draft again",
                }, 409)
            try:
                n = max(1, min(4, int(form.get("n", "3"))))
            except ValueError:
                n = 3
            card["thread"] = state.thread_context(
                obs.store, kind, target,
                group=form.get("group") or None,
                lens=form.get("lens") or "overall",
                groups_file=obs.groups_file,
            )
            writer = (form.get("model") or "").strip()
            if writer and _provider_ready(writer) and form.get("confirm_spend") != "1":
                # A configured writer is a paid call: the client must show the
                # estimate and send confirm_spend=1 after an explicit confirm.
                return self._json({
                    "error": (f"Writing with {writer} is a paid API call. "
                              "Confirm the estimated cost to continue."),
                    "needs_confirm": True,
                    "estimate": state.thread_estimate(obs.models_dir, writer, provider_ready=True,
                                                      store=obs.store),
                }, 409)

            def draft() -> dict[str, Any]:
                client = model = None
                if writer and _provider_ready(writer):
                    model = ModelConfig(slug=writer, name=writer, role="writer",
                                        input_price_per_mtok=0.0, output_price_per_mtok=0.0)
                    client = provider_for(model)
                try:
                    return draft_thread(card=card, client=client, model=model, n=n)
                finally:
                    if client is not None:
                        client.close()

            key = (form.get("idempotency_key") or "").strip()[:128]
            out = obs.idempotency.run(f"thread:{key}", draft) if key and writer else draft()
            return self._json(out)

        def _post_run(self, json_out: bool) -> None:
            form = self._form()
            # confirm_spend and idempotency_key are transport fields, not
            # launch fields — the TUI/web LAUNCH_FIELDS parity contract stays
            # untouched.
            confirmed = form.pop("confirm_spend", "") == "1"
            key = (form.pop("idempotency_key", "") or "").strip()[:128]
            spec = {
                "task": form.get("task", ""),
                "orchestrator": form.get("orchestrator", ""),
                "worker": form.get("worker", ""),
                "judge": form.get("judge") or None,
                "replicates": form.get("replicates") or "1",
                "seed": form.get("seed") or None,
                "dry_run": form.get("dry_run") == "1",
            }
            unknown = set(form) - state.LAUNCH_FIELDS
            if unknown:
                return self._json({"error": f"unknown fields: {sorted(unknown)}"}, 400)
            if not spec["dry_run"] and not confirmed:
                # Paid launches need an explicit confirm after the estimate
                # is shown; a bare POST (or a stale form) cannot spend. A
                # key never stands in for the confirm.
                return self._json({
                    "error": ("This is a paid run (dry run is off). "
                              "Confirm the estimated cost to launch it."),
                    "needs_confirm": True,
                    "estimate": state.launch_estimate(obs.store, obs.models_dir, spec),
                }, 409)

            def launch() -> tuple[int, dict[str, Any]]:
                try:
                    job = obs.registry.launch(spec)
                except ValueError as exc:
                    return 400, {"error": f"The run could not start: {exc}"}
                # The run dir exists once on_run_created fires; poll briefly so
                # the response can point at the live view instead of nothing.
                run_id = self._wait_run_id(job)
                if run_id is None and job.status == state.JobStatus.FAILED:
                    reason = job.detail or "setup failed before a run was created"
                    return 422, {"error": f"The run could not start: {reason}"}
                return 200, {"run_id": run_id, "label": job.label, "status": str(job.status)}

            status, body = (obs.idempotency.run(f"run:{key}", launch, lambda r: r[0] < 400)
                            if key else launch())
            if status >= 400 or json_out:
                self._json(body, status)
            else:
                run_id = body.get("run_id")
                self._redirect(f"/#/run/{run_id}" if run_id else "/")

        @staticmethod
        def _wait_run_id(job: state.Job, timeout: float = 5.0) -> str | None:
            """Brief wait for on_run_created so the response can name a run."""
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if job.run_ids:
                    return job.run_ids[-1]
                if not job.active:
                    return None  # setup failed or cancelled before a run existed
                time.sleep(0.05)
            return None

    return Handler


def serve(runs_dir: Path, tasks_dir: Path, models_dir: Path, port: int,
          allow_agent_exec: bool = False) -> None:
    obs = Observatory(Path(runs_dir), Path(tasks_dir), Path(models_dir),
                      allow_agent_exec=allow_agent_exec)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(obs))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
