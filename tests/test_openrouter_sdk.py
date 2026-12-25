from __future__ import annotations

import sys
import types
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from orchestral.openrouter import (
    DEFAULT_RESEARCH_MODEL,
    OpenRouterClient,
    ProviderConfigError,
    build_broadcast_trace,
)


def _sample_response(
    *,
    model: str = "deepseek/deepseek-v4-pro",
    content: str = "ok",
    citations: list[str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "gen-abc123",
        "model": model,
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 25,
            "cost": 0.0042,
        },
    }
    if citations is not None:
        body["citations"] = citations
    return body


class BroadcastTraceTests(unittest.TestCase):
    def test_allowlists_safe_correlation_keys_and_drops_sensitive_fields(self) -> None:
        self.assertIsNone(build_broadcast_trace(None))
        self.assertIsNone(build_broadcast_trace({}))
        self.assertIsNone(build_broadcast_trace({"api_key": "secret", "prompt": "hi"}))

        trace = build_broadcast_trace({
            "run_id": "run-42",
            "task": "v3-mi-runs-of",
            "role": "orchestrator",
            "suite": "v2-core-10",
            "group": "v2-core-10",
            "seed": 7,
            "api_key": "must-drop",
            "prompt": "must-drop",
            "messages": "must-drop",
        })
        assert trace is not None
        self.assertEqual(trace["trace_id"], "run-42")
        self.assertEqual(trace["span_name"], "orchestrator:v3-mi-runs-of")
        self.assertEqual(
            trace["metadata"],
            {
                "run_id": "run-42",
                "task": "v3-mi-runs-of",
                "role": "orchestrator",
                "suite": "v2-core-10",
                "group": "v2-core-10",
                "seed": "7",
            },
        )


class OpenRouterClientSdkTests(unittest.TestCase):
    def test_chat_attaches_trace_and_user_only_for_openrouter_provider(self) -> None:
        labels = {"run_id": "run-99", "task": "v4-wide-mi-codecs", "role": "worker"}

        or_client = OpenRouterClient(api_key="sk-test", provider="openrouter")
        fake_resp = MagicMock()
        fake_resp.json.return_value = _sample_response()
        with patch.object(or_client, "_post_with_retry", return_value=fake_resp) as post:
            res = or_client.chat(
                model="z-ai/glm-5.3-flash",
                messages=[{"role": "user", "content": "hi"}],
                labels=labels,
            )
        sent_payload = post.call_args.args[1]
        self.assertEqual(sent_payload["user"], "orchestral:run-99")
        self.assertEqual(sent_payload["trace"]["trace_id"], "run-99")
        self.assertEqual(res["id"], "gen-abc123")
        self.assertAlmostEqual(res["api_cost_usd"], 0.0042)

        compat_client = OpenRouterClient(api_key="sk-test", provider="openai-compatible")
        with patch.object(compat_client, "_post_with_retry", return_value=fake_resp) as post:
            compat_client.chat(
                model="local/model",
                messages=[{"role": "user", "content": "hi"}],
                labels=labels,
            )
        compat_payload = post.call_args.args[1]
        self.assertNotIn("trace", compat_payload)
        self.assertNotIn("user", compat_payload)

    def test_use_sdk_fails_closed_when_package_missing(self) -> None:
        client = OpenRouterClient(api_key="sk-test", use_sdk=True)
        with (
            patch.dict(sys.modules, {"openrouter": None}),
            self.assertRaises(ProviderConfigError) as ctx,
        ):
            client.chat(
                model="deepseek/deepseek-v4-pro",
                messages=[{"role": "user", "content": "hi"}],
            )
        self.assertIn("orchestral[sdk]", str(ctx.exception))

    def test_use_sdk_dispatches_via_official_client_and_returns_cost(self) -> None:
        captured: dict[str, Any] = {}

        class RateLimited(Exception):
            status_code = 429

        class FakeResponse:
            def model_dump(self) -> dict[str, Any]:
                return _sample_response(content="from-sdk")

        class FakeChat:
            # The real signature has no `usage`; keep this explicit so an
            # argument the SDK rejects fails here too.
            def send(self, *, messages: Any, model: str, max_tokens: int,
                     temperature: float, provider: Any = None, trace: Any = None,
                     user: str | None = None, retries: Any = None) -> FakeResponse:
                captured["calls"] = captured.get("calls", 0) + 1
                if captured["calls"] == 1:
                    raise RateLimited("slow down")
                captured["payload"] = {"provider": provider, "trace": trace, "user": user}
                return FakeResponse()

        class FakeOpenRouter:
            def __init__(self, *, api_key: str, server_url: str, client: Any,
                         http_referer: str, x_open_router_title: str) -> None:
                captured["api_key"] = api_key
                captured["follow_redirects"] = client.follow_redirects
                self.chat = FakeChat()

        fake_mod = types.ModuleType("openrouter")
        fake_mod.OpenRouter = FakeOpenRouter  # type: ignore[attr-defined]

        client = OpenRouterClient(api_key="sk-sdk-key", use_sdk=True)
        with (
            patch.dict(sys.modules, {"openrouter": fake_mod}),
            patch("orchestral.openrouter.time.sleep"),
        ):
            res = client.chat(
                model="deepseek/deepseek-v4-pro",
                messages=[{"role": "user", "content": "ping"}],
                labels={"run_id": "run-sdk", "role": "orchestrator", "task": "t1"},
                provider_pin=["deepseek"],
            )
        self.assertEqual(captured["calls"], 2)
        self.assertFalse(captured["follow_redirects"])
        self.assertEqual(captured["payload"]["provider"],
                         {"order": ["deepseek"], "allow_fallbacks": False})
        self.assertEqual(captured["api_key"], "sk-sdk-key")
        self.assertEqual(captured["payload"]["trace"]["trace_id"], "run-sdk")
        self.assertEqual(res["id"], "gen-abc123")
        self.assertEqual(res["content"], "from-sdk")
        self.assertAlmostEqual(res["api_cost_usd"], 0.0042)
        self.assertEqual(res["usage"]["prompt_tokens"], 100)
        self.assertEqual(res["usage"]["completion_tokens"], 25)

    def test_research_uses_perplexity_sonar_via_openrouter_and_returns_citations(self) -> None:
        client = OpenRouterClient(api_key="sk-test", provider="openrouter", use_sdk=True)
        fake_resp = MagicMock()
        fake_resp.json.return_value = _sample_response(
            model=DEFAULT_RESEARCH_MODEL,
            content="Budget models summary.",
            citations=["https://openrouter.ai/models"],
        )
        with patch.object(client, "_post_with_retry", return_value=fake_resp) as post:
            res = client.research("Compare budget coding models", system="Be concise.")
        sent_payload = post.call_args.args[1]
        self.assertEqual(sent_payload["model"], DEFAULT_RESEARCH_MODEL)
        self.assertEqual(sent_payload["messages"][0]["role"], "system")
        self.assertEqual(res["content"], "Budget models summary.")
        self.assertEqual(res["citations"], ["https://openrouter.ai/models"])
        self.assertAlmostEqual(res["api_cost_usd"], 0.0042)


if __name__ == "__main__":
    unittest.main()
