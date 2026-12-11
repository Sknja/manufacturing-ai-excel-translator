import ctypes
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


GIB = 1024**3
GPU = 1
IGPU = 2


@dataclass(frozen=True)
class GraphicsDevice:
    index: int
    name: str
    free: int
    integrated: bool


def preferred_gpu(devices, model_bytes, allow_integrated):
    # Reserve room for 4096 tokens of KV cache, activations and allocator overhead.
    required = model_bytes + int(1.6 * GIB)
    dedicated = [device for device in devices if not device.integrated]
    candidates = dedicated or ([device for device in devices if device.integrated] if allow_integrated else [])
    return max((device for device in candidates if device.free >= required),
               key=lambda device: device.free, default=None)


def bind(lib, name, args, result):
    function = getattr(lib, f"ggml_backend_{name}")
    function.argtypes = args
    function.restype = result
    return function


@lru_cache(maxsize=1)
def vulkan_devices():
    if sys.platform != "win32":
        return None
    runtime = Path(sys.executable).resolve().parent
    plugin = runtime / "accelerators" / "ggml-vulkan.dll"
    if not plugin.is_file():
        return None
    try:
        # The installed display driver provides the Vulkan loader.
        ctypes.WinDLL("vulkan-1.dll")
        library = runtime / "Lib/site-packages/llama_cpp/lib"
        ggml = ctypes.CDLL(str(library / "ggml.dll"))
        backend = bind(ggml, "load", [ctypes.c_char_p], ctypes.c_void_p)(str(plugin).encode("utf-8"))
        ggml_base = ctypes.CDLL(str(library / "ggml-base.dll"))
    except (AttributeError, OSError):
        return None
    if not backend:
        return None
    return ggml_base, backend


def detect_gpu(model_bytes, allow_integrated=False):
    device_registry = vulkan_devices()
    if not device_registry:
        return None
    ggml, backend = device_registry
    count = bind(ggml, "reg_dev_count", [ctypes.c_void_p], ctypes.c_size_t)
    get_device = bind(ggml, "reg_dev_get", [ctypes.c_void_p, ctypes.c_size_t], ctypes.c_void_p)
    device_type = bind(ggml, "dev_type", [ctypes.c_void_p], ctypes.c_int)
    description = bind(ggml, "dev_description", [ctypes.c_void_p], ctypes.c_char_p)
    ref = ctypes.POINTER(ctypes.c_size_t)
    memory = bind(ggml, "dev_memory", [ctypes.c_void_p, ref, ref], None)
    devices = {GPU: [], IGPU: []}
    for index in range(count(backend)):
        handle = get_device(backend, index)
        kind = device_type(handle)
        if kind in devices:
            free, total = ctypes.c_size_t(), ctypes.c_size_t()
            memory(handle, ctypes.byref(free), ctypes.byref(total))
            label = (description(handle) or b"Vulkan").decode("utf-8", errors="replace")
            devices[kind].append(GraphicsDevice(len(devices[kind]), label, free.value, kind == IGPU))
    return preferred_gpu(devices[GPU] + devices[IGPU], model_bytes, allow_integrated)
