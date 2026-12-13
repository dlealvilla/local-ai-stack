"""Machine-readable description of the local endpoint."""

from local_ai_stack import __version__
from local_ai_stack.backends import detect
from local_ai_stack.config import endpoint_url, load_plugin_config
from gateway_service.rewrite import model_alias
from gateway_service.server import gateway_api_key


def backend_payload(backend):
    if backend is None:
        return None
    return {
        "kind": backend.kind,
        "base_url": backend.base_url,
        "openai_base_url": backend.openai_base_url,
        "models": list(backend.models),
    }


def build_agent_info(config=None, *, backend=None, hardware=None, probe=True):
    if config is None:
        config = load_plugin_config()
    if hardware is None:
        from core.hardware import inspect_hardware
        hardware = inspect_hardware()
    if probe and backend is None:
        plugin = config.get("plugin") or {}
        backend = detect(timeout=float(plugin.get("probe_timeout_seconds", 0.4)))

    key = gateway_api_key(config) or None
    performance = config.get("performance") or {}
    return {
        "name": "local-ai-stack",
        "version": __version__,
        "endpoint": {
            "base_url": endpoint_url(config),
            "api_key": key,
            "api_key_required": bool(key),
            "api_key_env": "LOCAL_AI_API_KEY",
            "model_alias": model_alias(config),
        },
        "capabilities": {
            "chat_completions": True,
            "streaming": True,
            "models": True,
            "embeddings": "backend-dependent",
            "tool_calling": "backend-dependent",
            "usage_analytics": True,
            "streamed_usage": True,
            "mcp": [
                "local_ai_status",
                "local_ai_models",
                "local_ai_chat",
            ],
        },
        "limits": {
            "context_length": performance.get("context_length"),
            "context_length_source": "config",
            "default_model": (config.get("model") or {}).get("selection"),
            "tokens_per_second": None,
            "cpu_fallback": True,
            "platforms": ["Linux", "macOS"],
            "windows": "not a native target",
            "gpu_required": False,
        },
        "backend": backend_payload(backend),
        "compute": hardware.get("compute"),
        "privacy": (
            "Prompts stay on this machine. The gateway does not send them "
            "to a hosted model API."
        ),
        "server_mode": (
            "vLLM, Open WebUI, and LibreChat remain available through ./ai "
            "on Linux with an NVIDIA GPU."
        ),
    }
