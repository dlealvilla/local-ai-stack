"""Request-body adjustments that stay off unless the plugin config asks."""

import json


COMPLETION_PATHS = (
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/responses",
)

REWRITE_PATHS = COMPLETION_PATHS + (
    "/v1/embeddings",
)


def model_alias(config):
    name = ((config.get("inference") or {}).get("served_model_name") or "")
    name = str(name).strip()
    return name or "local-llm"


def upstream_model_name(config):
    return str((config.get("inference") or {}).get("upstream_model") or "").strip()


def gateway_flag(config, key):
    gateway = config.get("gateway") or {}
    return bool(gateway.get(key, False))


def prepare_proxy_body(body, path, config):
    """
    Return (body, requested_model, streaming).

    The original body is kept unless an explicit plugin setting applies.
    Server mode leaves `upstream_model` empty and `request_usage_on_stream`
    unset, so chat requests are forwarded unchanged.
    """

    path_only = path.split("?", 1)[0]
    if not body:
        return body, None, False

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return body, None, False

    if not isinstance(payload, dict):
        return body, None, False

    requested_model = payload.get("model")
    streaming = bool(payload.get("stream", False))
    changed = False

    upstream_model = upstream_model_name(config)
    if (
        upstream_model
        and path_only in REWRITE_PATHS
        and requested_model in (None, "", model_alias(config))
    ):
        payload["model"] = upstream_model
        changed = True

    if (
        streaming
        and path_only in COMPLETION_PATHS
        and gateway_flag(config, "request_usage_on_stream")
    ):
        options = payload.get("stream_options")
        if not isinstance(options, dict):
            payload["stream_options"] = {"include_usage": True}
            changed = True
        elif "include_usage" not in options:
            options["include_usage"] = True
            changed = True

    if not changed:
        return body, requested_model, streaming

    rewritten = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return rewritten, requested_model, streaming
