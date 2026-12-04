import ctypes
import http.client
import json
import shutil
import time
from ctypes import wintypes
from pathlib import Path

from .minutes import MODEL


class MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("total_physical", ctypes.c_uint64),
        ("available_physical", ctypes.c_uint64),
        ("total_page", ctypes.c_uint64),
        ("available_page", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64),
        ("available_virtual", ctypes.c_uint64),
        ("extended_virtual", ctypes.c_uint64),
    ]


def system_status(runtime: Path, root: Path) -> dict:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    memory = MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    memory_available = kernel.GlobalMemoryStatusEx(ctypes.byref(memory)) != 0

    def cpu_times():
        fields = [wintypes.FILETIME() for _ in range(3)]
        if not kernel.GetSystemTimes(*(ctypes.byref(value) for value in fields)):
            return None
        return [(value.dwHighDateTime << 32) | value.dwLowDateTime for value in fields]

    first = cpu_times()
    time.sleep(0.2)
    last = cpu_times()
    cpu_percent = None
    if first and last:
        idle, kernel_time, user_time = [end - start for start, end in zip(first, last, strict=True)]
        total = kernel_time + user_time
        if total:
            cpu_percent = round(100 * (total - idle) / total)

    local = http.client.HTTPConnection("127.0.0.1", 11434, timeout=2)
    ollama = False
    try:
        local.request("GET", "/api/tags")
        response = local.getresponse()
        if response.status == 200:
            tags = json.loads(response.read(262_145))
            ollama = any(model.get("name") == MODEL for model in tags.get("models", []))
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        local.close()

    return {
        "cpu_percent": cpu_percent,
        "ram_available_bytes": memory.available_physical if memory_available else None,
        "free_bytes": shutil.disk_usage(root).free,
        "ollama_model": MODEL,
        "ollama_ready": ollama,
        "whisper_cache_present": any((runtime / "models" / "whisper").glob("**/model.bin")),
        "data_root": str(root),
    }
