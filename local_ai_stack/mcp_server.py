"""Minimal MCP server over stdio. No extra packages."""

import json

from local_ai_stack.agent_info import build_agent_info
from local_ai_stack.backends import detect
from local_ai_stack.config import endpoint_url, load_plugin_config
from gateway_service.rewrite import model_alias
from gateway_service.server import gateway_api_key


SUPPORTED_PROTOCOLS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
}

TOOLS = (
    {
        "name": "local_ai_status",
        "description": (
            "Report the local AI endpoint, whether the gateway and a backend "
            "are up, and the machine's CPU or GPU recommendation."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "local_ai_models",
        "description": "List models from the local gateway, or from the backend if the gateway is not running.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "local_ai_chat",
        "description": "Send one non-streaming chat completion to the local endpoint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "A single user message.",
                },
                "messages": {
                    "type": "array",
                    "description": "OpenAI-style messages. Used instead of message when set.",
                },
                "model": {
                    "type": "string",
                    "description": "Model id. Defaults to the local-llm alias.",
                },
            },
        },
    },
)


def tool_result(payload, *, is_error=False):
    return {
        "content": [{
            "type": "text",
            "text": payload if isinstance(payload, str) else json.dumps(payload, indent=2),
        }],
        "isError": is_error,
    }


class LiveServices:
    def __init__(self, config=None, opener=None):
        self.config = config if config is not None else load_plugin_config()
        self.opener = opener

    def status(self):
        info = build_agent_info(self.config, probe=True)
        info["gateway_live"] = _gateway_live(self.config, self.opener)
        return info

    def models(self):
        config = self.config
        key = gateway_api_key(config)
        if _gateway_live(config, self.opener):
            url = endpoint_url(config) + "/models"
            return _get_json(url, key, self.opener)
        backend = detect(timeout=float((config.get("plugin") or {}).get("probe_timeout_seconds", 0.4)))
        if backend is None:
            raise RuntimeError(
                "No local AI backend is running. Start one, then run `local-ai-stack serve`."
            )
        return _get_json(backend.openai_base_url + "/models", None, self.opener)

    def chat(self, arguments):
        arguments = arguments or {}
        messages = arguments.get("messages")
        if not messages:
            message = arguments.get("message")
            if not message:
                raise RuntimeError("Pass message or messages.")
            messages = [{"role": "user", "content": message}]
        model = arguments.get("model") or model_alias(self.config)
        body = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        key = gateway_api_key(self.config)
        if _gateway_live(self.config, self.opener):
            url = endpoint_url(self.config) + "/chat/completions"
            return _post_json(url, body, key, self.opener)
        backend = detect(timeout=float((self.config.get("plugin") or {}).get("probe_timeout_seconds", 0.4)))
        if backend is None:
            raise RuntimeError(
                "No local AI backend is running. Start one, then run `local-ai-stack serve`."
            )
        return _post_json(
            backend.openai_base_url + "/chat/completions",
            body,
            None,
            self.opener,
        )


def handle_rpc(message, services):
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid request")
    method = message.get("method")
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    request_id = message.get("id")
    if method == "initialize":
        params = message.get("params") or {}
        version = params.get("protocolVersion")
        if version not in SUPPORTED_PROTOCOLS:
            version = "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "local-ai-stack", "version": "0.2.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": list(TOOLS)}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name == "local_ai_status":
                payload = services.status()
            elif name == "local_ai_models":
                payload = services.models()
            elif name == "local_ai_chat":
                payload = services.chat(arguments)
            else:
                return _error(request_id, -32602, f"Unknown tool: {name}")
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": tool_result(str(exc), is_error=True),
            }
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": tool_result(payload),
        }
    return _error(request_id, -32601, f"Method not found: {method}")


def serve_stdio(stdin, stdout, services=None):
    if services is None:
        services = LiveServices()
    while True:
        message = read_message(stdin)
        if message is None:
            return
        response = handle_rpc(message, services)
        if response is not None:
            write_message(stdout, response)


def read_message(stream):
    headers = {}
    while True:
        line = stream.readline()
        if line == b"":
            return None
        if line in (b"\r\n", b"\n"):
            break
        if b":" not in line:
            continue
        name, value = line.split(b":", 1)
        headers[name.decode("ascii", "replace").lower()] = value.strip().decode("ascii", "replace")
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        return None
    if length <= 0:
        return None
    body = stream.read(length)
    if len(body) < length:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except json.JSONDecodeError:
        return None


def write_message(stream, payload):
    body = json.dumps(payload).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    stream.write(header)
    stream.write(body)
    stream.flush()


def _error(request_id, code, message):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _root_from_endpoint(endpoint):
    if endpoint.endswith("/v1"):
        return endpoint[:-3]
    return endpoint.rstrip("/")


def _gateway_live(config, opener):
    url = _root_from_endpoint(endpoint_url(config)) + "/live"
    try:
        _get_json(url, None, opener, timeout=0.4)
    except Exception:
        return False
    return True


def _open(request, timeout, opener):
    if opener is not None:
        return opener(request, timeout)
    import urllib.request
    return urllib.request.urlopen(request, timeout=timeout)


def _get_json(url, api_key, opener, timeout=30):
    import urllib.request
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    with _open(request, timeout, opener) as response:
        return json.loads(response.read().decode("utf-8"))


def _post_json(url, body, api_key, opener, timeout=120):
    import urllib.request
    data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with _open(request, timeout, opener) as response:
        return json.loads(response.read().decode("utf-8"))
