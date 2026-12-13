"""Report whether this machine can run the lightweight plugin."""

from core.hardware import inspect_hardware
from local_ai_stack.backends import binary_available, detect


SUPPORTED_SYSTEMS = {"Linux", "Darwin"}


def build_doctor_report(hardware=None, backend=None, *, probe=True):
    if hardware is None:
        hardware = inspect_hardware()
    if probe and backend is None:
        backend = detect()

    system = hardware.get("operating_system")
    compute = hardware.get("compute") or {}
    supported = system in SUPPORTED_SYSTEMS
    return {
        "supported_os": supported,
        "operating_system": system,
        "architecture": hardware.get("architecture"),
        "cpu_model": hardware.get("cpu_model"),
        "cpu_cores": hardware.get("cpu_cores"),
        "ram_total_gb": hardware.get("ram_total_gb"),
        "compute": compute,
        "binaries": {
            "ollama": binary_available("ollama"),
            "llama-server": binary_available("llama-server"),
        },
        "backend": None if backend is None else {
            "kind": backend.kind,
            "base_url": backend.base_url,
            "models": list(backend.models),
        },
        "ready": supported,
    }


def format_doctor_report(report):
    compute = report["compute"] or {}
    backend = report["backend"]
    lines = [
        "Local AI Stack doctor",
        "---------------------",
        f"Operating system: {report['operating_system']} ({report['architecture']})",
        f"CPU:              {report['cpu_model']}",
        f"CPU cores:        {report['cpu_cores']}",
        f"System RAM:       {report['ram_total_gb']:.1f} GB",
        f"Recommended run:  {compute.get('recommended_backend', 'cpu')}",
    ]
    if compute.get("cpu_only"):
        lines.append(
            "GPU:              none detected. CPU fallback is available. "
            "Ollama and llama.cpp run on CPU; expect lower speed than a GPU."
        )
    elif compute.get("apple_silicon"):
        lines.append("GPU:              Apple Silicon. llama.cpp can use Metal.")
    elif compute.get("nvidia_gpu"):
        lines.append("GPU:              NVIDIA. Server mode (vLLM) can use it too.")

    lines.append(
        "ollama binary:    "
        + ("found" if report["binaries"]["ollama"] else "not on PATH")
    )
    lines.append(
        "llama-server:     "
        + ("found" if report["binaries"]["llama-server"] else "not on PATH")
    )
    if backend is None:
        lines.append("Backend:          not running")
        lines.append("Install Ollama (https://ollama.com/download) or llama.cpp")
        lines.append("(https://github.com/ggml-org/llama.cpp), then run `local-ai-stack serve`.")
    else:
        models = ", ".join(backend["models"]) or "(none listed)"
        lines.append(f"Backend:          {backend['kind']} at {backend['base_url']}")
        lines.append(f"Models:           {models}")

    if report["ready"]:
        lines.append("Result:           this operating system is supported.")
    else:
        lines.append(
            "Result:           native support is Linux and macOS. "
            "This operating system is not a target of the plugin."
        )
    return "\n".join(lines)
