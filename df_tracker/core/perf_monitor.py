from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import os
import threading
import time
from typing import Optional

UI_SPIKE_THRESHOLD_MS = 50.0
OCR_SPIKE_THRESHOLD_MS = 800.0
APP_CPU_SPIKE_THRESHOLD = 15.0

VERDICT_NOT_APP = "Not DF Companion"
VERDICT_APP_SPIKE = "App Spike"


@dataclass(frozen=True, slots=True)
class PerfSnapshot:
    cpu_percent: float = 0.0
    last_ocr_ms: float = 0.0
    max_ocr_ms: float = 0.0
    last_ui_ms: float = 0.0
    max_ui_ms: float = 0.0
    spike_count: int = 0


@dataclass(frozen=True, slots=True)
class PerfSample:
    timestamp: float
    elapsed_seconds: float
    cpu_percent: float
    memory_mb: float
    ocr_ms: float
    ui_ms: float
    is_app_spike: bool
    verdict: str


@dataclass(frozen=True, slots=True)
class SpikeEvent:
    timestamp: float
    elapsed_seconds: float
    kind: str
    cpu_percent: float
    memory_mb: float
    ocr_ms: float
    ui_ms: float
    verdict: str
    detail: str


class PerfMonitor:
    """Zero-dependency rolling CPU, RAM, OCR latency, and UI spike tracker."""

    def __init__(
        self,
        *,
        window_size: int = 60,
        history_size: int = 600,
        max_spikes: int = 200,
        ui_spike_ms: float = UI_SPIKE_THRESHOLD_MS,
        ocr_spike_ms: float = OCR_SPIKE_THRESHOLD_MS,
        app_cpu_spike_pct: float = APP_CPU_SPIKE_THRESHOLD,
    ) -> None:
        self._lock = threading.Lock()
        self._ui_spike_ms = float(ui_spike_ms)
        self._ocr_spike_ms = float(ocr_spike_ms)
        self._app_cpu_spike_pct = float(app_cpu_spike_pct)
        self._ocr_samples: deque[float] = deque(maxlen=max(1, int(window_size)))
        self._ui_samples: deque[float] = deque(maxlen=max(1, int(window_size)))
        self._history: deque[PerfSample] = deque(maxlen=max(1, int(history_size)))
        self._spikes: deque[SpikeEvent] = deque(maxlen=max(1, int(max_spikes)))
        self._last_ocr_ms: float = 0.0
        self._max_ocr_ms: float = 0.0
        self._last_ui_ms: float = 0.0
        self._max_ui_ms: float = 0.0
        self._spike_count: int = 0
        self._last_cpu_t: float = time.process_time()
        self._last_wall_t: float = time.perf_counter()
        self._cpu_percent: float = 0.0
        self._cpu_count: int = max(1, os.cpu_count() or 1)

    def _is_app_over_threshold(self, cpu: float, ocr_ms: float, ui_ms: float) -> bool:
        return (
            cpu >= self._app_cpu_spike_pct
            or ocr_ms >= self._ocr_spike_ms
            or ui_ms >= self._ui_spike_ms
        )

    @staticmethod
    def _format_detail(cpu: float, memory_mb: float, ocr_ms: float, ui_ms: float) -> str:
        return (
            f"App CPU {cpu:.1f}% · RAM {memory_mb:.0f} MB · "
            f"OCR {ocr_ms:.0f}ms · UI {ui_ms:.1f}ms"
        )

    def record_ocr_ms(
        self,
        ms: float,
        *,
        elapsed_seconds: float = 0.0,
        memory_mb: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> bool:
        raw = float(ms)
        val = raw if math.isfinite(raw) and raw > 0.0 else 0.0
        is_spike = val >= self._ocr_spike_ms
        now_ts = time.time() if timestamp is None else float(timestamp)
        with self._lock:
            self._ocr_samples.append(val)
            self._last_ocr_ms = val
            if val > self._max_ocr_ms:
                self._max_ocr_ms = val
            if is_spike:
                self._spike_count += 1
                self._spikes.append(
                    SpikeEvent(
                        timestamp=now_ts,
                        elapsed_seconds=max(0.0, float(elapsed_seconds)),
                        kind="OCR",
                        cpu_percent=round(self._cpu_percent, 2),
                        memory_mb=round(max(0.0, float(memory_mb)), 1),
                        ocr_ms=round(val, 1),
                        ui_ms=round(self._last_ui_ms, 1),
                        verdict=VERDICT_APP_SPIKE,
                        detail=self._format_detail(
                            self._cpu_percent, memory_mb, val, self._last_ui_ms
                        ),
                    )
                )
        return is_spike

    def record_ui_ms(
        self,
        ms: float,
        *,
        elapsed_seconds: float = 0.0,
        memory_mb: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> bool:
        raw = float(ms)
        val = raw if math.isfinite(raw) and raw > 0.0 else 0.0
        is_spike = val >= self._ui_spike_ms
        now_ts = time.time() if timestamp is None else float(timestamp)
        with self._lock:
            self._ui_samples.append(val)
            self._last_ui_ms = val
            if val > self._max_ui_ms:
                self._max_ui_ms = val
            if is_spike:
                self._spike_count += 1
                self._spikes.append(
                    SpikeEvent(
                        timestamp=now_ts,
                        elapsed_seconds=max(0.0, float(elapsed_seconds)),
                        kind="UI",
                        cpu_percent=round(self._cpu_percent, 2),
                        memory_mb=round(max(0.0, float(memory_mb)), 1),
                        ocr_ms=round(self._last_ocr_ms, 1),
                        ui_ms=round(val, 1),
                        verdict=VERDICT_APP_SPIKE,
                        detail=self._format_detail(
                            self._cpu_percent, memory_mb, self._last_ocr_ms, val
                        ),
                    )
                )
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

    def sample_tick(
        self,
        elapsed_seconds: float,
        *,
        memory_mb: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> PerfSample:
        cpu = self.sample_cpu()
        now_ts = time.time() if timestamp is None else float(timestamp)
        mem = round(max(0.0, float(memory_mb)), 1)
        with self._lock:
            ocr_ms = self._last_ocr_ms
            ui_ms = self._last_ui_ms
            is_app_spike = self._is_app_over_threshold(cpu, ocr_ms, ui_ms)
            verdict = VERDICT_APP_SPIKE if is_app_spike else VERDICT_NOT_APP
            sample = PerfSample(
                timestamp=now_ts,
                elapsed_seconds=max(0.0, float(elapsed_seconds)),
                cpu_percent=round(cpu, 2),
                memory_mb=mem,
                ocr_ms=round(ocr_ms, 1),
                ui_ms=round(ui_ms, 1),
                is_app_spike=is_app_spike,
                verdict=verdict,
            )
            self._history.append(sample)
            return sample

    def mark_external_lag(
        self,
        elapsed_seconds: float,
        *,
        memory_mb: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> SpikeEvent:
        cpu = self.sample_cpu()
        now_ts = time.time() if timestamp is None else float(timestamp)
        mem = round(max(0.0, float(memory_mb)), 1)
        with self._lock:
            ocr_ms = self._last_ocr_ms
            ui_ms = self._last_ui_ms
            is_app_spike = self._is_app_over_threshold(cpu, ocr_ms, ui_ms)
            verdict = VERDICT_APP_SPIKE if is_app_spike else VERDICT_NOT_APP
            event = SpikeEvent(
                timestamp=now_ts,
                elapsed_seconds=max(0.0, float(elapsed_seconds)),
                kind="User Lag",
                cpu_percent=round(cpu, 2),
                memory_mb=mem,
                ocr_ms=round(ocr_ms, 1),
                ui_ms=round(ui_ms, 1),
                verdict=verdict,
                detail=self._format_detail(cpu, mem, ocr_ms, ui_ms),
            )
            self._spikes.append(event)
            return event

    def history(self) -> list[PerfSample]:
        with self._lock:
            return list(self._history)

    def spikes(self) -> list[SpikeEvent]:
        with self._lock:
            return list(self._spikes)

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
            self._spikes.clear()
            self._spike_count = 0
            self._max_ocr_ms = 0.0
            self._max_ui_ms = 0.0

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
