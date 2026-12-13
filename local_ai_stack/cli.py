"""Command line for the lightweight local AI plugin."""

import argparse
import json
import os
import sys

from core.hardware import inspect_hardware
from gateway_service.rewrite import model_alias
from gateway_service.server import create_gateway_server
from local_ai_stack import __version__
from local_ai_stack.agent_info import build_agent_info
from local_ai_stack.backends import (
    BackendNotFound,
    choose_upstream_model,
    ensure_backend,
    stop_started_process,
)
from local_ai_stack.config import endpoint_url, load_plugin_config
from local_ai_stack.doctor import build_doctor_report, format_doctor_report
from local_ai_stack.init_agent import init_agent
from local_ai_stack.mcp_server import serve_stdio
from local_ai_stack.paths import default_data_root


def build_parser():
    parser = argparse.ArgumentParser(
        prog="local-ai-stack",
        description=(
            "Local OpenAI-compatible endpoint for apps and agents. "
            "Uses Ollama or llama.cpp when one is available, and keeps "
            "the vLLM server mode in ./ai."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Front a local backend with the gateway")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--upstream", default=None, help="Use this backend URL and do not scan")
    serve.add_argument("--model", default=None, help="Preferred backend model id")
    serve.add_argument("--api-key", default=None, help="Require this bearer token")
    serve.add_argument("--config", default=None, help="TOML config file")
    serve.add_argument(
        "--pull",
        action="store_true",
        help="Ask Ollama or llama-server to download the small default model",
    )
    serve.add_argument(
        "--no-start",
        action="store_true",
        help="Do not start a binary from PATH; only use a server that is already running",
    )
    serve.set_defaults(func=command_serve)

    info = sub.add_parser("agent-info", help="Print endpoint, capabilities, and limits as JSON")
    info.add_argument(
        "--json",
        action="store_true",
        help="Print JSON (this is the default)",
    )
    info.add_argument("--config", default=None)
    info.set_defaults(func=command_agent_info)

    doctor = sub.add_parser("doctor", help="Check whether this machine can run a local backend")
    doctor.set_defaults(func=command_doctor)

    init = sub.add_parser(
        "init-agent",
        help="Write AGENTS.md, a Claude skill, and a Cursor rule into a project",
    )
    init.add_argument("--path", default=".")
    init.set_defaults(func=command_init_agent)

    mcp = sub.add_parser("mcp", help="MCP server on stdio (status, models, chat)")
    mcp.set_defaults(func=command_mcp)
    return parser


def command_serve(args):
    config = load_plugin_config(args.config)
    if args.host:
        config["network"]["api_host"] = args.host
    if args.port is not None:
        config["network"]["api_port"] = args.port
    if args.host and args.host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            "Warning: the gateway is not bound to loopback.",
            file=sys.stderr,
        )
    if args.api_key is not None:
        config["gateway"]["api_key"] = args.api_key
        # The gateway prefers the environment variable when it is set.
        os.environ["LOCAL_AI_API_KEY"] = args.api_key

    plugin = config.get("plugin") or {}
    model = args.model or config["model"]["selection"]
    hardware = inspect_hardware()
    cpu = (hardware.get("compute") or {}).get("recommended_backend") == "cpu"
    log_dir = default_data_root() / "logs"

    try:
        backend, process = ensure_backend(
            upstream=args.upstream,
            start=not args.no_start,
            pull=args.pull,
            model=model,
            llama_repo=plugin.get("default_llama_hf_repo", "Qwen/Qwen3-0.6B-GGUF"),
            llama_port=int(plugin.get("llama_server_port", 8080)),
            cpu=cpu,
            timeout=float(plugin.get("probe_timeout_seconds", 0.4)),
            log_dir=log_dir,
        )
    except BackendNotFound as exc:
        print(str(exc), file=sys.stderr)
        return 1

    upstream_model = choose_upstream_model(backend, model)
    config["gateway"]["upstream_base_url"] = backend.base_url
    config["inference"]["provider"] = backend.kind
    config["inference"]["upstream_model"] = upstream_model
    identity = {
        "logical_name": model_alias(config),
        "model_id": upstream_model,
        "provider": backend.kind,
        "source": {"type": "local", "path": None},
    }

    try:
        server, retention = create_gateway_server(config, identity)
    except OSError as exc:
        stop_started_process(process)
        host = config["network"]["api_host"]
        port = config["network"]["api_port"]
        print(f"Could not listen on {host}:{port}: {exc}", file=sys.stderr)
        print("If that port is in use, pass --port to choose another.", file=sys.stderr)
        return 1

    host, port = server.server_address[0], server.server_address[1]
    config["network"]["api_host"] = host
    config["network"]["api_port"] = port
    key_on = bool((config.get("gateway") or {}).get("api_key"))
    if os.environ.get("LOCAL_AI_API_KEY", "").strip():
        key_on = True

    print("Local AI endpoint", flush=True)
    print(f"  base URL:  http://{host}:{port}/v1", flush=True)
    print(f"  model:     {model_alias(config)} -> {upstream_model}", flush=True)
    print(f"  upstream:  {backend.kind} at {backend.base_url}", flush=True)
    print(f"  auth:      {'on' if key_on else 'off'}", flush=True)
    print(f"  usage log: {config['platform']['data_root']}", flush=True)
    print("Analytics retention:", retention, flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.", flush=True)
    finally:
        server.server_close()
        stop_started_process(process)
    return 0


def command_agent_info(args):
    config = load_plugin_config(args.config)
    info = build_agent_info(config)
    json.dump(info, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def command_doctor(_args):
    report = build_doctor_report()
    print(format_doctor_report(report))
    return 0 if report["ready"] else 1


def command_init_agent(args):
    try:
        files = init_agent(args.path)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for path in files:
        print(path)
    return 0


def command_mcp(_args):
    serve_stdio(sys.stdin.buffer, sys.stdout.buffer)
    return 0


def execute(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    return func(args)


def main(argv=None):
    sys.exit(execute(argv))


if __name__ == "__main__":
    main()
