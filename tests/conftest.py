"""A stand-in model provider that really listens on this machine, so iris makes real HTTP calls in every test."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from aegis_contracts.identity import Door
from fastapi.testclient import TestClient

from iris_router.app import Settings, create_app
from iris_router.config import Models


class Provider:
    """Speaks just enough of the OpenAI chat completions API. Remembers what it was sent."""

    def __init__(self, name):
        self.name = name
        self.status = 200
        self.requests = []  # (path, headers, body) of every request that arrived
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests.append((self.path, dict(self.headers), body))
                if provider.status != 200:
                    return self.reply(provider.status, "application/json", json.dumps({"error": {"message": "no"}}).encode())
                if body.get("stream"):
                    words = [f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n" for word in ("hel", "lo")]
                    return self.reply(200, "text/event-stream", "".join([*words, "data: [DONE]\n\n"]).encode())
                message = {"role": "assistant", "content": f"hello from {provider.name}"}
                answer = {"object": "chat.completion", "model": body["model"], "choices": [{"index": 0, "message": message}]}
                return self.reply(200, "application/json", json.dumps(answer).encode())

            def reply(self, status, kind, data):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def local():
    provider = Provider("local")
    yield provider
    provider.stop()


@pytest.fixture
def cloud():
    provider = Provider("cloud")
    yield provider
    provider.stop()


@pytest.fixture
def models(local, cloud):
    """One free local model and one paid cloud model, each able to fall back to the other."""

    def build(**limits):
        return Models.model_validate(
            {
                "default": "local",
                "limits": limits,
                "models": [
                    {
                        "id": "local",
                        "label": "Local",
                        "url": local.url,
                        "model": "small-model",
                        "paid": False,
                        "fallback": ["cloud"],
                    },
                    {"id": "cloud", "label": "Cloud", "url": cloud.url, "model": "big-model", "paid": True}
                    | {"key_env": "TEST_CLOUD_KEY", "fallback": ["local"], "output_limit_field": "max_completion_tokens"},
                ],
            }
        )

    return build


@pytest.fixture
def iris(models, monkeypatch):
    """Start iris the way a laptop does (no identity provider) and return a client on this machine."""
    monkeypatch.setenv("TEST_CLOUD_KEY", "the-key-" + "k" * 24)
    opened = []

    def start(allow_paid=False, door=None, client=("127.0.0.1", 50000), **limits):
        app = create_app(models(**limits), Settings(allow_paid=allow_paid), door or Door())
        test_client = TestClient(app, client=client)
        test_client.__enter__()
        opened.append(test_client)
        return test_client

    yield start
    for test_client in opened:
        test_client.__exit__(None, None, None)


HELLO = {"messages": [{"role": "user", "content": "say hello"}]}
