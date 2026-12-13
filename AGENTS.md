# Local AI Stack

Notes for coding agents working in this repository. For an app that needs a local model, see the README section "For AI agents and apps".

## Two paths

1. Lightweight plugin (`local-ai-stack`). Detects Ollama, LM Studio, or llama.cpp's `llama-server` and fronts it with `gateway_service`. CPU is enough on Linux and macOS. This is the path to offer when a project needs an AI API.
2. Server mode (`./ai`). Linux with an NVIDIA GPU, vLLM, Open WebUI, and LibreChat. Do not remove or break this path. `config/defaults.toml` is its config. The plugin does not read that file.

## Commands

From the repo root, with Python 3.12+:

```bash
python3 -m pip install -e .
python3 -m unittest discover -s tests -v
local-ai-stack doctor
local-ai-stack agent-info --json
```

`local-ai-stack serve` needs a running Ollama or llama-server. With neither, it exits 1 and prints where it looked. `local-ai-stack serve --no-start --upstream http://127.0.0.1:9` is a fast failure check. `local-ai-stack mcp` speaks MCP on stdio. `local-ai-stack init-agent --path <project>` writes agent instructions into another project, not into this repo's own files.

Server mode stays `./ai inspect`, `plan`, `preflight`, `prepare`, `start`, `stop`.

## Changing the gateway

`gateway_service/server.py` is shared.

- With no API key, no `upstream_base_url`, no `upstream_model`, and no `request_usage_on_stream` / `serve_model_list`, requests still go to `inference_host:inference_port` and bodies are not rewritten.
- `LOCAL_AI_API_KEY` turns on bearer auth. `/live` stays open.
- Streamed usage is parsed whenever the backend sends it. The plugin config asks for `include_usage`. Server mode does not, unless that flag is set.
- Do not log API keys.

## Layout

- `local_ai_stack/` plugin CLI, detection, MCP, agent-file writer, packaged defaults
- `core/` and `adapters/` shared control plane. Hardware `gpus` stays NVIDIA-only. `compute` is the plugin's CPU / Metal / CUDA hint
- `tests/` stdlib `unittest`. New tests go in new files

## Limits

The default model is small (`qwen3:0.6b`). Tool calling and tokens per second are not guaranteed. PyPI, npm, container registries, and the MCP registry are not published from this tree yet. Do not create releases or tags as part of routine work.
