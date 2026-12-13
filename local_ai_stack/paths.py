import os
from pathlib import Path


def package_dir():
    return Path(__file__).resolve().parent


def packaged_defaults_path():
    return package_dir() / "config_defaults.toml"


def config_home():
    override = os.environ.get("XDG_CONFIG_HOME")
    if override:
        return Path(override)
    return Path.home() / ".config"


def user_config_path():
    return config_home() / "local-ai-stack" / "config.toml"


def data_home():
    override = os.environ.get("XDG_DATA_HOME")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share"


def default_data_root():
    return data_home() / "local-ai-stack"
