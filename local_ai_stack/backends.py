"""Detect or start Ollama, LM Studio, or llama.cpp's llama-server."""

import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


DEFAULT_CANDIDATES = (
    "http://127.0.0.1:11434",
    "http://127.0.0.1:1234",
    "http://127.0.0.1:8080",
    "http://127.0.0.1:9931",
)

DEFAULT_OLLAMA_MODEL = "qwen3:0.6b"
DEFAULT_LLAMA_REPO = "Qwen/Qwen3-0.6B-GGUF"


class BackendNotFound(RuntimeError):
    """Raised when serve cannot find or start a usable local backend."""


@dataclass
class Backend:
    kind: str
    base_url: str
    models: list = field(default_factory=list)

    @property
    def openai_base_url(self):
        return self.base_url.rstrip("/") + "/v1"


def llama_server_command(repo, port, *, cpu):
    command = [
        "llama-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "-hf",
        repo,
        "--no-mmproj",
    ]
    if cpu:
        command.extend(["-ngl", "0"])
    return command


def ollama_serve_command():
    return ["ollama", "serve"]


def ollama_pull_command(model):
    return ["ollama", "pull", model]


def binary_available(name):
    return shutil.which(name) is not None


def _request_json(url, timeout):
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return response.status, None
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError, ValueError):
        return None, None


def _model_ids(payload):
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, list):
        return []
    ids = []
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            ids.append(str(item["id"]))
    return ids


def _ollama_tag_names(payload):
    if not isinstance(payload, dict):
        return []
    models = payload.get("models")
    if not isinstance(models, list):
        return []
    names = []
    for item in models:
        if isinstance(item, dict) and item.get("name"):
            names.append(str(item["name"]))
    return names


def classify_backend(base_url, *, tags_ok):
    if tags_ok:
        return "ollama"
    port = urlparse(base_url).port
    if port == 11434:
        return "ollama"
    if port == 1234:
        return "lmstudio"
    if port in {8080, 9931}:
        return "llama-server"
    return "openai-compatible"


def probe_url(base_url, timeout=0.4):
    base = base_url.rstrip("/")
    status, payload = _request_json(base + "/v1/models", timeout)
    if status == 200:
        tags_status, _tags = _request_json(base + "/api/tags", timeout)
        return Backend(
            kind=classify_backend(base, tags_ok=tags_status == 200),
            base_url=base,
            models=_model_ids(payload),
        )

    tags_status, tags_payload = _request_json(base + "/api/tags", timeout)
    if tags_status == 200:
        return Backend(
            kind="ollama",
            base_url=base,
            models=_ollama_tag_names(tags_payload),
        )
    return None


def detect(timeout=0.4, candidates=DEFAULT_CANDIDATES):
    found = []
    for base_url in candidates:
        backend = probe_url(base_url, timeout=timeout)
        if backend is not None:
            found.append(backend)
    with_models = [backend for backend in found if backend.models]
    pool = with_models or found
    return pool[0] if pool else None


def choose_upstream_model(backend, preferred):
    if preferred and preferred in backend.models:
        return preferred
    if backend.models:
        return backend.models[0]
    return preferred or ""


def backend_not_found_message(probed, binaries, *, upstream=None, detail=None):
    if upstream:
        first = f"No local AI backend is running at {upstream}."
    else:
        first = "No local AI backend is running."
    lines = [
        first,
        "",
        "Looked for an OpenAI-compatible server at:",
    ]
    for url in probed:
        lines.append(f"  - {url}")
    lines.extend([
        "",
        f"ollama on PATH: {'yes' if binaries.get('ollama') else 'no'}",
        f"llama-server on PATH: {'yes' if binaries.get('llama-server') else 'no'}",
        "",
        "Start one, then run `local-ai-stack serve` again.",
        "CPU-only Linux and macOS are supported. The default model is small "
        f"(Ollama tag {DEFAULT_OLLAMA_MODEL}).",
        "",
        "Ollama: https://ollama.com/download",
        "  ollama serve",
        f"  ollama pull {DEFAULT_OLLAMA_MODEL}",
        "",
        "llama.cpp llama-server: https://github.com/ggml-org/llama.cpp",
        "  llama-server -hf "
        f"{DEFAULT_LLAMA_REPO} --host 127.0.0.1 --port 8080 -ngl 0",
        "",
        "If a binary is already installed, start it and download the default model with:",
        "  local-ai-stack serve --pull",
    ])
    if detail:
        lines.extend(["", detail])
    return "\n".join(lines)


def no_models_message(backend, model):
    return (
        f"The backend at {backend.base_url} ({backend.kind}) is running but has no models.\n"
        f"Pull the default model with `ollama pull {model}` "
        "or run `local-ai-stack serve --pull`."
    )


def spawn_process(command, log_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = log_path.open("ab")
    try:
        return subprocess.Popen(
            command,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        handle.close()


def wait_until_ready(urls, timeout_seconds, probe_timeout, process=None):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            return None
        for url in urls:
            backend = probe_url(url, timeout=probe_timeout)
            if backend is not None:
                return backend
        time.sleep(0.2)
    return None


def _pull_ollama(model, log_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as handle:
        completed = subprocess.run(
            ollama_pull_command(model),
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
        )
    return completed.returncode == 0


def stop_started_process(process):
    """Stop a backend this process started. Already-running servers are left alone."""

    if process is not None and process.poll() is None:
        process.terminate()


def ensure_backend(
    *,
    upstream=None,
    start=True,
    pull=False,
    model=DEFAULT_OLLAMA_MODEL,
    llama_repo=DEFAULT_LLAMA_REPO,
    llama_port=8080,
    cpu=True,
    timeout=0.4,
    log_dir,
    wait_seconds=20,
):
    """
    Return (backend, process_or_none).

    An already running server is used as-is. --pull downloads the default
    model through that backend's own tool. This function does not download
    llama.cpp binaries.
    """

    binaries = {
        "ollama": binary_available("ollama"),
        "llama-server": binary_available("llama-server"),
    }
    probed = (upstream,) if upstream else DEFAULT_CANDIDATES
    log_dir = Path(log_dir)
    process = None
    detail = None

    if upstream:
        backend = probe_url(upstream, timeout=timeout)
        if backend is None:
            raise BackendNotFound(backend_not_found_message(
                probed,
                binaries,
                upstream=upstream,
            ))
    else:
        backend = detect(timeout=timeout)

    if _ollama_needs_pull(backend, model, pull) and binaries["ollama"]:
        log_dir.mkdir(parents=True, exist_ok=True)
        if not _pull_ollama(model, log_dir / "ollama-pull.log"):
            detail = f"`ollama pull {model}` failed. See {log_dir / 'ollama-pull.log'}."
        else:
            refreshed = probe_url(backend.base_url, timeout=timeout)
            if refreshed is not None:
                backend = refreshed

    if backend is not None and backend.models:
        return backend, None

    if upstream:
        raise BackendNotFound(no_models_message(backend, model))

    if not start and not pull:
        if backend is not None:
            raise BackendNotFound(no_models_message(backend, model))
        raise BackendNotFound(backend_not_found_message(
            probed,
            binaries,
            detail=detail,
        ))

    log_dir.mkdir(parents=True, exist_ok=True)

    if binaries["ollama"] and (backend is None or backend.kind != "ollama"):
        process = spawn_process(ollama_serve_command(), log_dir / "ollama.log")
        backend = wait_until_ready(
            ("http://127.0.0.1:11434",),
            wait_seconds,
            timeout,
            process=process,
        )
        if backend is None:
            stop_started_process(process)
            process = None
            detail = f"Tried `ollama serve`. See {log_dir / 'ollama.log'}."
        elif pull and model not in backend.models:
            if not _pull_ollama(model, log_dir / "ollama-pull.log"):
                detail = f"`ollama pull {model}` failed. See {log_dir / 'ollama-pull.log'}."
            else:
                refreshed = probe_url(backend.base_url, timeout=timeout)
                if refreshed is not None:
                    backend = refreshed
        if backend is not None and backend.models:
            return backend, process

    if (
        process is None
        and binaries["llama-server"]
        and (pull or _looks_like_path(model))
    ):
        if _looks_like_path(model):
            command = [
                "llama-server",
                "--host",
                "127.0.0.1",
                "--port",
                str(llama_port),
                "-m",
                model,
            ]
            if cpu:
                command.extend(["-ngl", "0"])
            llama_wait = wait_seconds
        else:
            command = llama_server_command(llama_repo, llama_port, cpu=cpu)
            llama_wait = max(wait_seconds, 600)
        process = spawn_process(command, log_dir / "llama-server.log")
        backend = wait_until_ready(
            (f"http://127.0.0.1:{llama_port}",),
            llama_wait,
            timeout,
            process=process,
        )
        if backend is not None and backend.models:
            return backend, process
        stop_started_process(process)
        process = None
        detail = f"Tried llama-server. See {log_dir / 'llama-server.log'}."

    if backend is not None and not backend.models:
        stop_started_process(process)
        raise BackendNotFound(no_models_message(backend, model))

    stop_started_process(process)
    raise BackendNotFound(backend_not_found_message(
        probed,
        binaries,
        upstream=upstream,
        detail=detail,
    ))


def _ollama_needs_pull(backend, model, pull):
    return bool(
        pull
        and backend is not None
        and backend.kind == "ollama"
        and model not in backend.models
    )


def _looks_like_path(value):
    return bool(value) and ("/" in value or value.endswith(".gguf"))
