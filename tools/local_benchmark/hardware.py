from __future__ import annotations

from collections.abc import Callable
import ctypes
from dataclasses import dataclass
import subprocess
import sys
import threading


@dataclass(frozen=True)
class GpuSample:
    """Single GPU telemetry snapshot from nvidia-smi."""

    memory_used_mb: float
    gpu_util_pct: float
    temp_c: float


@dataclass
class HardwareMetrics:
    """Aggregated hardware telemetry collected across a benchmark turn."""

    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_util_avg_pct: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    sample_count: int = 0


def parse_nvidia_smi_csv(raw_output: str) -> GpuSample | None:
    """Parse `memory.used,utilization.gpu,temperature.gpu` CSV output."""
    first_line = next((ln.strip() for ln in raw_output.splitlines() if ln.strip()), "")
    if not first_line:
        return None
    parts = [p.strip() for p in first_line.split(",")]
    if len(parts) < 3:
        return None
    try:
        return GpuSample(
            memory_used_mb=float(parts[0]),
            gpu_util_pct=float(parts[1]),
            temp_c=float(parts[2]),
        )
    except ValueError:
        return None


def query_nvidia_smi() -> GpuSample | None:
    """Query GPU VRAM, utilization, and temperature via nvidia-smi."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_nvidia_smi_csv(proc.stdout)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def query_system_ram_gb() -> float | None:
    """Return used physical system RAM in GiB via Win32 GlobalMemoryStatusEx."""
    if sys.platform != "win32":
        return None
    try:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        if not ok:
            return None
        used_bytes = status.ullTotalPhys - status.ullAvailPhys
        return round(used_bytes / (1024**3), 2)
    except Exception:
        return None


class HardwareSampler:
    """Background daemon sampler collecting GPU VRAM/util/temp and RAM peaks."""

    def __init__(
        self,
        *,
        interval_seconds: float = 2.0,
        gpu_probe: Callable[[], GpuSample | None] = query_nvidia_smi,
        ram_probe: Callable[[], float | None] = query_system_ram_gb,
    ) -> None:
        self.interval_seconds = interval_seconds
        self._gpu_probe = gpu_probe
        self._ram_probe = ram_probe
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._gpu_samples: list[GpuSample] = []
        self._ram_samples: list[float] = []
        self.metrics = HardwareMetrics()

    def _record_once(self) -> None:
        gpu = self._gpu_probe()
        if gpu is not None:
            self._gpu_samples.append(gpu)
        ram = self._ram_probe()
        if ram is not None:
            self._ram_samples.append(ram)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._record_once()

    def __enter__(self) -> HardwareSampler:
        self._record_once()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._record_once()

        sample_count = max(len(self._gpu_samples), len(self._ram_samples))
        if self._gpu_samples:
            self.metrics = HardwareMetrics(
                vram_baseline_mb=round(self._gpu_samples[0].memory_used_mb, 1),
                vram_peak_mb=round(max(s.memory_used_mb for s in self._gpu_samples), 1),
                gpu_util_avg_pct=round(
                    sum(s.gpu_util_pct for s in self._gpu_samples)
                    / len(self._gpu_samples),
                    1,
                ),
                gpu_temp_peak_c=round(max(s.temp_c for s in self._gpu_samples), 1),
                ram_peak_gb=(
                    round(max(self._ram_samples), 2) if self._ram_samples else None
                ),
                sample_count=sample_count,
            )
        else:
            self.metrics = HardwareMetrics(
                ram_peak_gb=(
                    round(max(self._ram_samples), 2) if self._ram_samples else None
                ),
                sample_count=sample_count,
            )
