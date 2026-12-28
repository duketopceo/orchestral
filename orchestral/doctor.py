"""`harness.py doctor` — preflight diagnostics for the isolated code runtime.

Verifies the self-hosted E2B-compatible contract end to end before a paid
run: env vars present, SDK installed and wire-compatible, api.<domain>
resolves, TLS trusts the endpoint cert, the template exists, and a real
sandbox can be created, exec'd, and destroyed. The probe drives a trivial
suite through ``cubeexec.run_unittest_suite`` itself, so it exercises the
actual adapter path (file writes, nonce runner, result payload, teardown)
rather than a look-alike.

Exit code is 0 only when every required check passes. The guest-egress probe
is tri-state (closed, open, unknown) and required when the isolated runtime is
configured: CubeSandbox ignores ``allow_internet_access``, so only curl
refusals from inside a sandbox prove egress is denied. Two probes run, one by
hostname and one to a literal IP; closed needs the IP probe refused (exit 7 or
28) and the hostname probe refused or unresolved (exit 6, 7 or 28), because a
sandbox with no DNS can still reach IP literals. Either probe getting an answer
is open. Open and unknown both fail. The verdict is cached under the runs dir so ``harness.py`` can refuse
oracle-bearing runs without booting a sandbox per run.

The OpenRouter key check reads the key from ``OPENROUTER_API_KEY`` and prints
only the remaining credit and cap, never the key.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import socket
import ssl
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from orchestral.codeexec import CODE_RUNTIME_ENV, ISOLATED_CODE_RUNTIME
from orchestral.cubeexec import (
    E2B_TEMPLATE_ENV,
    _load_sdk,
    _sdk_call,
    run_unittest_suite,
)
from orchestral.openrouter import DEFAULT_BASE_URL

OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"
EGRESS_CACHE_NAME = "doctor-egress.json"
EGRESS_CACHE_MAX_AGE_SECONDS = 3600.0
# curl exits that mean the outbound attempt got no answer. For the hostname
# probe: 6 could not resolve, 7 connection refused, 28 timed out. For the
# literal-IP probe 6 proves nothing (no resolution is involved), so only 7 and
# 28 count. 127 (no curl) and anything else cannot prove the egress is closed.
_CURL_HOST_CLOSED_EXITS = frozenset({6, 7, 28})
_CURL_IP_CLOSED_EXITS = frozenset({7, 28})
_PROBE_HOST_URL = "https://pypi.org"
# A public anycast address: a sandbox without DNS can still reach IP literals,
# so a resolver failure alone must not read as a closed egress.
_PROBE_IP_URL = "https://1.1.1.1"
# Test seam: an httpx transport for the key check.
_KEY_TRANSPORT: httpx.BaseTransport | None = None

_PROBE_TIMEOUT = 90.0
# Hosted E2B's default domain; any other domain is a self-hosted deployment
# and (as of CubeSandbox) serves only the v1 REST surface.
_HOSTED_DOMAIN = "e2b.dev"
_REPO_URL = "git+https://github.com/duketopceo/orchestral"


@dataclass
class _Check:
    name: str
    ok: bool
    detail: str = ""
    required: bool = True


@dataclass
class _Result:
    checks: list[_Check] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "", required: bool = True) -> None:
        self.checks.append(_Check(name, ok, detail, required))

    @property
    def failed(self) -> list[_Check]:
        return [c for c in self.checks if c.required and not c.ok]


def _runtime_isolated() -> bool:
    """Same normalisation as the harness gate and codeexec: trim and lowercase."""
    return os.environ.get(CODE_RUNTIME_ENV, "").strip().lower() == ISOLATED_CODE_RUNTIME


def _env_checks(result: _Result) -> dict[str, str]:
    runtime = os.environ.get(CODE_RUNTIME_ENV, "")
    result.add(
        CODE_RUNTIME_ENV,
        _runtime_isolated(),
        runtime or "unset — set to 'isolated' to enable the runtime",
    )
    domain = os.environ.get("E2B_DOMAIN", "")
    key = os.environ.get("E2B_API_KEY", "")
    template = os.environ.get(E2B_TEMPLATE_ENV, "")
    cert = os.environ.get("SSL_CERT_FILE", "")
    result.add("E2B_DOMAIN", bool(domain), domain or "unset")
    result.add("E2B_API_KEY", bool(key), "set" if key else "unset")
    result.add(
        E2B_TEMPLATE_ENV,
        bool(template),
        template or "unset (adapter default is code-interpreter)",
        required=False,
    )
    # certifi ignores the OS trust store — a self-signed domain needs the var
    self_hosted = bool(domain) and domain != _HOSTED_DOMAIN
    result.add(
        "SSL_CERT_FILE",
        bool(cert) or not self_hosted,
        cert or ("unset — required when <domain> uses a local CA" if self_hosted else "unset"),
        required=self_hosted,
    )
    return {"domain": domain, "key": key, "template": template or "code-interpreter"}


def _install_hint(extra: str) -> str:
    """Install command for an SDK extra, from a clone and without one."""
    return (
        f"pip install -e '.[{extra}]' from the repository root, or "
        f"pip install 'orchestral[{extra}] @ {_REPO_URL}'"
    )


def _sdk_check(result: _Result, domain: str) -> tuple[Any, Any, Any] | None:
    loaded = _load_sdk()
    if loaded is None:
        extra = "e2b" if domain == _HOSTED_DOMAIN else "cube"
        target = "hosted E2B" if extra == "e2b" else "CubeSandbox"
        result.add("e2b SDK", False, f"not installed, for {target}: {_install_hint(extra)}")
        return None
    if isinstance(loaded, str):
        result.add("e2b SDK", False, loaded)
        return None
    try:
        version = importlib.metadata.version("e2b")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    self_hosted = bool(domain) and domain != _HOSTED_DOMAIN
    major = int(version.split(".", 1)[0]) if version[:1].isdigit() else 0
    if self_hosted and major >= 2:
        result.add(
            "e2b SDK",
            False,
            f"v{version} — CubeSandbox serves only the v1 REST surface; {_install_hint('cube')}",
        )
        return None
    result.add("e2b SDK", True, f"v{version}")
    return loaded


def _dns_check(result: _Result, domain: str) -> None:
    if not domain:
        result.add("api.<domain> DNS", False, "skipped — E2B_DOMAIN unset")
        return
    host = f"api.{domain}"
    try:
        addr = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        result.add("api.<domain> DNS", True, f"{host} -> {addr[0][4][0]}")
    except OSError as exc:
        result.add("api.<domain> DNS", False, f"{host}: {exc}")


def _tls_check(result: _Result, domain: str) -> None:
    if not domain:
        result.add("api.<domain> TLS", False, "skipped — E2B_DOMAIN unset")
        return
    host = f"api.{domain}"
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=5) as sock, ctx.wrap_socket(
            sock, server_hostname=host
        ):
            result.add("api.<domain> TLS", True, f"handshake verified ({host})")
    except Exception as exc:
        result.add("api.<domain> TLS", False, f"{host}: {type(exc).__name__}: {exc}")


def _probe_check(result: _Result) -> None:
    """Real create/exec/destroy through the adapter — verdict comes back via
    the nonce result file, teardown is the adapter's own finally path."""
    report = run_unittest_suite(
        {"probe_app.py": "def add(a, b):\n    return a + b\n"},
        (
            "import unittest\n"
            "from probe_app import add\n"
            "class _T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1, 2), 3)\n"
        ),
        timeout_seconds=_PROBE_TIMEOUT,
    )
    if report["executed"] and report["ok"]:
        result.add(
            "sandbox probe",
            True,
            f"created+exec'd+destroyed via {report['sandbox_image']} "
            f"({report['tests_run']} test, cleanup={report['sandbox_cleanup']})",
        )
    else:
        result.add(
            "sandbox probe",
            False,
            report.get("error") or report.get("output_tail", "")[:200] or "see report",
        )


def _curl_probe(
    sb: Any, url: str, command_exit: Any
) -> tuple[str, int | str]:
    """Run one curl from inside the sandbox. Returns ("ok", http_code) when
    curl exited 0, ("exit", code) for a non-zero curl exit, or ("error", msg)
    when the command could not be run at all."""
    try:
        proc = _sdk_call(
            sb.commands.run,
            f"curl -sS -o /dev/null -w '%{{http_code}}' --max-time 5 {url}",
            timeout=15.0,
        )
    except command_exit as exc:
        return "exit", getattr(exc, "exit_code", None) or 0
    except Exception as exc:
        return "error", f"{type(exc).__name__}: {str(exc)[:120]}"
    return "ok", str(getattr(proc, "stdout", "")).strip()


def _classify_probes(
    host: tuple[str, int | str], ip: tuple[str, int | str]
) -> tuple[str, str]:
    """Combine the hostname and literal-IP probes into (state, detail).

    Open when either probe got an answer. Closed only when the hostname probe
    failed with 6, 7 or 28 AND the IP probe was refused or timed out (7 or 28):
    a resolver failure alone does not prove outbound TCP is denied. Anything
    else is unknown."""
    for label, (kind, value) in (("pypi.org", host), ("1.1.1.1", ip)):
        if kind == "ok":
            return "open", (
                f"OPEN, {label} returned HTTP {value} "
                "(allow_internet_access is not enforced by this endpoint; "
                "deny egress at the deployment level for oracle-bearing tasks)"
            )
    for kind, value in (host, ip):
        if kind == "error":
            return "unknown", f"unknown, probe failed: {value}"
    host_code, ip_code = host[1], ip[1]
    if host_code in _CURL_HOST_CLOSED_EXITS and ip_code in _CURL_IP_CLOSED_EXITS:
        return "closed", (
            f"closed (curl exit {host_code} by name, {ip_code} by IP: "
            "outbound attempts refused)"
        )
    return "unknown", (
        f"unknown, curl exited {host_code} by name and {ip_code} by IP "
        "(127 means curl is missing in the template; a name-resolution failure "
        "only counts once the IP probe is also refused or times out)"
    )


def _probe_egress(loaded: tuple[Any, Any, Any], template: str) -> tuple[str, str]:
    """Attempt outbound HTTPS from inside a sandbox, by hostname and by a
    literal IP. Returns (state, detail) with state "closed", "open" or
    "unknown". The sandbox is created with the adapter's own
    ``allow_internet_access=False`` so the verdict describes the sandbox real
    runs get (hosted E2B honors the flag; older CubeAPI installs ignore it). Only curl
    refusals on both probes count as closed; a create failure, a missing curl
    or any other exit cannot tell, so it is unknown."""
    sandbox_cls, _timeout_exc, command_exit = loaded
    sb = None
    try:
        entry = getattr(sandbox_cls, "create", None)
        kwargs: dict[str, Any] = {
            "template": template,
            "timeout": int(_PROBE_TIMEOUT),
            "allow_internet_access": False,
        }
        try:
            sb = entry(**kwargs) if callable(entry) else sandbox_cls(**kwargs)
        except Exception as exc:
            return "unknown", f"unknown, sandbox create failed: {type(exc).__name__}: {str(exc)[:120]}"
        host = _curl_probe(sb, _PROBE_HOST_URL, command_exit)
        ip = _curl_probe(sb, _PROBE_IP_URL, command_exit)
        return _classify_probes(host, ip)
    finally:
        if sb is not None:
            # diagnostic only, the sandbox timeout bounds the orphan
            with contextlib.suppress(Exception):
                _sdk_call(sb.kill, timeout=10.0, positional_tail=(10.0,))


def _egress_check(
    result: _Result,
    loaded: tuple[Any, Any, Any],
    template: str,
    required: bool = True,
) -> str:
    """Run the tri-state egress probe, record it, and return the state."""
    state, detail = _probe_egress(loaded, template)
    result.add("guest egress", state == "closed", detail, required=required)
    return state


def write_egress_cache(
    runs_dir: str | Path,
    state: str,
    endpoint: str,
    template: str,
    now: float | None = None,
) -> None:
    """Record the latest egress verdict for the harness preflight."""
    root = Path(runs_dir)
    root.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": state,
        "endpoint": endpoint,
        "template": template,
        "checked_at": time.time() if now is None else now,
    }
    (root / EGRESS_CACHE_NAME).write_text(json.dumps(payload), encoding="utf-8")


def read_egress_state(
    runs_dir: str | Path,
    endpoint: str,
    template: str,
    now: float | None = None,
) -> str:
    """The cached egress state, or "unknown" when the cache is missing,
    unreadable, older than an hour, or recorded for another endpoint."""
    try:
        data = json.loads((Path(runs_dir) / EGRESS_CACHE_NAME).read_text(encoding="utf-8"))
        state = str(data["state"])
        checked_at = float(data["checked_at"])
        same = data["endpoint"] == endpoint and data["template"] == template
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"
    age = (time.time() if now is None else now) - checked_at
    if not same or age > EGRESS_CACHE_MAX_AGE_SECONDS or age < 0:
        return "unknown"
    return state if state in ("closed", "open") else "unknown"


def _money(value: Any) -> str:
    return f"${float(value):,.2f}"


def _key_check(result: _Result, transport: httpx.BaseTransport | None = None) -> None:
    """The key is set and OpenRouter's key endpoint answers. Prints remaining
    credit and the cap, never the key."""
    key = os.environ.get(OPENROUTER_KEY_ENV, "")
    if not key:
        result.add("OpenRouter key", False, f"{OPENROUTER_KEY_ENV} unset")
        return
    try:
        with httpx.Client(transport=transport or _KEY_TRANSPORT, timeout=10.0) as client:
            resp = client.get(
                f"{DEFAULT_BASE_URL}/key", headers={"Authorization": f"Bearer {key}"}
            )
    except httpx.HTTPError as exc:
        result.add("OpenRouter key", False, f"key endpoint unreachable: {type(exc).__name__}")
        return
    if resp.status_code != 200:
        result.add("OpenRouter key", False, f"key endpoint answered HTTP {resp.status_code}")
        return
    try:
        data = resp.json()["data"]
        limit, usage, remaining = data["limit"], data["usage"], data["limit_remaining"]
    except (ValueError, KeyError, TypeError):
        result.add("OpenRouter key", False, "key endpoint returned an unexpected body")
        return
    if limit is None or remaining is None:
        detail = f"no spend cap on this key; usage {_money(usage)}"
    else:
        detail = f"{_money(remaining)} remaining of {_money(limit)} cap (usage {_money(usage)})"
    result.add("OpenRouter key", True, detail)


def check_isolated_sandbox_ready(*, probe: bool = False) -> tuple[bool, list[str]]:
    """Silent, unit-testable preflight check for the isolated code runtime.

    Returns ``(ok, failure_reasons)`` without printing. When ``probe=True`` and
    env/SDK checks pass, executes a real create/exec/destroy probe through
    ``cubeexec.run_unittest_suite``.
    """
    result = _Result()
    env = _env_checks(result)
    loaded = _sdk_check(result, env["domain"])
    if probe:
        if loaded is not None and env["domain"] and env["key"]:
            _probe_check(result)
        else:
            result.add("sandbox probe", False, "skipped — earlier checks failed")
    reasons = [f"{c.name}: {c.detail}" for c in result.failed]
    return (len(reasons) == 0, reasons)


def run_doctor(
    *, probe: bool = True, egress: bool = True, runs_dir: str | Path = "runs"
) -> int:
    """Run all checks, print a report, return process exit code."""
    result = _Result()
    env = _env_checks(result)
    _key_check(result)
    loaded = _sdk_check(result, env["domain"])
    if env["domain"]:
        _dns_check(result, env["domain"])
        _tls_check(result, env["domain"])
    if probe and loaded is not None and env["domain"] and env["key"]:
        _probe_check(result)
        if egress:
            required = _runtime_isolated()
            state = _egress_check(result, loaded, env["template"], required=required)
            try:
                write_egress_cache(runs_dir, state, env["domain"], env["template"])
            except OSError as exc:
                result.add("egress cache", False, f"cannot write under {runs_dir}: {exc}")
    elif probe:
        result.add("sandbox probe", False, "skipped — earlier checks failed")

    width = max(len(c.name) for c in result.checks) if result.checks else 10
    for c in result.checks:
        mark = "ok" if c.ok else ("FAIL" if c.required else "warn")
        print(f"{mark:>4}  {c.name:<{width}}  {c.detail}")
    if result.failed:
        print(f"\ndoctor: {len(result.failed)} required check(s) failed", file=sys.stderr)
        return 1
    print("\ndoctor: all required checks passed")
    return 0
