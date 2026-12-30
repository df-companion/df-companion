from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
import threading
import time

UI_SPIKE_THRESHOLD_MS = 50.0
OCR_SPIKE_THRESHOLD_MS = 800.0


@dataclass(frozen=True, slots=True)
class PerfSnapshot:
    cpu_percent: float = 0.0
    last_ocr_ms: float = 0.0
    max_ocr_ms: float = 0.0
    last_ui_ms: float = 0.0
    max_ui_ms: float = 0.0
    spike_count: int = 0


class PerfMonitor:
    """Zero-dependency rolling CPU, OCR latency, and UI spike tracker."""

    def __init__(
        self,
        *,
        window_size: int = 60,
        ui_spike_ms: float = UI_SPIKE_THRESHOLD_MS,
        ocr_spike_ms: float = OCR_SPIKE_THRESHOLD_MS,
    ) -> None:
        self._lock = threading.Lock()
        self._ui_spike_ms = float(ui_spike_ms)
        self._ocr_spike_ms = float(ocr_spike_ms)
        self._ocr_samples: deque[float] = deque(maxlen=max(1, int(window_size)))
        self._ui_samples: deque[float] = deque(maxlen=max(1, int(window_size)))
        self._last_ocr_ms: float = 0.0
        self._max_ocr_ms: float = 0.0
        self._last_ui_ms: float = 0.0
        self._max_ui_ms: float = 0.0
        self._spike_count: int = 0
        self._last_cpu_t: float = time.process_time()
        self._last_wall_t: float = time.perf_counter()
        self._cpu_percent: float = 0.0
        self._cpu_count: int = max(1, os.cpu_count() or 1)

    def record_ocr_ms(self, ms: float) -> bool:
        val = max(0.0, float(ms))
        is_spike = val >= self._ocr_spike_ms
        with self._lock:
            self._ocr_samples.append(val)
            self._last_ocr_ms = val
            if val > self._max_ocr_ms:
                self._max_ocr_ms = val
            if is_spike:
                self._spike_count += 1
        return is_spike

    def record_ui_ms(self, ms: float) -> bool:
        val = max(0.0, float(ms))
        is_spike = val >= self._ui_spike_ms
        with self._lock:
            self._ui_samples.append(val)
            self._last_ui_ms = val
            if val > self._max_ui_ms:
                self._max_ui_ms = val
            if is_spike:
                self._spike_count += 1
        return is_spike

    def sample_cpu(self) -> float:
        now_wall = time.perf_counter()
        now_cpu = time.process_time()
        with self._lock:
            wall_dt = now_wall - self._last_wall_t
            if wall_dt >= 1.0:
                cpu_dt = max(0.0, now_cpu - self._last_cpu_t)
                pct = (cpu_dt / wall_dt) * 100.0 / self._cpu_count
                self._cpu_percent = max(0.0, min(100.0, pct))
                self._last_wall_t = now_wall
                self._last_cpu_t = now_cpu
            return self._cpu_percent

    def snapshot(self) -> PerfSnapshot:
        cpu = self.sample_cpu()
        with self._lock:
            return PerfSnapshot(
                cpu_percent=round(cpu, 2),
                last_ocr_ms=round(self._last_ocr_ms, 1),
                max_ocr_ms=round(self._max_ocr_ms, 1),
                last_ui_ms=round(self._last_ui_ms, 1),
                max_ui_ms=round(self._max_ui_ms, 1),
                spike_count=self._spike_count,
            )

    def format_compact(self) -> str:
        s = self.snapshot()
        return (
            f"App CPU: {s.cpu_percent:.1f}% | "
            f"OCR: {s.last_ocr_ms:.0f}ms (max {s.max_ocr_ms:.0f}ms) | "
            f"UI: {s.last_ui_ms:.1f}ms | "
            f"Spikes: {s.spike_count}"
        )
