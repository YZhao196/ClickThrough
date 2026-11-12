"""Provider compatibility: one tool, several model vendors. §2.7.

The wire-protocol stub here is a real HTTP server and the client is the real
stdlib client, so the request shape, the auth header, the image encoding, the
schema fallback, and the error mapping are exercised end to end — without a key
and without a vendor. What it cannot prove is a vendor's judgement, which no
test in this repository claims to.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from clickthrough import credentials
from clickthrough.model.client import ModelClient, ModelRefused, ModelRequestError
from clickthrough.model.config import ModelConfig
from clickthrough.model.providers import PROVIDERS, get


class _Stub(BaseHTTPRequestHandler):
    """An OpenAI-compatible endpoint with a request log and a key check."""

    protocol_version = "HTTP/1.1"
    requests: list[dict] = []
    expected_key = "test-key"

    def do_POST(self):  # noqa: N802 (http.server API)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode("utf-8"))
        type(self).requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": body}
        )
        if self.headers.get("Authorization") != f"Bearer {self.expected_key}":
            self._send(401, {"error": {"message": "bad key"}})
            return
        messages = body.get("messages") or []
        system = " ".join(
            str(m.get("content") or "")
            for m in messages
            if m.get("role") == "system"
        )
        user = messages[-1].get("content") if messages else ""
        has_image = any(
            isinstance(part, dict) and part.get("type") == "image_url"
            for part in (user if isinstance(user, list) else [])
        )
        if has_image and "shape" in system.lower():
            content = json.dumps({"colour": "red", "shape": "square"})
        elif "schema" in system.lower() or "json" in system.lower():
            content = json.dumps({"action": "done", "reasoning": "stub"})
        else:
            content = json.dumps({"answer": "ok"})
        self._send(
            200,
            {
                "id": "req_stub",
                "model": "stub-model-1",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            },
        )

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):  # noqa: D102 — keep the suite quiet
        pass


@contextmanager
def endpoint(key: str = "test-key"):
    _Stub.requests = []
    _Stub.expected_key = key
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@contextmanager
def provider_env(base_url: str, provider: str = "openai", key: str = "test-key"):
    names = (
        "CLICKTHROUGH_PROVIDER",
        "CLICKTHROUGH_MODEL",
        "CLICKTHROUGH_BASE_URL",
        "CLICKTHROUGH_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        credentials.ENV_HOME,
    )
    previous = {name: os.environ.get(name) for name in names}
    for name in names:
        os.environ.pop(name, None)
    os.environ["CLICKTHROUGH_PROVIDER"] = provider
    os.environ["CLICKTHROUGH_BASE_URL"] = base_url
    os.environ["CLICKTHROUGH_MODEL"] = "stub-model"
    os.environ["OPENAI_API_KEY"] = key
    import tempfile

    with tempfile.TemporaryDirectory() as home:
        os.environ[credentials.ENV_HOME] = home
        try:
            yield
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


class TheRegistryCoversTheField(unittest.TestCase):
    def test_both_protocols_and_the_expected_vendors_are_present(self) -> None:
        protocols = {p.protocol for p in PROVIDERS.values()}
        self.assertEqual(protocols, {"anthropic", "openai"})
        for name in (
            "anthropic", "openai", "deepseek", "openrouter", "groq",
            "together", "fireworks", "mistral", "xai", "ollama", "lmstudio",
            "vllm", "custom", "anthropic-compatible",
        ):
            self.assertIn(name, PROVIDERS)

    def test_an_unknown_provider_lists_the_known_ones(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            get("not-a-provider")
        self.assertIn("anthropic", str(ctx.exception))


class AnOpenAiCompatibleEndpointWorks(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch(
            "clickthrough.model.client._new_vision_question",
            return_value=("red", "square"),
        )
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_request_shape_auth_schema_and_images(self) -> None:
        with endpoint() as url, provider_env(url):
            config = ModelConfig.from_env()
            self.assertEqual(config.provider, "openai")
            self.assertEqual(config.protocol, "openai")
            self.assertEqual(config.base_url, url)
            self.assertEqual(config.api_key, "test-key")

            client = ModelClient.from_env()
            self.assertIsNotNone(client)
            reply = client.complete(
                system="Answer with a JSON object.",
                content="What is the next action?",
                schema={
                    "type": "object",
                    "properties": {"action": {"type": "string"}},
                    "required": ["action"],
                },
            )
            self.assertEqual(reply.data, {"action": "done", "reasoning": "stub"})
            self.assertEqual(reply.model_version, "stub-model-1")

            sent = _Stub.requests[-1]
            self.assertEqual(sent["path"], "/v1/chat/completions")
            self.assertEqual(sent["headers"]["Authorization"], "Bearer test-key")
            body = sent["body"]
            self.assertEqual(body["model"], "stub-model")
            self.assertEqual(body["response_format"]["type"], "json_schema")
            self.assertEqual(
                body["response_format"]["json_schema"]["schema"]["required"],
                ["action"],
            )
            self.assertEqual(body["messages"][0]["role"], "system")
            self.assertIn("schema", body["messages"][0]["content"].lower())

    def test_an_image_is_sent_as_a_data_url(self) -> None:
        with endpoint() as url, provider_env(url):
            client = ModelClient.from_env()
            reply = client.complete(
                system="Name the colour and shape.",
                content="What is shown?",
                schema={
                    "type": "object",
                    "properties": {
                        "colour": {"type": "string"},
                        "shape": {"type": "string"},
                    },
                    "required": ["colour", "shape"],
                },
                images=[b"\x89PNG\r\n\x1a\nstub"],
            )
            self.assertEqual(reply.data, {"colour": "red", "shape": "square"})
            user = _Stub.requests[-1]["body"]["messages"][-1]["content"]
            image = next(p for p in user if p.get("type") == "image_url")
            self.assertTrue(image["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_the_computer_use_probe_works_through_the_provider_path(self) -> None:
        from clickthrough.schema import ActionKind
        from clickthrough.vlm.base import Observation
        from clickthrough.vlm.computer_use import ComputerUsePolicy

        with endpoint() as url, provider_env(url):
            client = ModelClient.from_env()
            policy = ComputerUsePolicy(client)
            action = policy.decide(
                Observation(
                    goal_text="reach the admin console",
                    screen_text="",
                    controls=(),
                    current_url="http://localhost/",
                    step_index=0,
                    screenshot_png=b"\x89PNG\r\n\x1a\nnot-a-real-png",
                )
            )
            self.assertEqual(action.kind, ActionKind.DONE)
            user = _Stub.requests[-1]["body"]["messages"][-1]["content"]
            self.assertTrue(
                any(p.get("type") == "image_url" for p in user),
                "the screenshot did not reach the provider",
            )

    def test_the_capability_check_passes(self) -> None:
        with endpoint() as url, provider_env(url):
            client = ModelClient.from_env()
            check = client.check_endpoint()
            self.assertTrue(check.ok, check.detail)
            self.assertTrue(check.structured_ok)
            self.assertTrue(check.vision_ok)
            self.assertIn("red", check.vision_answer)
            self.assertIn("square", check.vision_answer)

    def test_a_401_is_reported_without_the_key(self) -> None:
        with endpoint(key="right-key") as url, provider_env(url, key="wrong-key"):
            client = ModelClient.from_env()
            with self.assertRaises(ModelRequestError) as ctx:
                client.complete(system="s", content="c")
            text = str(ctx.exception)
            self.assertIn("HTTP 401", text)
            self.assertNotIn("wrong-key", text)

    def test_a_provider_that_only_knows_json_object_falls_back(self) -> None:
        class JsonObjectOnly(_Stub):
            calls = 0

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                type(self).calls += 1
                if (body.get("response_format") or {}).get("type") == "json_schema":
                    self._send(
                        400,
                        {"error": {"message": "response_format json_schema unsupported"}},
                    )
                    return
                self._send(
                    200,
                    {
                        "id": "r",
                        "model": "stub",
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"action": "done", "reasoning": "fallback"}
                                    )
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    },
                )

        server = ThreadingHTTPServer(("127.0.0.1", 0), JsonObjectOnly)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with provider_env(f"http://127.0.0.1:{server.server_port}/v1"):
                reply = ModelClient.from_env().complete(
                    system="s",
                    content="c",
                    schema={
                        "type": "object",
                        "properties": {"action": {"type": "string"}},
                        "required": ["action"],
                    },
                )
            self.assertEqual(reply.data, {"action": "done", "reasoning": "fallback"})
            self.assertEqual(JsonObjectOnly.calls, 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_a_content_filter_is_a_refusal_not_a_retry(self) -> None:
        class Refusing(_Stub):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self._send(
                    200,
                    {
                        "id": "r",
                        "model": "stub",
                        "choices": [
                            {"message": {"content": ""}, "finish_reason": "content_filter"}
                        ],
                        "usage": {},
                    },
                )

        server = ThreadingHTTPServer(("127.0.0.1", 0), Refusing)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with provider_env(f"http://127.0.0.1:{server.server_port}/v1"):
                client = ModelClient.from_env()
                with self.assertRaises(ModelRefused):
                    client.complete(system="s", content="c")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class SwitchingProviderKeepsKeysAndDropsStaleSettings(unittest.TestCase):
    def test_each_provider_keeps_its_own_key(self) -> None:
        import tempfile

        previous = os.environ.get(credentials.ENV_HOME)
        with tempfile.TemporaryDirectory() as home:
            os.environ[credentials.ENV_HOME] = home
            try:
                from clickthrough.runapp import save_model_settings

                self.assertEqual(save_model_settings(provider="openai", key="o-key"), "")
                self.assertEqual(
                    save_model_settings(
                        provider="anthropic", key="a-key", model="claude-opus-5"
                    ),
                    "",
                )
                stored = credentials.load()
                self.assertEqual(stored.key_for("openai"), "o-key")
                self.assertEqual(stored.key_for("anthropic"), "a-key")
            finally:
                if previous is None:
                    os.environ.pop(credentials.ENV_HOME, None)
                else:
                    os.environ[credentials.ENV_HOME] = previous

    def test_switching_clears_the_old_model_and_address(self) -> None:
        import tempfile

        previous = os.environ.get(credentials.ENV_HOME)
        with tempfile.TemporaryDirectory() as home:
            os.environ[credentials.ENV_HOME] = home
            try:
                from clickthrough.runapp import save_model_settings

                save_model_settings(
                    provider="openai",
                    key="o-key",
                    model="gpt-4.1",
                    base_url="https://api.openai.example/v1",
                )
                save_model_settings(provider="anthropic", key="a-key")
                os.environ["CLICKTHROUGH_PROVIDER"] = "anthropic"
                config = ModelConfig.from_env()
                self.assertEqual(config.provider, "anthropic")
                self.assertNotEqual(config.model, "gpt-4.1")
                self.assertNotEqual(config.base_url, "https://api.openai.example/v1")
                os.environ.pop("CLICKTHROUGH_PROVIDER", None)
            finally:
                if previous is None:
                    os.environ.pop(credentials.ENV_HOME, None)
                else:
                    os.environ[credentials.ENV_HOME] = previous


if __name__ == "__main__":
    unittest.main()
