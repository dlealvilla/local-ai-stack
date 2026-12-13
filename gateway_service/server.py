"""
OpenAI-compatible reverse proxy with local usage events.

Server mode (./ai, config/defaults.toml) keeps the previous behaviour
when no API key, upstream URL, model alias, or stream-usage flag is set:
requests go to inference_host:inference_port, including GET /v1/models,
and request bodies are not rewritten.

The lightweight plugin turns on a stable model alias, GET /v1/models,
optional bearer auth, and streamed token capture.
"""

import hmac
import json
import os
import time
import urllib.error
import urllib.request

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from adapters.usage_export import get_usage_export_adapter
from adapters.usage_store import get_usage_store_adapter
from core.config import load_config
from core.identity import build_model_identity
from core.planner import build_initial_plan
from core.usage import build_usage_event, new_usage_event_id, utc_now
from core.usage_pipeline import UsagePipeline
from gateway_service.rewrite import (
    gateway_flag,
    model_alias,
    prepare_proxy_body,
)
from gateway_service.usage_capture import StreamUsageParser, usage_from_json_bytes


HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
}

JSON_CAPTURE_LIMIT = 10_000_000


def gateway_api_key(config):
    """Env wins so a secret does not have to live in the TOML file."""

    if "LOCAL_AI_API_KEY" in os.environ:
        return os.environ["LOCAL_AI_API_KEY"].strip()
    return str((config.get("gateway") or {}).get("api_key") or "").strip()


def upstream_api_key(config):
    if "LOCAL_AI_UPSTREAM_API_KEY" in os.environ:
        return os.environ["LOCAL_AI_UPSTREAM_API_KEY"].strip()
    return str((config.get("gateway") or {}).get("upstream_api_key") or "").strip()


def upstream_base_url(config):
    explicit = str((config.get("gateway") or {}).get("upstream_base_url") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    network = config["network"]
    return f"http://{network['inference_host']}:{network['inference_port']}"


def bearer_token(header):
    if not header:
        return None
    scheme, _, rest = header.partition(" ")
    token = rest.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def keys_match(presented, expected):
    if not presented or not expected:
        return False
    return hmac.compare_digest(presented, expected)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


class GatewayHandler(BaseHTTPRequestHandler):
    gateway_config = None
    model_identity = None
    usage_store = None
    usage_pipeline = None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/live":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if not self.authorize():
            return

        if path == "/v1/models" and gateway_flag(self.gateway_config, "serve_model_list"):
            self.handle_models()
            return

        self.proxy_request()

    def do_POST(self):
        if not self.authorize():
            return
        self.proxy_request()

    def authorize(self):
        expected = gateway_api_key(self.gateway_config)
        if not expected:
            return True
        presented = bearer_token(self.headers.get("Authorization"))
        if keys_match(presented, expected):
            return True
        self._send_json(401, {
            "error": {
                "message": "Invalid API key",
                "type": "invalid_request_error",
                "code": "invalid_api_key",
            }
        })
        return False

    def handle_models(self):
        alias = model_alias(self.gateway_config)
        data = [{
            "id": alias,
            "object": "model",
            "owned_by": "local-ai-stack",
        }]
        seen = {alias}
        try:
            upstream_models = fetch_upstream_models(
                upstream_base_url(self.gateway_config),
                upstream_api_key(self.gateway_config),
            )
        except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError, ValueError):
            upstream_models = []

        for item in upstream_models:
            model_id = item.get("id")
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            data.append({
                "id": model_id,
                "object": "model",
                "owned_by": item.get("owned_by") or "upstream",
            })

        self._send_json(200, {"object": "list", "data": data})
        self.record_event(
            event_id=new_usage_event_id(),
            started_at=utc_now(),
            method="GET",
            path="/v1/models",
            requested_model=None,
            status_code=200,
            latency_ms=0,
            streaming=False,
            error=None,
        )

    def record_event(self, **values):
        """Analytics failure must not break AI inference."""

        config = self.gateway_config
        if not config["analytics"]["enabled"]:
            return

        identity = self.model_identity or {}
        values.setdefault("actual_model", identity.get("model_id"))
        values.setdefault("logical_model", identity.get("logical_name"))
        values.setdefault("provider", identity.get("provider"))
        values.setdefault("service_id", "gateway")
        values.setdefault("input_tokens", None)
        values.setdefault("output_tokens", None)
        values.setdefault("total_tokens", None)

        try:
            self.usage_pipeline.record(build_usage_event(**values))
        except Exception as exc:
            print("Usage event recording failed:", exc, flush=True)

    def proxy_request(self):
        config = self.gateway_config
        event_id = new_usage_event_id()
        started_at = utc_now()
        timer_started = time.perf_counter()
        path = self.path.split("?", 1)[0]

        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length else None
        body, requested_model, streaming = prepare_proxy_body(
            raw_body,
            self.path,
            config,
        )

        upstream = upstream_base_url(config) + self.path
        headers = self._forward_headers(config)
        request = urllib.request.Request(
            upstream,
            data=body,
            headers=headers,
            method=self.command,
        )

        try:
            with urllib.request.urlopen(request, timeout=360) as response:
                self._relay_success(
                    response,
                    event_id=event_id,
                    started_at=started_at,
                    timer_started=timer_started,
                    path=path,
                    requested_model=requested_model,
                    streaming=streaming,
                )
        except urllib.error.HTTPError as exc:
            self._relay_http_error(
                exc,
                event_id=event_id,
                started_at=started_at,
                timer_started=timer_started,
                path=path,
                requested_model=requested_model,
                streaming=streaming,
            )
        except Exception as exc:
            self._relay_gateway_error(
                exc,
                event_id=event_id,
                started_at=started_at,
                timer_started=timer_started,
                path=path,
                requested_model=requested_model,
                streaming=streaming,
            )

    def _forward_headers(self, config):
        gateway_key = gateway_api_key(config)
        backend_key = upstream_api_key(config)
        headers = {}
        for name, value in self.headers.items():
            lowered = name.lower()
            if lowered in HOP_BY_HOP_HEADERS:
                continue
            if lowered == "authorization" and (gateway_key or backend_key):
                continue
            headers[name] = value
        if backend_key:
            headers["Authorization"] = f"Bearer {backend_key}"
        return headers

    def _relay_success(
        self,
        response,
        *,
        event_id,
        started_at,
        timer_started,
        path,
        requested_model,
        streaming,
    ):
        status_code = response.status
        self.send_response(status_code)
        self.send_header("X-AI-Stack-Request-ID", event_id)
        content_type = response.headers.get("Content-Type", "")
        for name, value in response.headers.items():
            if name.lower() in HOP_BY_HOP_HEADERS:
                continue
            self.send_header(name, value)
        self.end_headers()

        parse_sse = streaming or "event-stream" in content_type
        parser = StreamUsageParser()
        captured = bytearray()

        while True:
            chunk = response.read(8192)
            if not chunk:
                break
            self.wfile.write(chunk)
            self.wfile.flush()
            if parse_sse:
                parser.feed(chunk)
            elif "application/json" in content_type and len(captured) < JSON_CAPTURE_LIMIT:
                captured.extend(chunk)

        if parse_sse:
            parser.finish()
            usage = parser.usage or {}
        else:
            usage = usage_from_json_bytes(captured) or {}

        self.record_event(
            event_id=event_id,
            started_at=started_at,
            method=self.command,
            path=path,
            requested_model=requested_model,
            status_code=status_code,
            latency_ms=(time.perf_counter() - timer_started) * 1000,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            total_tokens=usage.get("total_tokens"),
            streaming=streaming,
            error=None,
        )

    def _relay_http_error(
        self,
        exc,
        *,
        event_id,
        started_at,
        timer_started,
        path,
        requested_model,
        streaming,
    ):
        payload = exc.read()
        self.send_response(exc.code)
        self.send_header("X-AI-Stack-Request-ID", event_id)
        self.send_header(
            "Content-Type",
            exc.headers.get("Content-Type", "application/json"),
        )
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.record_event(
            event_id=event_id,
            started_at=started_at,
            method=self.command,
            path=path,
            requested_model=requested_model,
            status_code=exc.code,
            latency_ms=(time.perf_counter() - timer_started) * 1000,
            streaming=streaming,
            error="upstream_http_error",
        )

    def _relay_gateway_error(
        self,
        exc,
        *,
        event_id,
        started_at,
        timer_started,
        path,
        requested_model,
        streaming,
    ):
        payload = json.dumps({
            "error": "gateway_upstream_error",
            "detail": str(exc),
        }).encode("utf-8")
        self.send_response(502)
        self.send_header("X-AI-Stack-Request-ID", event_id)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.record_event(
            event_id=event_id,
            started_at=started_at,
            method=self.command,
            path=path,
            requested_model=requested_model,
            status_code=502,
            latency_ms=(time.perf_counter() - timer_started) * 1000,
            streaming=streaming,
            error=str(exc),
        )

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def fetch_upstream_models(base_url, api_key, timeout=2):
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/models",
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def build_usage_pipeline(config):
    analytics = config["analytics"]
    usage_store = get_usage_store_adapter(analytics["provider"])
    usage_exporter = get_usage_export_adapter(
        analytics.get("export_provider", "disabled")
    )
    pipeline = UsagePipeline(
        config=config,
        usage_store=usage_store,
        usage_exporter=usage_exporter,
    )
    return usage_store, pipeline


def create_gateway_server(config, model_identity=None):
    """
    Bind the gateway.

    Passing model_identity skips the GPU deployment planner. Server mode
    calls this with model_identity left empty, which keeps the old startup.
    """

    if model_identity is None:
        plan = build_initial_plan()
        model_identity = build_model_identity(plan, config)

    usage_store, usage_pipeline = build_usage_pipeline(config)
    retention_result = usage_pipeline.apply_retention_if_due(force=True)

    class BoundGatewayHandler(GatewayHandler):
        pass

    BoundGatewayHandler.gateway_config = config
    BoundGatewayHandler.model_identity = model_identity
    BoundGatewayHandler.usage_store = usage_store
    BoundGatewayHandler.usage_pipeline = usage_pipeline

    network = config["network"]
    server = ReusableThreadingHTTPServer(
        (network["api_host"], int(network["api_port"])),
        BoundGatewayHandler,
    )
    return server, retention_result


def run_server():
    config = load_config()
    server, retention_result = create_gateway_server(config)
    analytics = config["analytics"]
    network = config["network"]
    host = network["api_host"]
    port = network["api_port"]

    print("Analytics retention:", retention_result, flush=True)
    print(f"AI Gateway listening on http://{host}:{port}", flush=True)
    print(
        "Usage analytics:",
        analytics["provider"] if analytics["enabled"] else "disabled",
        flush=True,
    )
    if gateway_api_key(config):
        print("API key: required", flush=True)

    server.serve_forever()


if __name__ == "__main__":
    run_server()
