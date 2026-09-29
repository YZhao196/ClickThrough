"""A local server that speaks the Messages API, for testing the model seams.

The point of this file is that the model-backed components are **exercised**
rather than written and hoped for. There is no API key here, so what would
otherwise be untestable scaffolding is instead run end to end against a server
that implements the wire protocol: the real SDK builds the real request, sends
it over real HTTP, and parses a real response.

What that does and does not prove is worth being precise about, because the
distinction is the whole reason the stub exists:

- **It proves the plumbing.** Request shape, authentication headers, image
  encoding, structured-output schemas, response parsing, token accounting,
  refusal handling, and every mapping between a model's answer and this
  system's types are all exercised. A typo in a field name fails here.
- **It proves nothing about a model.** The responder is a hand-written
  function. A comprehension rate measured against it is a measurement of this
  file, which is exactly the criticism the design makes of the scripted probe
  (§1.2, §3) and is not repaired by pointing it at a stub instead.

Stdlib only, and never imported by the package itself.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

Responder = Callable[[dict[str, Any]], "Reply"]


@dataclass
class Reply:
    """What the stub should answer with."""

    text: str = ""
    model: str = "claude-opus-5"
    stop_reason: str = "end_turn"
    refusal_category: str | None = None
    input_tokens: int = 120
    output_tokens: int = 40
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    status: int = 200
    error_message: str = ""

    def body(self) -> dict[str, Any]:
        if self.status != 200:
            return {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": self.error_message},
            }
        message: dict[str, Any] = {
            "id": "msg_stub",
            "type": "message",
            "role": "assistant",
            "model": self.model,
            "content": [{"type": "text", "text": self.text}],
            "stop_reason": self.stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "cache_creation_input_tokens": self.cache_creation_input_tokens,
                "cache_read_input_tokens": self.cache_read_input_tokens,
            },
        }
        if self.stop_reason == "refusal":
            message["stop_details"] = {
                "type": "refusal",
                "category": self.refusal_category or "cyber",
                "explanation": "the stub declined this request",
            }
        return message


def replies(text: str) -> Responder:
    """A responder that always answers with the same text."""
    return lambda _request: Reply(text=text)


def scripted(*texts: str) -> Responder:
    """A responder that walks a list, one reply per request."""
    state = {"i": 0}

    def respond(_request: dict[str, Any]) -> Reply:
        index = min(state["i"], len(texts) - 1)
        state["i"] += 1
        return Reply(text=texts[index])

    return respond


@dataclass
class StubModel:
    """Serves the Messages API on loopback and records what it was sent."""

    responder: Responder = field(default_factory=lambda: replies("{}"))
    requests: list[dict[str, Any]] = field(default_factory=list)
    # Headers as well as bodies: a request is built by the SDK, so the only way
    # to check that a credential reached the wire is to look at what arrived.
    headers: list[dict[str, str]] = field(default_factory=list)
    _server: Any = None
    _thread: threading.Thread | None = None

    def start(self) -> "StubModel":
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    payload = {}
                stub.requests.append(payload)
                stub.headers.append({k.lower(): v for k, v in self.headers.items()})
                reply = stub.responder(payload)
                body = json.dumps(reply.body()).encode("utf-8")
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("request-id", f"req_stub_{len(stub.requests)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> "StubModel":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- inspection -------------------------------------------------------

    def last_key_sent(self) -> str:
        """The credential the last request carried, whichever header held it."""
        if not self.headers:
            return ""
        sent = self.headers[-1]
        if sent.get("x-api-key"):
            return sent["x-api-key"]
        return sent.get("authorization", "").removeprefix("Bearer ")

    def last_prompt_text(self) -> str:
        return _prompt_text(self.requests[-1]) if self.requests else ""

    def prompt_texts(self) -> list[str]:
        return [_prompt_text(r) for r in self.requests]


def _prompt_text(request: dict[str, Any]) -> str:
    """Every text block the request carried, concatenated."""
    out: list[str] = []
    system = request.get("system")
    if isinstance(system, str):
        out.append(system)
    elif isinstance(system, list):
        out.extend(b.get("text", "") for b in system if isinstance(b, dict))
    for message in request.get("messages", []):
        content = message.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    out.append(block.get("text", ""))
    return "\n".join(out)


def image_blocks(request: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in request.get("messages", []):
        content = message.get("content")
        if isinstance(content, list):
            out.extend(
                block
                for block in content
                if isinstance(block, dict) and block.get("type") == "image"
            )
    return out
