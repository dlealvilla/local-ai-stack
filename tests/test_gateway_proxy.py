import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from gateway_service.rewrite import prepare_proxy_body
from gateway_service.server import create_gateway_server


IDENTITY = {
    "logical_name": "local-llm",
    "model_id": "weights",
    "provider": "vllm",
}


class UpstreamHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append(("GET", self.path))
        if self.path.split("?", 1)[0] == "/v1/models":
            self._json(200, {
                "object": "list",
                "data": [{
                    "id": "qwen3:0.6b",
                    "object": "model",
                    "owned_by": "ollama",
                }],
            })
            return
        self._json(404, {"error": "missing"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.server.last_body = raw
        self.server.last_headers = {name.lower(): value for name, value in self.headers.items()}
        self.server.hits.append(("POST", self.path))
        if self.server.fail_status:
            self._json(self.server.fail_status, {"error": "nope"})
            return
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        if payload.get("stream"):
            body = (
                b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n\n'
                b'data: [DONE]\n\n'
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._json(200, {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": "Hi"}}],
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 1,
                "total_tokens": 4,
            },
        })

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def start_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.hits = []
    server.last_body = b""
    server.last_headers = {}
    server.fail_status = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def gateway_config(root, upstream, **gateway_flags):
    gateway = {
        "provider": "builtin_proxy",
        "upstream_base_url": upstream,
        "api_key": "",
        "upstream_api_key": "",
    }
    gateway.update(gateway_flags)
    return {
        "platform": {"data_root": str(root)},
        "gateway": gateway,
        "inference": {
            "provider": "vllm",
            "served_model_name": "local-llm",
            "upstream_model": gateway_flags.get("upstream_model", ""),
        },
        "network": {
            "api_host": "127.0.0.1",
            "api_port": 0,
            "inference_host": "127.0.0.1",
            "inference_port": 9,
        },
        "analytics": {
            "enabled": True,
            "provider": "partitioned_jsonl",
            "usage_events_dir": "data/analytics/usage",
            "local_retention_days": 7,
            "export_enabled": False,
            "export_provider": "disabled",
        },
    }


def read_events(root):
    directory = Path(root) / "data" / "analytics" / "usage"
    events = []
    if not directory.exists():
        return events
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    return events


def wait_events(root, count):
    deadline = time.time() + 2
    while time.time() < deadline:
        events = read_events(root)
        if len(events) >= count:
            return events
        time.sleep(0.02)
    return read_events(root)


def request(method, url, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


class GatewayProxyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.upstream, self.upstream_thread = start_server(UpstreamHandler)
        self.addCleanup(lambda: stop_server(self.upstream, self.upstream_thread))
        self.env = os.environ.copy()
        os.environ.pop("LOCAL_AI_API_KEY", None)
        os.environ.pop("LOCAL_AI_UPSTREAM_API_KEY", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self.env)

    def _gateway(self, **flags):
        upstream = f"http://127.0.0.1:{self.upstream.server_address[1]}"
        config = gateway_config(self.tmp.name, upstream, **flags)
        if "upstream_model" in flags:
            config["inference"]["upstream_model"] = flags["upstream_model"]
        server, retention = create_gateway_server(config, IDENTITY)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: stop_server(server, thread))
        port = server.server_address[1]
        return f"http://127.0.0.1:{port}", retention

    def test_live_and_json_usage_and_alias_rewrite(self):
        base, _retention = self._gateway(
            upstream_model="qwen3:0.6b",
            serve_model_list=True,
            request_usage_on_stream=False,
        )
        status, body, _headers = request("GET", base + "/live")
        self.assertEqual(200, status)
        self.assertEqual(b'{"status":"ok"}', body)

        status, body, headers = request(
            "POST",
            base + "/v1/chat/completions",
            {"model": "local-llm", "messages": [{"role": "user", "content": "Hello"}]},
            {"Content-Type": "application/json"},
        )
        self.assertEqual(200, status)
        self.assertIn("X-AI-Stack-Request-ID", headers)
        self.assertEqual("Hi", json.loads(body)["choices"][0]["message"]["content"])
        forwarded = json.loads(self.upstream.last_body.decode("utf-8"))
        self.assertEqual("qwen3:0.6b", forwarded["model"])
        self.assertNotIn("stream_options", forwarded)

        events = wait_events(self.tmp.name, 1)
        self.assertGreaterEqual(len(events), 1)
        usage = events[-1]["usage"]
        self.assertEqual(3, usage["input_tokens"])
        self.assertEqual(1, usage["output_tokens"])
        self.assertEqual(4, usage["total_tokens"])
        self.assertEqual("local-llm", events[-1]["request"]["requested_model"])
        self.assertFalse(events[-1]["request"]["streaming"])

    def test_streamed_usage_is_recorded(self):
        base, _retention = self._gateway(request_usage_on_stream=True)
        status, body, _headers = request(
            "POST",
            base + "/v1/chat/completions",
            {
                "model": "qwen3:0.6b",
                "stream": True,
                "messages": [{"role": "user", "content": "Hello"}],
            },
            {"Content-Type": "application/json"},
        )
        self.assertEqual(200, status)
        self.assertIn(b'"content":"Hi"', body)
        forwarded = json.loads(self.upstream.last_body.decode("utf-8"))
        self.assertEqual({"include_usage": True}, forwarded["stream_options"])
        events = wait_events(self.tmp.name, 1)
        usage = events[-1]["usage"]
        self.assertTrue(events[-1]["request"]["streaming"])
        self.assertEqual(5, usage["input_tokens"])
        self.assertEqual(2, usage["output_tokens"])
        self.assertEqual(7, usage["total_tokens"])

    def test_server_mode_does_not_rewrite_or_own_the_model_list(self):
        base, _retention = self._gateway()
        status, body, _headers = request("GET", base + "/v1/models")
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(["qwen3:0.6b"], [item["id"] for item in payload["data"]])

        request(
            "POST",
            base + "/v1/chat/completions",
            {"model": "local-llm", "stream": True, "messages": []},
            {"Content-Type": "application/json"},
        )
        forwarded = json.loads(self.upstream.last_body.decode("utf-8"))
        self.assertEqual("local-llm", forwarded["model"])
        self.assertNotIn("stream_options", forwarded)

    def test_owned_model_list_includes_the_alias(self):
        base, _retention = self._gateway(serve_model_list=True)
        status, body, _headers = request("GET", base + "/v1/models")
        self.assertEqual(200, status)
        ids = [item["id"] for item in json.loads(body)["data"]]
        self.assertEqual(["local-llm", "qwen3:0.6b"], ids)

    def test_api_key_gates_routes_except_live(self):
        os.environ["LOCAL_AI_API_KEY"] = "secret-key"
        os.environ["LOCAL_AI_UPSTREAM_API_KEY"] = "upstream-key"
        base, _retention = self._gateway()
        status, _body, _headers = request("GET", base + "/live")
        self.assertEqual(200, status)

        status, body, _headers = request("GET", base + "/v1/models")
        self.assertEqual(401, status)
        self.assertIn(b"invalid_api_key", body)
        self.assertEqual([], [hit for hit in self.upstream.hits if hit[0] == "GET" and hit[1].startswith("/v1/models")])

        status, _body, _headers = request(
            "POST",
            base + "/v1/chat/completions",
            {"model": "local-llm", "messages": []},
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer secret-key",
            },
        )
        self.assertEqual(200, status)
        self.assertEqual(
            "Bearer upstream-key",
            self.upstream.last_headers.get("authorization"),
        )

    def test_upstream_http_error_is_forwarded(self):
        self.upstream.fail_status = 400
        base, _retention = self._gateway()
        status, body, _headers = request(
            "POST",
            base + "/v1/chat/completions",
            {"model": "local-llm", "messages": []},
            {"Content-Type": "application/json"},
        )
        self.assertEqual(400, status)
        self.assertIn(b"nope", body)
        events = wait_events(self.tmp.name, 1)
        self.assertEqual("upstream_http_error", events[-1]["response"]["error"])

    def test_missing_upstream_returns_502(self):
        config = gateway_config(self.tmp.name, "http://127.0.0.1:9")
        server, _retention = create_gateway_server(config, IDENTITY)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: stop_server(server, thread))
        base = f"http://127.0.0.1:{server.server_address[1]}"
        status, body, _headers = request("GET", base + "/v1/models")
        self.assertEqual(502, status)
        self.assertIn(b"gateway_upstream_error", body)


class RewriteUnitTests(unittest.TestCase):
    def test_prepare_keeps_bytes_when_flags_are_off(self):
        body = b'{"model":"local-llm","stream":true}'
        config = {"inference": {"served_model_name": "local-llm"}, "gateway": {}}
        rewritten, requested, streaming = prepare_proxy_body(body, "/v1/chat/completions", config)
        self.assertIs(body, rewritten)
        self.assertEqual("local-llm", requested)
        self.assertTrue(streaming)


if __name__ == "__main__":
    unittest.main()
