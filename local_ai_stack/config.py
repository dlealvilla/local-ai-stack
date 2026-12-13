"""Plugin configuration. Separate from the GPU stack's config/defaults.toml."""

import os
import tomllib
from pathlib import Path

from local_ai_stack.paths import (
    default_data_root,
    packaged_defaults_path,
    user_config_path,
)


def deep_merge(base, override):
    merged = dict(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_toml(path):
    with Path(path).open("rb") as handle:
        return tomllib.load(handle)


def load_plugin_config(path=None):
    """
    Resolution order:
    1. explicit path, or LOCAL_AI_STACK_CONFIG
    2. packaged lightweight defaults, with ~/.config/local-ai-stack/config.toml
       merged on top when that file exists

    This does not read config/defaults.toml. That file belongs to server mode.
    """

    explicit = path or os.environ.get("LOCAL_AI_STACK_CONFIG")
    if explicit:
        config_path = Path(explicit)
        if not config_path.is_file():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")
        config = load_toml(config_path)
    else:
        config = load_toml(packaged_defaults_path())
        user_path = user_config_path()
        if user_path.is_file():
            config = deep_merge(config, load_toml(user_path))

    platform = config.setdefault("platform", {})
    if not str(platform.get("data_root") or "").strip():
        platform["data_root"] = str(default_data_root())
    return config


def endpoint_url(config):
    network = config["network"]
    return f"http://{network['api_host']}:{network['api_port']}/v1"
