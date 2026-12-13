import platform
import os
import subprocess
import shutil


def get_total_ram_gb():
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        physical_pages = os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, AttributeError):
        page_size = 0
        physical_pages = 0

    if page_size and physical_pages:
        return (page_size * physical_pages) / (1024 ** 3)

    if platform.system() == "Darwin":
        memsize = _sysctl("hw.memsize")
        if memsize.isdigit():
            return int(memsize) / (1024 ** 3)

    return 0.0


def cpu_model_from_proc(text):
    for line in text.splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return None


def _sysctl(name):
    try:
        result = subprocess.run(
            ["sysctl", "-n", name],
            capture_output=True,
            text=True,
            check=True,
            timeout=2,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def get_cpu_model():
    if platform.system() == "Darwin":
        brand = _sysctl("machdep.cpu.brand_string")
        if brand:
            return brand

    try:
        with open("/proc/cpuinfo", "r") as f:
            model = cpu_model_from_proc(f.read())
    except OSError:
        model = None

    if model:
        return model

    return platform.processor() or "Unknown"


def build_compute_profile(operating_system, architecture, gpus):
    """
    Accelerator hint for the lightweight plugin.

    `gpus` stays NVIDIA-only so the vLLM planner does not treat
    Apple Silicon unified memory as a CUDA device.
    """

    apple_silicon = (
        operating_system == "Darwin"
        and architecture in {"arm64", "aarch64"}
    )
    nvidia = bool(gpus)

    if nvidia:
        recommended = "cuda"
    elif apple_silicon:
        recommended = "metal"
    else:
        recommended = "cpu"

    return {
        "apple_silicon": apple_silicon,
        "nvidia_gpu": nvidia,
        "cpu_only": recommended == "cpu",
        "recommended_backend": recommended,
    }


def get_nvidia_gpus():
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits"
            ],
            capture_output=True,
            text=True,
            check=True
        )

        gpus = []

        for line in result.stdout.strip().splitlines():
            name, total_mb, free_mb = [
                item.strip() for item in line.split(",", 2)
            ]

            gpus.append({
                "vendor": "nvidia",
                "name": name,
                "vram_total_gb": float(total_mb) / 1024,
                "vram_free_gb": float(free_mb) / 1024
            })

        return gpus

    except (FileNotFoundError, subprocess.CalledProcessError):
        return []


def get_storage(path=None):
    explicit = path is not None or "AI_DATA_ROOT" in os.environ
    if path is None:
        path = os.environ.get("AI_DATA_ROOT", "/workspace")

    # The historical default is /workspace. Laptops and CI runners do not
    # have that directory, and doctor / agent-info must still run.
    if not explicit and not os.path.isdir(path):
        fallback = os.getcwd()
        path = fallback if os.path.isdir(fallback) else os.path.abspath(os.sep)

    total, used, free = shutil.disk_usage(path)

    return {
        "path": path,
        "total_gb": total / (1024 ** 3),
        "used_gb": used / (1024 ** 3),
        "free_gb": free / (1024 ** 3)
    }


def inspect_hardware():
    operating_system = platform.system()
    architecture = platform.machine()
    gpus = get_nvidia_gpus()

    return {
        "operating_system": operating_system,
        "architecture": architecture,
        "cpu_model": get_cpu_model(),
        "cpu_cores": os.cpu_count(),
        "ram_total_gb": get_total_ram_gb(),
        "gpus": gpus,
        "compute": build_compute_profile(
            operating_system,
            architecture,
            gpus,
        ),
        "storage": get_storage()
    }
