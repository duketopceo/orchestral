"""Minimal OpenRouter client for orchestral.

Tracks latency and returns usage so the runner can compute cost from the model
config. API keys are read from the environment only — never from disk or git.
"""

from __future__ import annotations

import base64
import contextlib
import ipaddress
import json
import os
import socket
import time
from typing import Any, Self
from urllib.parse import urlparse

import httpx

from orchestral.costs import token_usage_from_raw
from orchestral.extras import install_hint

MAX_RETRIES = 3
BASE_RETRY_DELAY_SECONDS = 1.0
NON_RETRYABLE_STATUSES = {400, 401, 403, 404, 422}
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
USE_SDK_ENV = "ORCHESTRAL_USE_OPENROUTER_SDK"
DEFAULT_RESEARCH_MODEL = "perplexity/sonar-pro"

_TRACE_METADATA_KEYS = frozenset({
    "run_id", "task", "task_id", "role", "group", "suite", "seed", "worker_id",
})


def build_broadcast_trace(labels: dict[str, Any] | None) -> dict[str, Any] | None:
    """Build an allowlisted OpenRouter Broadcast trace payload from call labels.

    Only correlation identifiers enter metadata — prompt/completion content,
    keys, and arbitrary caller fields are dropped.
    """
    if not labels:
        return None
    metadata: dict[str, str] = {}
    for key, value in labels.items():
        name = str(key)
        if name not in _TRACE_METADATA_KEYS or value in (None, ""):
            continue
        metadata[name] = str(value)
    if not metadata:
        return None
    trace: dict[str, Any] = {"metadata": metadata}
    run_id = metadata.get("run_id")
    if run_id:
        trace["trace_id"] = run_id
    role = metadata.get("role")
    task = metadata.get("task_id") or metadata.get("task")
    if role and task:
        trace["span_name"] = f"{role}:{task}"
    elif task or role:
        trace["span_name"] = str(task or role)
    return trace

VIDEO_POLL_INTERVAL_SECONDS = 30.0
VIDEO_MAX_WAIT_SECONDS = 600.0
VIDEO_MAX_POLL_ERRORS = 3
VIDEO_DOWNLOAD_TIMEOUT_SECONDS = 300.0
_VIDEO_TERMINAL_STATUSES = {"failed", "cancelled", "expired"}

_PRIVATE_HOST_MARKERS = ("localhost", "127.", "0.", "10.", "192.168.", "169.254.", "::1")
_MAX_IMAGE_BYTES = 25 * 1024 * 1024
_MAX_VIDEO_BYTES = 100 * 1024 * 1024


def _is_private_host(hostname: str) -> bool:
    h = hostname.lower().rstrip(".")
    if h.endswith((".local", ".internal")):
        return True
    ip = _parse_ip_literal(h)
    if ip is not None:
        # is_global also rejects loopback, link-local, CGNAT (100.64/10),
        # documentation, and benchmarking ranges — not just RFC1918
        return not ip.is_global
    return any(h == m or h.startswith(m) for m in _PRIVATE_HOST_MARKERS)


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse canonical and non-canonical IP literals without doing DNS.

    `ipaddress` only accepts canonical forms; `socket.inet_aton` (pure parse,
    no lookup) additionally catches decimal, hex, octal, and short dotted
    IPv4 spellings that still resolve to loopback/private space.
    """
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


class OpenRouterClient:
    """OpenAI-compatible chat client; OpenRouter is the default endpoint.

    `provider` names the configured backend ("openrouter" or
    "openai-compatible"); `api_key_env` names the env var the key is read from.
    The OpenRouter-only Images API is gated on provider == "openrouter".

    When `aig_token_env` names an env var holding a Cloudflare AI Gateway
    token, `base_url` is expected to be the gateway's /compat URL: every
    request then carries `cf-aig-authorization` and
    `cf-aig-collect-log-payload: false`, and chat() accepts per-call
    `labels` (<=5 entries) sent as `cf-aig-metadata`. `direct_base_url`
    must carry the real OpenRouter origin — the decisions endpoint cannot
    traverse /compat, so decide()/images() stay direct.
    """

    supports_labels = True  # callers may pass labels= to chat()
    supports_provider_pin = True  # callers may pass provider_pin= to chat()

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        api_key_env: str = "OPENROUTER_API_KEY",
        provider: str = "openrouter",
        aig_token_env: str | None = None,
        direct_base_url: str | None = None,
        use_sdk: bool | None = None,
    ):
        self.provider = provider
        self.base_url = base_url
        self.direct_base_url = direct_base_url
        self.use_sdk = (
            os.environ.get(USE_SDK_ENV, "").strip() == "1"
            if use_sdk is None
            else bool(use_sdk)
        )
        self.aig_token = ""
        if aig_token_env:
            self.aig_token = os.environ.get(aig_token_env, "").strip()
            if not self.aig_token:
                raise ProviderConfigError(f"{aig_token_env} is not set")
        self.api_key = (api_key or os.environ.get(api_key_env) or "").strip()
        if not self.api_key:
            raise ProviderConfigError(f"{api_key_env} is not set")
        self.client = httpx.Client(base_url=base_url, timeout=120.0, follow_redirects=True)
        # Optional debug sink: callable(component, message, **fields) — the
        # runner wires it to the run's debug.jsonl. Never send URLs, headers,
        # or payloads here; this stream is for operational diagnostics only.
        self.debug: Any = None

    def _dbg(self, message: str, **fields: Any) -> None:
        """Emit a debug record if a sink is wired; never raises."""
        if self.debug is None:
            return
        with contextlib.suppress(Exception):
            self.debug("openrouter", message, **fields)

    def _api_hosts(self) -> set[str]:
        hosts = {urlparse(str(self.client.base_url)).hostname or ""}
        if self.direct_base_url:
            hosts.add(urlparse(self.direct_base_url).hostname or "")
        return hosts

    def _headers(self, url: str | None = None,
                 labels: dict[str, Any] | None = None) -> dict[str, str]:
        """Auth + attribution headers for API calls.

        When `url` is given (an API-returned URL rather than a known endpoint),
        the Authorization header is only sent when the URL's host matches a
        configured API origin — the bearer key must never leak to a
        provider-controlled or off-origin host.
        """
        target_host: str | None = None
        if url is not None:
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.hostname not in self._api_hosts():
                return {}
            target_host = parsed.hostname
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "HTTP-Referer": "https://github.com/duketopceo/orchestral",
            "X-Title": "orchestral",
        }
        gateway_host = urlparse(str(self.client.base_url)).hostname
        if self.aig_token and target_host in (None, gateway_host):
            # gateway-authenticated request; payload logging must stay off or
            # prompt/completion bodies persist in Cloudflare logs. The AIG
            # token must never leave for a direct origin — decide()/images()
            # post straight to OpenRouter when gateway mode is on.
            headers["cf-aig-authorization"] = f"Bearer {self.aig_token}"
            headers["cf-aig-collect-log-payload"] = "false"
            if labels:
                headers["cf-aig-metadata"] = json.dumps(
                    {str(k): str(v) for k, v in list(labels.items())[:5]})
        return headers

    def _post_with_retry(self, path: str, payload: dict[str, Any],
                         labels: dict[str, Any] | None = None) -> httpx.Response:
        attempt = 0
        last_error: Exception | None = None
        while attempt <= MAX_RETRIES:
            attempt += 1
            try:
                response = self.client.post(
                    path,
                    headers=self._headers(
                        url=path if path.startswith("http") else None,
                        labels=labels),
                    json=payload,
                    follow_redirects=False,
                )
                if response.is_redirect:
                    # A redirect would re-send Authorization + cf-aig headers
                    # to a provider-chosen host — treat it as an error.
                    raise OpenRouterError(
                        f"OpenRouter redirect refused ({response.status_code} → "
                        f"{response.headers.get('location', '?')})")
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in NON_RETRYABLE_STATUSES:
                    # response.text is provider-controlled; cap it before it
                    # lands in events.jsonl / calls.error / published output
                    raise OpenRouterError(
                        f"OpenRouter error {exc.response.status_code}: "
                        f"{exc.response.text[:300]}"
                    ) from exc
                if attempt > MAX_RETRIES:
                    last_error = exc
                    break
                delay = _retry_after_seconds(exc) or (BASE_RETRY_DELAY_SECONDS * (2 ** (attempt - 1)))
                self._dbg("http_retry", path=path, attempt=attempt, status=exc.response.status_code, delay_s=round(delay, 3))
                time.sleep(delay)
                continue
            except httpx.TransportError as exc:
                # TransportError covers timeouts, connection errors, and
                # protocol-level failures (ProxyError, UnsupportedProtocol,
                # RemoteProtocolError, DecodingError, ...) — a narrower catch
                # would let server-side disconnects escape as raw httpx
                # exceptions outside the harness failure taxonomy.
                if attempt > MAX_RETRIES:
                    raise OpenRouterError(f"OpenRouter request failed after {MAX_RETRIES} retries: {exc}") from exc
                delay = BASE_RETRY_DELAY_SECONDS * (2 ** (attempt - 1))
                self._dbg("http_retry", path=path, attempt=attempt, error=type(exc).__name__, delay_s=round(delay, 3))
                time.sleep(delay)
                continue
            return response
        raise OpenRouterError(f"OpenRouter request to {path} failed after retries") from last_error

    def _chat_via_sdk(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch chat completion through the official ``openrouter`` Python SDK."""
        try:
            from openrouter import OpenRouter  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ProviderConfigError(
                f"openrouter SDK is not installed: {install_hint('sdk')}"
            ) from exc
        # `usage` is an HTTP-only switch: the SDK has no such argument and
        # always returns usage and cost.
        body = {k: v for k, v in payload.items() if k != "usage"}
        raw: Any = None
        # Same rules as _post_with_retry: no redirects, our retry count, and
        # 429 retried (the SDK alone only retries 5xx).
        with httpx.Client(timeout=120.0, follow_redirects=False) as http:
            client = OpenRouter(
                api_key=self.api_key,
                server_url=self.base_url,
                client=http,
                http_referer="https://github.com/duketopceo/orchestral",
                x_open_router_title="orchestral",
            )
            for attempt in range(1, MAX_RETRIES + 2):
                try:
                    raw = client.chat.send(**body, retries=None)
                    break
                except Exception as exc:
                    status = getattr(exc, "status_code", None)
                    retryable = isinstance(exc, httpx.TransportError) or (
                        isinstance(status, int)
                        and status >= 400
                        and status not in NON_RETRYABLE_STATUSES
                    )
                    if not retryable or attempt > MAX_RETRIES:
                        prefix = (f"OpenRouter error {status}" if status
                                  else "OpenRouter SDK error")
                        raise OpenRouterError(f"{prefix}: {str(exc)[:300]}") from exc
                    delay = _find_retry_after(
                        (getattr(exc, "headers", None) or {}).get("retry-after")
                    ) or (
                        BASE_RETRY_DELAY_SECONDS * (2 ** (attempt - 1)))
                    self._dbg("sdk_retry", attempt=attempt, status=status,
                              error=type(exc).__name__, delay_s=round(delay, 3))
                    time.sleep(delay)
        if isinstance(raw, dict):
            return raw
        model_dump = getattr(raw, "model_dump", None)
        if callable(model_dump):
            dumped = model_dump()
            if isinstance(dumped, dict):
                return dumped
        raise OpenRouterError(f"Unexpected OpenRouter SDK response type: {type(raw).__name__}")

    def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int = 4096,
        temperature: float = 0.4,
        labels: dict[str, Any] | None = None,
        provider_pin: list[str] | None = None,
        http_only: bool = False,
    ) -> dict[str, Any]:
        start = time.time()
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            # ask OpenRouter to report usage.cost so runs can compare the
            # provider-reported charge against configured pricing (drift check)
            "usage": {"include": True},
        }
        if self.provider == "openrouter" and labels:
            trace = build_broadcast_trace(labels)
            if trace is not None:
                payload["trace"] = trace
            if labels.get("run_id"):
                payload["user"] = f"orchestral:{labels['run_id']}"
        if provider_pin:
            if self.provider != "openrouter":
                raise ProviderConfigError(
                    f"provider_pin is OpenRouter routing; this client serves "
                    f"provider {self.provider!r}, which would ignore it")
            # Only the pinned host, no fallback. A bare host slug still covers
            # that host's own variants. `require_parameters` stays off: many
            # pinned endpoints do not list `temperature`, and it would turn
            # every call to them into a 404 instead of ignoring the parameter.
            payload["provider"] = {
                "order": list(provider_pin),
                "allow_fallbacks": False,
            }

        if (self.use_sdk and not http_only
                and self.provider == "openrouter" and not self.aig_token):
            data = self._chat_via_sdk(payload)
        else:
            response = self._post_with_retry("/chat/completions", payload, labels=labels)
            data = response.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise OpenRouterError("Malformed chat response: no choices")
        choice = choices[0]
        content = choice.get("message", {}).get("content") or ""
        usage = data.get("usage", {})
        latency_ms = (time.time() - start) * 1000
        self._dbg(
            "chat",
            model=model,
            latency_ms=round(latency_ms, 1),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            finish_reason=choice.get("finish_reason"),
        )

        return {
            "id": data.get("id"),
            "model": data.get("model", model),
            "content": content,
            "usage": token_usage_from_raw(usage).to_dict(),
            "api_cost_usd": usage.get("cost"),
            "finish_reason": choice.get("finish_reason"),
            "latency_ms": latency_ms,
            "raw_response": data,
        }

    def research(
        self,
        prompt: str,
        *,
        model: str = DEFAULT_RESEARCH_MODEL,
        system: str | None = None,
        max_tokens: int = 2048,
        labels: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run citation-backed web research via OpenRouter (``perplexity/sonar-pro``).

        Keeps billing, routing, and Broadcast tracing on OpenRouter instead of
        introducing a separate Perplexity API key or MCP server.
        """
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        res = self.chat(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=0.2,
            labels=labels,
            # the SDK's typed response drops `citations`
            http_only=True,
        )
        return {
            **res,
            "citations": list(res["raw_response"].get("citations") or []),
        }

    def decide(
        self,
        *,
        model: str,
        state: Any,
        questions: dict[str, Any],
    ) -> dict[str, Any]:
        """Typed decision call — POST /api/alpha/decisions.

        For decisions-engine models (e.g. ``~typesafe/jev-latest``): ``state``
        is the artefact under judgment (string/object/array) and ``questions``
        maps answer keys to ``{type: noul|choice|score, ...}``. Returns the
        raw response — answers carry calibrated probabilities, not text.
        """
        if self.provider != "openrouter":
            raise NotImplementedError(
                f"the decisions endpoint is only supported for provider 'openrouter'; "
                f"{self.provider!r} has no /api/alpha/decisions"
            )
        # the decisions endpoint cannot traverse a gateway /compat path —
        # always post direct to the OpenRouter origin
        base = urlparse(self.direct_base_url or str(self.client.base_url))
        url = f"{base.scheme}://{base.netloc}/api/alpha/decisions"
        start = time.time()
        response = self._post_with_retry(url, {
            "model": model,
            "state": state,
            "questions": questions,
        })
        data = response.json()
        latency_ms = (time.time() - start) * 1000
        usage = data.get("usage", {})
        self._dbg(
            "decide",
            model=model,
            latency_ms=round(latency_ms, 1),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )
        data["latency_ms"] = latency_ms
        return data

    def images(
        self,
        *,
        model: str,
        prompt: str,
        aspect_ratio: str | None = None,
        output_format: str = "png",
    ) -> dict[str, Any]:
        """Generate an image via the dedicated OpenRouter Images API.

        Returns a dict with `image_bytes` (decoded from b64_json), `usage`,
        and `latency_ms`, mirroring the `chat` return shape.
        """
        if self.provider != "openrouter":
            raise OpenRouterError(
                f"image generation is only supported for provider 'openrouter'; "
                f"provider {self.provider!r} is chat-only"
            )
        start = time.time()
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "output_format": output_format,
        }
        if aspect_ratio:
            payload["aspect_ratio"] = aspect_ratio

        if self.direct_base_url:
            base = urlparse(self.direct_base_url)
            path = f"{base.scheme}://{base.netloc}{base.path.rstrip('/')}/images"
        else:
            path = "/images"
        response = self._post_with_retry(path, payload)
        data = response.json()
        items = data.get("data", [])
        if not isinstance(items, list):
            raise OpenRouterError(f"Malformed images response: data is {type(items).__name__}")
        first = items[0] if items and isinstance(items[0], dict) else {}
        image_bytes = b""
        if first.get("b64_json"):
            image_bytes = base64.b64decode(first["b64_json"])
        elif first.get("url"):
            image_bytes = self._download(first["url"])
        if not image_bytes:
            # same contract as videos: empty media would look like "worker
            # returned nothing" to the runner and trigger a billable resubmission
            raise OpenRouterError("images response contained no image data")

        self._dbg("images", model=model, bytes=len(image_bytes), latency_ms=round((time.time() - start) * 1000, 1))
        return {
            "id": data.get("id"),
            "model": data.get("model", model),
            "image_bytes": image_bytes,
            "output_format": output_format,
            "usage": token_usage_from_raw(data.get("usage", {})).to_dict(),
            "api_cost_usd": data.get("usage", {}).get("cost"),
            "latency_ms": (time.time() - start) * 1000,
            "raw_response": data,
        }

    def videos(
        self,
        *,
        model: str,
        prompt: str,
        duration: float | None = None,
        resolution: str | None = None,
        aspect_ratio: str | None = None,
        generate_audio: bool | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Generate a video via the asynchronous OpenRouter Videos API.

        Submits a job, polls its status to completion, then downloads the
        resulting bytes. Callers see one synchronous call shaped like
        `images`. Terminal job statuses raise `OpenRouterVideoJobError`,
        which must never be retried — a retry resubmits a billable job.
        """
        if self.provider != "openrouter":
            raise OpenRouterError(
                f"video generation is only supported for provider 'openrouter'; "
                f"provider {self.provider!r} is chat-only"
            )
        start = time.time()
        payload: dict[str, Any] = {"model": model, "prompt": prompt}
        for key, value in (
            ("duration", duration),
            ("resolution", resolution),
            ("aspect_ratio", aspect_ratio),
            ("generate_audio", generate_audio),
            ("seed", seed),
        ):
            if value is not None:
                payload[key] = value

        try:
            response = self._post_with_retry("/videos", payload)
        except OpenRouterError as exc:
            # We cannot tell whether the request was actually dispatched, so
            # treat the job as submitted: the runner must never resubmit and
            # risk a duplicate billable generation.
            raise OpenRouterVideoSubmittedError(f"video submit failed ({type(exc).__name__})") from exc
        data = response.json()
        job_id = data.get("id")
        if not job_id:
            # the job may already have been submitted — never retry
            raise OpenRouterVideoSubmittedError(
                f"video submit: malformed response, no job id ({type(data).__name__})"
            )
        self._dbg("video_submit", model=model, job_id=job_id)

        # Everything below this point happens with a billable job already
        # submitted — failures raise OpenRouterVideoSubmittedError so the
        # runner's retry loop never resubmits a fresh paid generation.
        polling_url = self._api_url(data.get("polling_url") or f"/videos/{job_id}")
        parsed_poll = urlparse(polling_url)
        if parsed_poll.scheme != "https" or _is_private_host(parsed_poll.hostname or ""):
            raise OpenRouterVideoSubmittedError(
                f"video job {job_id}: refusing unsafe polling URL "
                f"{parsed_poll.scheme}://{parsed_poll.hostname}"
            )

        deadline = start + VIDEO_MAX_WAIT_SECONDS
        poll_errors = 0
        polls = 0
        status: str | None = None
        while True:
            time.sleep(VIDEO_POLL_INTERVAL_SECONDS)
            try:
                # no redirects: a redirect could carry the Authorization header
                # to a foreign host, and the polling endpoint has no reason to
                # issue one
                poll = self.client.get(
                    polling_url,
                    headers=self._headers(polling_url),
                    follow_redirects=False,
                )
                if poll.is_redirect:
                    raise _PollingRedirectError()
                poll.raise_for_status()
                data = poll.json()
                poll_errors = 0
            except (ValueError, _PollingRedirectError) as exc:
                poll_errors += 1
                self._dbg("video_poll_error", job_id=job_id, error=type(exc).__name__, consecutive=poll_errors)
                if poll_errors > VIDEO_MAX_POLL_ERRORS:
                    raise OpenRouterVideoSubmittedError(
                        f"video job {job_id} polling failed after "
                        f"{poll_errors} consecutive errors ({type(exc).__name__})"
                    ) from exc
            # httpx.HTTPError covers every transport/protocol/decoding failure
            # (ProxyError, UnsupportedProtocol, RemoteProtocolError, ...) — any
            # of them escaping here would resubmit a billable job upstream
            except httpx.HTTPError as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in NON_RETRYABLE_STATUSES:
                    raise OpenRouterVideoSubmittedError(
                        f"video job {job_id} polling rejected with HTTP "
                        f"{exc.response.status_code}"
                    ) from exc
                poll_errors += 1
                self._dbg("video_poll_error", job_id=job_id, error=type(exc).__name__, consecutive=poll_errors)
                if poll_errors > VIDEO_MAX_POLL_ERRORS:
                    raise OpenRouterVideoSubmittedError(
                        f"video job {job_id} polling failed after "
                        f"{poll_errors} consecutive errors ({type(exc).__name__})"
                    ) from exc
            else:
                polls += 1
                status = data.get("status") if isinstance(data, dict) else None
                self._dbg("video_poll", job_id=job_id, status=status, poll=polls)
                if status in _VIDEO_TERMINAL_STATUSES:
                    error = data.get("error") or {}
                    detail = error.get("message") if isinstance(error, dict) else str(error or status)
                    raise OpenRouterVideoJobError(
                        f"video job {job_id} {status}: {detail}", status=status
                    )
                if status == "completed":
                    break
            if time.time() >= deadline:
                raise OpenRouterVideoSubmittedError(
                    f"video job {job_id} did not complete within "
                    f"{VIDEO_MAX_WAIT_SECONDS}s (last status: {status!r})"
                )

        content_urls = data.get("unsigned_urls")
        if not isinstance(content_urls, list):
            content_urls = []
        ref = str(content_urls[0]) if content_urls else f"/videos/{job_id}/content?index=0"
        url = self._api_url(ref)
        try:
            video_bytes = self._download(
                url,
                max_bytes=_MAX_VIDEO_BYTES,
                headers=self._headers(url),
                timeout=VIDEO_DOWNLOAD_TIMEOUT_SECONDS,
                kind="video",
            )
        except OpenRouterVideoSubmittedError:
            raise
        except Exception as exc:
            # message carries the exception type only — httpx embeds the
            # (possibly credentialed) URL in str(exc)
            raise OpenRouterVideoSubmittedError(
                f"video job {job_id} download failed ({type(exc).__name__})"
            ) from exc
        if not video_bytes:
            # empty media would look like "worker returned nothing" to the
            # runner and trigger a billable resubmission
            raise OpenRouterVideoSubmittedError(f"video job {job_id} download returned no data")
        self._dbg("video_download", job_id=job_id, bytes=len(video_bytes), polls=polls)

        return {
            "id": job_id,
            "model": data.get("model", model),
            "video_bytes": video_bytes,
            "usage": data.get("usage", {}),
            "api_cost_usd": data.get("usage", {}).get("cost"),
            "latency_ms": (time.time() - start) * 1000,
            "raw_response": data,
        }

    def _api_url(self, ref: str) -> str:
        """Resolve an API-returned URL reference against the configured base.

        Absolute URLs are used as-is. Relative refs join onto the full base
        path — `urljoin` can't be used because it drops the `/api/v1` prefix
        for root-relative refs like `/videos/x`.
        """
        if ref.startswith(("https://", "http://")):
            return ref
        return f"{str(self.client.base_url).rstrip('/')}/{ref.lstrip('/')}"

    def _download(
        self,
        url: str,
        *,
        max_bytes: int = _MAX_IMAGE_BYTES,
        headers: dict[str, str] | None = None,
        timeout: float = 120.0,
        kind: str = "image",
    ) -> bytes:
        """Fetch a media artifact returned as a URL.

        The URL comes from the API response, so validate before fetching:
        https only, no loopback/private hosts, no redirects to off-host.
        """
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or _is_private_host(host):
            raise OpenRouterError(f"Refusing to download {kind} from untrusted URL: {parsed.scheme}://{host}")
        with self.client.stream(
            "GET", url, headers=headers or {}, follow_redirects=False, timeout=timeout
        ) as response:
            if response.is_redirect:
                raise OpenRouterError(
                    f"Refusing redirected {kind} download from {parsed.scheme}://{host}"
                )
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # httpx's str(exc) embeds the request URL, which for media
                # downloads may be a credentialed CDN URL — keep it out
                raise OpenRouterError(
                    f"{kind.capitalize()} download failed: HTTP {exc.response.status_code}"
                ) from exc
            chunks = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise OpenRouterError(f"{kind.capitalize()} download exceeded {max_bytes} bytes")
                chunks.append(chunk)
        return b"".join(chunks)

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


class OpenRouterError(Exception):
    """Raised when the OpenRouter API returns an error."""


class ProviderConfigError(ValueError):
    """Provider configuration is missing or invalid (env var, base_url,
    provider name). Raised before any API call is made."""


class _PollingRedirectError(Exception):
    """The video polling endpoint returned a redirect — counted as a
    transient poll error so it never triggers a fresh billable job."""


class OpenRouterVideoSubmittedError(OpenRouterError):
    """A video job failed after submission — the job was already billable.

    The runner's retry loop must never retry this error: each retry would
    submit a new billable generation job. Raised for every post-submit
    failure (poll exhaustion, timeout, unsafe URLs, download errors).
    """


class OpenRouterVideoJobError(OpenRouterVideoSubmittedError):
    """A video generation job reached a terminal failure status.

    The runner's retry loop must never retry this error: each retry would
    submit a new billable generation job for a deterministically-failed one.
    """

    def __init__(self, message: str, *, status: str):
        super().__init__(message)
        self.status = status


def _retry_after_seconds(exc: httpx.HTTPStatusError) -> float | None:
    value = _find_retry_after(exc.response.headers.get("retry-after"))
    if value is not None:
        return value
    return _find_retry_after(getattr(exc, "body", None))


def _find_retry_after(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return _coerce_retry_after(value)
    if isinstance(value, str):
        return _coerce_retry_after(value)
    if isinstance(value, dict):
        for child in value.values():
            found = _find_retry_after(child)
            if found is not None:
                return found
    if isinstance(value, list):
        for child in value:
            found = _find_retry_after(child)
            if found is not None:
                return found
    return None


def _coerce_retry_after(value: Any) -> float | None:
    # Clamp provider-controlled values: a negative Retry-After would make
    # time.sleep() raise ValueError, and an arbitrarily large one would hang
    # the harness far past any deadline.
    MAX_RETRY_AFTER_SECONDS = 60.0
    if isinstance(value, (int, float)):
        delay = float(value)
    elif isinstance(value, str):
        try:
            delay = float(value)
        except ValueError:
            return None
    else:
        return None
    if delay <= 0:
        return None
    return min(delay, MAX_RETRY_AFTER_SECONDS)
