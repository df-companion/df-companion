from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable, Mapping, Optional, Protocol, Union

import numpy as np
from PIL import Image

from df_tracker.capture.screen_grabber import (
    DEFAULT_CAPTURE_REGIONS,
    NormalizedRegion,
    ScreenGrabber,
    frame_diff_score,
    preprocess_hud_crop,
    preprocess_loot_crop,
    preprocess_white_hud_crop,
    to_diff_gray,
)
from df_tracker.capture.win32_window import (
    VK_E,
    VK_F,
    VK_LBUTTON,
    VK_T,
    KeyReleasePoller,
    Win32WindowHelper,
    WindowRect,
)
from df_tracker.core.models import (
    CashReading,
    ExpBoostReading,
    LootKind,
    LootReading,
    OutpostSidebarReading,
    XpReading,
)
from df_tracker.core.ocr_parser import (
    has_loot_modal_anchor,
    parse_cash,
    parse_inner_city_boost,
    parse_inner_city_xp,
    parse_loot_popup,
    parse_outpost_sidebar,
)
from df_tracker.core.tracer import SpanTracer


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float
    box: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class OcrResult:
    text: str
    confidence: float
    lines: tuple[OcrLine, ...] = ()


class OcrBackendProtocol(Protocol):
    def read_xp(self, image: Image.Image) -> tuple[Optional[XpReading], OcrResult]: ...

    def read_cash(
        self, image: Image.Image
    ) -> tuple[Optional[CashReading], OcrResult]: ...

    def read_loot(
        self, image: Image.Image
    ) -> tuple[Optional[LootReading], OcrResult]: ...

    def read_exp_boost(
        self, image: Image.Image
    ) -> tuple[Optional[ExpBoostReading], OcrResult]: ...

    def read_outpost_sidebar(
        self, image: Image.Image
    ) -> tuple[Optional[OutpostSidebarReading], OcrResult]: ...


class GrabberProtocol(Protocol):
    def grab_region(
        self, window_rect: WindowRect, region: NormalizedRegion
    ) -> Image.Image: ...

    def close(self) -> None: ...


def _default_rapidocr_factory() -> Any:
    from rapidocr_onnxruntime import RapidOCR

    # By default RapidOCR enlarges the short side to 736px, turning a thin HUD strip into a
    # ~6000px image that takes seconds per read, and it spins every core while the game runs.
    return RapidOCR(
        det_limit_side_len=160,
        det_limit_type="min",
        intra_op_num_threads=1,
        inter_op_num_threads=1,
    )


def _sort_ocr_lines(lines: list[OcrLine]) -> list[OcrLine]:
    if len(lines) <= 1:
        return lines

    def _box_metrics(line: OcrLine) -> tuple[float, float, float]:
        if not line.box:
            return (0.0, 0.0, 0.0)
        ys = [pt[1] for pt in line.box]
        xs = [pt[0] for pt in line.box]
        y_center = (min(ys) + max(ys)) / 2.0
        height = max(0.0, max(ys) - min(ys))
        return (y_center, float(min(xs)), height)

    # Cluster boxes by vertical center relative to glyph height so upscaled same-line
    # tokens stay ordered left-to-right without jumping rows.
    measured = [(line, *_box_metrics(line)) for line in lines]
    measured.sort(key=lambda item: (item[1], item[2]))

    rows: list[list[tuple[OcrLine, float, float, float]]] = []
    for item in measured:
        if not rows:
            rows.append([item])
            continue
        last_row = rows[-1]
        row_y = sum(entry[1] for entry in last_row) / len(last_row)
        row_h = max(12.0, sum(entry[3] for entry in last_row) / len(last_row))
        tol = max(12.0, max(row_h, item[3]) * 0.6)
        if abs(item[1] - row_y) <= tol:
            last_row.append(item)
        else:
            rows.append([item])

    ordered: list[OcrLine] = []
    for row in rows:
        row.sort(key=lambda entry: entry[2])
        ordered.extend(entry[0] for entry in row)
    return ordered


def _coerce_pil_image(image: Union[Image.Image, np.ndarray]) -> Image.Image:
    if isinstance(image, Image.Image):
        return image
    return Image.fromarray(np.asarray(image))


class RapidOcrEngine:
    def __init__(
        self,
        *,
        engine_factory: Optional[Callable[[], Any]] = None,
        preprocess_fn: Optional[Callable[[Image.Image], Image.Image]] = None,
        enable_preprocessing: bool = True,
        on_ocr_timing: Optional[Callable[[float], None]] = None,
        tracer: Optional[SpanTracer] = None,
    ) -> None:
        self._engine_factory = engine_factory or _default_rapidocr_factory
        self._preprocess_fn = preprocess_fn or preprocess_hud_crop
        self._enable_preprocessing = bool(enable_preprocessing)
        self._on_ocr_timing = on_ocr_timing
        self._tracer = tracer
        self._engine: Any = None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._last_xp_step_idx: int = 0
        self._xp_miss_streak: int = 0
        self._next_full_xp_retry_at: float = 0.0
        self._cash_miss_streak: int = 0
        self._next_full_cash_retry_at: float = 0.0

    @property
    def is_initialized(self) -> bool:
        return self._engine is not None

    def _get_engine(self) -> Any:
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    self._engine = self._engine_factory()
        return self._engine

    def _run_raw(self, image: Image.Image) -> list[OcrLine]:
        engine = self._get_engine()
        arr = np.asarray(image.convert("RGB"))
        t0 = time.perf_counter()
        if self._tracer is not None:
            with self._tracer.start_span(
                "rapidocr.infer",
                category="ocr",
                attributes={"size": f"{image.width}x{image.height}"},
            ):
                with self._infer_lock:
                    raw_output = engine(arr)
        else:
            with self._infer_lock:
                raw_output = engine(arr)
        if self._on_ocr_timing is not None:
            self._on_ocr_timing((time.perf_counter() - t0) * 1000.0)
        items = (
            (raw_output[0] if raw_output else None)
            if isinstance(raw_output, tuple)
            else raw_output
        )
        if not items:
            return []

        lines: list[OcrLine] = []
        for entry in items:
            if not entry or len(entry) < 2:
                continue
            raw_box = () if entry[0] is None else entry[0]
            if entry[1] is None:
                continue
            text = str(entry[1]).strip()
            if not text:
                continue
            if len(entry) >= 3 and entry[2] is not None:
                try:
                    conf = float(entry[2])
                except (TypeError, ValueError):
                    conf = 0.0
                if not math.isfinite(conf):
                    conf = 0.0
            else:
                conf = 1.0
            box_pts: tuple[tuple[float, float], ...] = tuple(
                (float(pt[0]), float(pt[1])) for pt in raw_box if len(pt) >= 2
            )
            lines.append(OcrLine(text=text, confidence=conf, box=box_pts))

        return _sort_ocr_lines(lines)

    def read_text(
        self,
        image: Union[Image.Image, np.ndarray],
        *,
        preprocess: Optional[bool] = None,
        joiner: str = "\n",
    ) -> OcrResult:
        pil_img = _coerce_pil_image(image)
        use_pre = self._enable_preprocessing if preprocess is None else bool(preprocess)
        prepared = self._preprocess_fn(pil_img) if use_pre else pil_img
        lines = self._run_raw(prepared)
        if not lines:
            return OcrResult(text="", confidence=0.0, lines=())
        avg_conf = sum(line.confidence for line in lines) / len(lines)
        text = joiner.join(line.text for line in lines)
        return OcrResult(text=text, confidence=round(avg_conf, 4), lines=tuple(lines))

    def _run_ocr_on_prepared(self, prepared: Image.Image, *, joiner: str) -> OcrResult:
        lines = self._run_raw(prepared)
        if not lines:
            return OcrResult(text="", confidence=0.0, lines=())
        avg_conf = sum(line.confidence for line in lines) / len(lines)
        text = joiner.join(line.text for line in lines)
        return OcrResult(text=text, confidence=round(avg_conf, 4), lines=tuple(lines))

    def _read_and_parse(
        self,
        image: Union[Image.Image, np.ndarray],
        parser: Callable[[str], Any],
        *,
        joiner: str = " ",
    ) -> tuple[Any, OcrResult]:
        pil_img = _coerce_pil_image(image)
        primary = self.read_text(pil_img, joiner=joiner)
        parsed = parser(primary.text)
        if parsed is not None or not self._enable_preprocessing:
            return parsed, primary

        # Retry once with soft contrast upscaling (no binary threshold) if binary thresholding clipped thin strokes.
        soft_res = self._run_ocr_on_prepared(
            preprocess_hud_crop(pil_img, auto_threshold=False),
            joiner=joiner,
        )
        if soft_res.text:
            soft_parsed = parser(soft_res.text)
            if soft_parsed is not None:
                return soft_parsed, soft_res

        return None, primary

    def read_xp(
        self, image: Union[Image.Image, np.ndarray]
    ) -> tuple[Optional[XpReading], OcrResult]:
        pil_img = _coerce_pil_image(image)
        if not self._enable_preprocessing:
            raw_res = self.read_text(pil_img, preprocess=False, joiner=" ")
            return parse_inner_city_xp(raw_res.text), raw_res

        # Try fast native-scale white-text isolation first (~190ms vs ~650ms upscaled),
        # falling back to upscaled white/yellow/threshold/soft-contrast/raw for tricky HUDs.
        prep_steps: tuple[Callable[[], Image.Image], ...] = (
            lambda: preprocess_white_hud_crop(pil_img, scale=1, pad=8),
            lambda: preprocess_white_hud_crop(pil_img, include_yellow=True),
            lambda: self._preprocess_fn(pil_img),
            lambda: preprocess_hud_crop(pil_img, auto_threshold=False),
            lambda: pil_img,
        )
        first_res: Optional[OcrResult] = None
        best_non_empty: Optional[OcrResult] = None

        now_mono = time.monotonic()
        if self._xp_miss_streak >= 2 and now_mono < self._next_full_xp_retry_at:
            order = [self._last_xp_step_idx]
        else:
            order = [self._last_xp_step_idx] + [
                i for i in range(len(prep_steps)) if i != self._last_xp_step_idx
            ]
        for step_idx in order:
            res = self._run_ocr_on_prepared(prep_steps[step_idx](), joiner=" ")
            if first_res is None:
                first_res = res
            if best_non_empty is None and res.text:
                best_non_empty = res
            parsed = parse_inner_city_xp(res.text)
            if parsed is not None:
                self._last_xp_step_idx = step_idx
                self._xp_miss_streak = 0
                self._next_full_xp_retry_at = 0.0
                return parsed, res

        self._xp_miss_streak += 1
        if len(order) > 1:
            self._next_full_xp_retry_at = now_mono + 8.0
        return None, best_non_empty or first_res or OcrResult(
            text="", confidence=0.0, lines=()
        )

    def read_exp_boost(
        self, image: Union[Image.Image, np.ndarray]
    ) -> tuple[Optional[ExpBoostReading], OcrResult]:
        pil_img = _coerce_pil_image(image)
        if self._enable_preprocessing and pil_img.width >= 180 and pil_img.height >= 50:
            fast_res = self._run_ocr_on_prepared(
                preprocess_loot_crop(pil_img, scale=1, pad=8),
                joiner="\n",
            )
            if fast_res.text:
                parsed = parse_inner_city_boost(fast_res.text)
                if parsed is not None:
                    return parsed, fast_res
            return None, fast_res
        return self._read_and_parse(pil_img, parse_inner_city_boost, joiner="\n")

    def read_cash(
        self, image: Union[Image.Image, np.ndarray]
    ) -> tuple[Optional[CashReading], OcrResult]:
        pil_img = _coerce_pil_image(image)
        if not self._enable_preprocessing:
            raw_res = self.read_text(pil_img, preprocess=False, joiner=" ")
            return parse_cash(raw_res.text), raw_res
        if self.is_initialized:
            mask = to_hud_text_mask(pil_img, include_yellow=True)
            if int((mask > 0).sum()) < 4:
                return None, OcrResult(text="", confidence=0.0, lines=())
        fast_yellow = self._run_ocr_on_prepared(
            preprocess_white_hud_crop(pil_img, scale=1, include_yellow=True, pad=8),
            joiner=" ",
        )
        parsed_fast = parse_cash(fast_yellow.text)
        if parsed_fast is not None and "$" in fast_yellow.text:
            self._cash_miss_streak = 0
            self._next_full_cash_retry_at = 0.0
            return parsed_fast, fast_yellow
        now_mono = time.monotonic()
        if self._cash_miss_streak >= 2 and now_mono < self._next_full_cash_retry_at:
            return None, fast_yellow
        parsed, res = self._read_and_parse(pil_img, parse_cash, joiner=" ")
        if parsed is not None:
            self._cash_miss_streak = 0
            self._next_full_cash_retry_at = 0.0
            return parsed, res
        # Inner City Cash readout is yellow text over 3D terrain; fall back to upscaled yellow isolation.
        yellow_res = self._run_ocr_on_prepared(
            preprocess_white_hud_crop(pil_img, include_yellow=True),
            joiner=" ",
        )
        parsed_yellow = parse_cash(yellow_res.text)
        if parsed_yellow is not None:
            self._cash_miss_streak = 0
            self._next_full_cash_retry_at = 0.0
            return parsed_yellow, yellow_res
        self._cash_miss_streak += 1
        self._next_full_cash_retry_at = now_mono + 8.0
        return None, res

    def read_loot(
        self, image: Union[Image.Image, np.ndarray]
    ) -> tuple[Optional[LootReading], OcrResult]:
        pil_img = _coerce_pil_image(image)
        if self._tracer is not None:
            with self._tracer.start_span(
                "ocr.read_loot",
                category="ocr",
                attributes={"crop": f"{pil_img.width}x{pil_img.height}"},
            ):
                return self._read_loot_impl(pil_img)
        return self._read_loot_impl(pil_img)

    def _read_loot_impl(
        self, pil_img: Image.Image
    ) -> tuple[Optional[LootReading], OcrResult]:
        # Full DF1 loot modals (~400px tall) and tight top-text crops (398x98) are both crisp
        # at native scale=1 (~60-150ms for tight crops vs 500-1600ms upscaled).
        if self._enable_preprocessing and pil_img.width >= 180 and pil_img.height >= 50:
            fast_res = self._run_ocr_on_prepared(
                preprocess_loot_crop(pil_img, scale=1, pad=8),
                joiner="\n",
            )
            if fast_res.text:
                low = fast_res.text.lower()
                if "searching" in low or "nothing found" in low or "found nothing" in low:
                    return None, fast_res
                fast_parsed = parse_loot_popup(fast_res.text)
                if fast_parsed is not None:
                    return fast_parsed, fast_res
            white_fast_res = self._run_ocr_on_prepared(
                preprocess_white_hud_crop(pil_img, scale=1, pad=8),
                joiner="\n",
            )
            if white_fast_res.text:
                white_fast_parsed = parse_loot_popup(white_fast_res.text)
                if white_fast_parsed is not None:
                    return white_fast_parsed, white_fast_res
            return None, fast_res

        parsed, res = self._read_and_parse(pil_img, parse_loot_popup, joiner="\n")
        if parsed is not None or not self._enable_preprocessing:
            return parsed, res
        # Fallback to white-text isolation when bright fire/terrain bleeds through the modal.
        white_res = self._run_ocr_on_prepared(
            preprocess_white_hud_crop(pil_img),
            joiner="\n",
        )
        if white_res.text:
            white_parsed = parse_loot_popup(white_res.text)
            if white_parsed is not None:
                return white_parsed, white_res
        return None, res

    def read_outpost_sidebar(
        self, image: Union[Image.Image, np.ndarray]
    ) -> tuple[Optional[OutpostSidebarReading], OcrResult]:
        pil_img = _coerce_pil_image(image)
        if self._enable_preprocessing and pil_img.width >= 240 and pil_img.height >= 200:
            scaled = pil_img
            if pil_img.width > 240:
                scaled_h = max(1, int(round(pil_img.height * (240.0 / pil_img.width))))
                scaled = pil_img.resize((240, scaled_h), Image.Resampling.BILINEAR)
            fast_res = self._run_ocr_on_prepared(scaled, joiner="\n")
            if fast_res.text:
                fast_parsed = parse_outpost_sidebar(fast_res.text)
                if fast_parsed is not None and (
                    fast_parsed.outpost_under_attack
                    or (fast_parsed.level is not None and fast_parsed.current_xp is not None)
                ):
                    return fast_parsed, fast_res
            return None, fast_res
        return self._read_and_parse(pil_img, parse_outpost_sidebar, joiner="\n")


# A key tap lasts roughly 80-150ms, far shorter than the OCR poll interval.
KEY_SAMPLE_SECONDS = 0.025

# Watch the loot box at 8 Hz so popups closed in <1s are still snapped with lower grab CPU.
LOOT_WATCH_SECONDS = 0.125
LOOT_QUEUE_MAXSIZE = 8


def to_hud_text_mask(
    image: Union[Image.Image, np.ndarray],
    *,
    include_yellow: bool = False,
) -> np.ndarray:
    """Compact uint8 binary mask of bright HUD text pixels, ignoring dark/midtone 3D background."""
    pil_img = _coerce_pil_image(image).convert("RGB")
    if pil_img.width == 0 or pil_img.height == 0:
        return np.zeros((0, 0), dtype=np.uint8)
    if pil_img.width > 128 or pil_img.height > 48:
        pil_img = pil_img.resize(
            (min(128, pil_img.width), min(48, pil_img.height)),
            Image.Resampling.BILINEAR,
        )
    arr = np.asarray(pil_img, dtype=np.uint8)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    white = (r >= 175) & (g >= 175) & (b >= 175)
    if include_yellow:
        yellow = (r >= 175) & (g >= 145) & (b <= 125)
        mask = white | yellow
    else:
        mask = white
    return (mask.astype(np.uint8)) * 255


def _looks_like_loot_modal(gray: np.ndarray) -> bool:
    """Cheap uint8 pre-check pinned against real DF1 full and tight-header crops.

    Real ITEM FOUND modals have dark backdrop (>=35% <75), bright white header text
    ('ITEM FOUND', >=185), and item/button text (>=130 so grey/colored rarities pass).
    """
    if gray.size == 0 or gray.ndim != 2:
        return False
    if float((gray < 75).mean()) < 0.35:
        return False
    h, w = gray.shape
    cx0, cx1 = w // 6, max(w // 6 + 1, (w * 5) // 6)
    top = gray[: max(1, h // 3), cx0:cx1]
    bot = gray[h // 2 :, cx0:cx1]
    return int((top >= 185).sum()) >= 6 and int((bot >= 130).sum()) >= 4

# Boosts change rarely and each read costs a full OCR pass, so poll sparsely.
BOOST_POLL_SECONDS = 30.0


class CaptureStatus(str, Enum):
    IDLE = "Idle"
    WAITING = "Waiting for Dead Frontier"
    TRACKING = "Tracking"
    STOPPED = "Stopped"


@dataclass(frozen=True)
class CaptureEvent:
    timestamp: float
    xp: Optional[XpReading] = None
    cash: Optional[CashReading] = None
    outpost: Optional[OutpostSidebarReading] = None
    exp_boost: Optional[ExpBoostReading] = None
    loot: Optional[LootReading] = None
    loot_crop_path: str = ""
    outpost_under_attack: bool = False
    raw_texts: dict[str, str] = field(default_factory=dict)
    source: str = "capture"
    loot_decision: str = ""


class CaptureWorker:
    def __init__(
        self,
        *,
        window_helper: Optional[Win32WindowHelper] = None,
        grabber: Optional[GrabberProtocol] = None,
        ocr_engine: Optional[OcrBackendProtocol] = None,
        regions: Optional[Mapping[str, NormalizedRegion]] = None,
        poll_interval_seconds: float = 1.0,
        loot_key: Union[str, int] = VK_F,
        loot_diff_threshold: float = 0.04,
        loot_pending_window_seconds: float = 5.0,
        require_foreground: bool = False,
        outpost_mode: bool = False,
        save_crop_thumbnails: bool = False,
        crop_dir: Optional[Union[Path, str]] = None,
        jpeg_quality: int = 85,
        on_event: Optional[Callable[[CaptureEvent], None]] = None,
        on_status_change: Optional[Callable[[str], None]] = None,
        on_loot_status: Optional[Callable[[str, str], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        self._window_helper = window_helper or Win32WindowHelper()
        self._owns_grabber = grabber is None
        self._grabber: GrabberProtocol = grabber or ScreenGrabber()
        self._ocr_engine: OcrBackendProtocol = ocr_engine or RapidOcrEngine()
        self._regions: dict[str, NormalizedRegion] = dict(
            regions if regions is not None else DEFAULT_CAPTURE_REGIONS
        )
        self._poll_interval = float(poll_interval_seconds)
        self._loot_poller: KeyReleasePoller = self._window_helper.create_key_poller(
            key=loot_key,
            require_foreground=require_foreground,
        )
        self._loot_diff_threshold = float(loot_diff_threshold)
        self._loot_pending_window = float(loot_pending_window_seconds)
        self._require_foreground = bool(require_foreground)
        self._outpost_mode = bool(outpost_mode)
        self._save_crop_thumbnails = bool(save_crop_thumbnails)
        self._crop_dir = Path(crop_dir) if crop_dir is not None else None
        self._jpeg_quality = max(1, min(95, int(jpeg_quality)))
        self._on_event = on_event
        self._on_status_change = on_status_change
        self._on_loot_status = on_loot_status
        self._on_error = on_error
        self._clock = clock

        self._config_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._loot_watch_wake = threading.Event()
        self._manual_loot_event = threading.Event()
        self._key_released_event = threading.Event()
        self._key_thread: Optional[threading.Thread] = None
        self._loot_watch_thread: Optional[threading.Thread] = None
        self._loot_ocr_thread: Optional[threading.Thread] = None
        self._loot_queue: queue.Queue[Optional[tuple[float, Image.Image, bool, bool]]] = (
            queue.Queue(maxsize=LOOT_QUEUE_MAXSIZE)
        )
        self._last_window_rect: Optional[WindowRect] = None
        self._window_is_foreground = False
        self._thread: Optional[threading.Thread] = None
        self._status: str = CaptureStatus.IDLE.value

        self._last_loot_gray: Optional[np.ndarray] = None
        self._loot_armed_until: float = 0.0
        self._last_loot_key: Optional[tuple[Any, ...]] = None
        self._last_loot_emitted_at: float = 0.0
        self._next_passive_loot_at: float = 0.0
        self._modal_open: bool = False
        self._modal_opened_at: float = 0.0
        self._modal_confirm_at: float = 0.0
        self._modal_last_gray: Optional[np.ndarray] = None
        self._modal_last_enqueued_at: float = 0.0
        self._decision_sent: bool = False
        self._prev_e_down: bool = False
        self._prev_t_down: bool = False
        self._prev_lbtn_down: bool = False
        self._crop_seq: int = 0
        self._next_boost_poll_at: float = 0.0
        self._next_outpost_probe_at: float = 0.0
        self._xp_absent_streak: int = 0
        self._last_xp_gray: Optional[np.ndarray] = None
        self._last_xp_ocr_at: float = 0.0
        self._last_xp_reading: Optional[XpReading] = None
        self._last_xp_text: str = ""
        self._last_cash_gray: Optional[np.ndarray] = None
        self._last_cash_ocr_at: float = 0.0
        self._last_cash_reading: Optional[CashReading] = None
        self._last_cash_text: str = ""
        self._last_boost_mask: Optional[np.ndarray] = None
        self._last_boost_reading: Optional[ExpBoostReading] = None
        self._last_boost_text: str = ""
        self._last_outpost_gray: Optional[np.ndarray] = None
        self._last_outpost_ocr_at: float = 0.0
        self._last_outpost_reading: Optional[OutpostSidebarReading] = None
        self._last_outpost_text: str = ""
        self._last_probe_sidebar_gray: Optional[np.ndarray] = None
        self._outpost_probe_failures: int = 0

    @property
    def status(self) -> str:
        return self._status

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_poll_interval(self, seconds: float) -> None:
        if seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        with self._config_lock:
            self._poll_interval = float(seconds)
        self._wake_event.set()

    def _reset_ocr_caches(self) -> None:
        self._last_loot_gray = None
        self._modal_open = False
        self._modal_opened_at = 0.0
        self._modal_confirm_at = 0.0
        self._modal_last_gray = None
        self._modal_last_enqueued_at = 0.0
        self._last_xp_gray = None
        self._last_xp_ocr_at = 0.0
        self._last_xp_reading = None
        self._last_xp_text = ""
        self._last_cash_gray = None
        self._last_cash_ocr_at = 0.0
        self._last_cash_reading = None
        self._last_cash_text = ""
        self._last_boost_mask = None
        self._last_boost_reading = None
        self._last_boost_text = ""
        self._last_outpost_gray = None
        self._last_outpost_ocr_at = 0.0
        self._last_outpost_reading = None
        self._last_outpost_text = ""
        self._last_probe_sidebar_gray = None
        self._outpost_probe_failures = 0
        self._xp_absent_streak = 0

    def _read_outpost_sidebar_cached(
        self, sidebar_crop: Image.Image, now: float
    ) -> tuple[Optional[OutpostSidebarReading], str]:
        sidebar_gray = to_diff_gray(sidebar_crop)
        if (
            self._last_outpost_gray is not None
            and (now - self._last_outpost_ocr_at) < 30.0
            and frame_diff_score(self._last_outpost_gray, sidebar_gray) < 0.005
        ):
            return self._last_outpost_reading, self._last_outpost_text
        reading, res = self._ocr_engine.read_outpost_sidebar(sidebar_crop)
        self._last_outpost_gray = sidebar_gray
        self._last_outpost_ocr_at = now
        self._last_outpost_reading = reading
        self._last_outpost_text = res.text
        return reading, res.text

    def set_regions(self, regions: Mapping[str, NormalizedRegion]) -> None:
        with self._config_lock:
            self._regions = dict(regions)
            self._reset_ocr_caches()

    def set_loot_key(self, key: Union[str, int]) -> None:
        with self._config_lock:
            self._loot_poller.set_key(key)

    def set_outpost_mode(self, enabled: bool) -> None:
        with self._config_lock:
            self._outpost_mode = bool(enabled)

    def set_save_crop_thumbnails(
        self, enabled: bool, crop_dir: Optional[Union[Path, str]] = None
    ) -> None:
        with self._config_lock:
            self._save_crop_thumbnails = bool(enabled)
            if crop_dir is not None:
                self._crop_dir = Path(crop_dir)

    def trigger_loot_snapshot(self) -> None:
        self._manual_loot_event.set()
        self._loot_watch_wake.set()
        self._wake_event.set()

    def _set_status(self, new_status: str) -> None:
        if new_status == self._status:
            return
        self._status = new_status
        if self._on_status_change is not None:
            self._on_status_change(new_status)

    def _save_crop_thumbnail(self, crop: Image.Image, timestamp: float) -> str:
        if not self._save_crop_thumbnails or self._crop_dir is None:
            return ""
        self._crop_dir.mkdir(parents=True, exist_ok=True)
        self._crop_seq += 1
        filename = f"loot_{int(timestamp * 1000)}_{self._crop_seq:04d}.jpg"
        path = self._crop_dir / filename
        crop.convert("RGB").save(path, format="JPEG", quality=self._jpeg_quality)
        return str(path)

    def _emit_loot_status(self, state: str, message: str) -> None:
        if self._on_loot_status is not None:
            self._on_loot_status(state, message)

    def _finalize_loot_result(
        self,
        loot_crop: Image.Image,
        loot_reading: Optional[LootReading],
        loot_text: str,
        now: float,
        *,
        manual_trigger: bool,
    ) -> tuple[Optional[LootReading], str]:
        loot_crop_path = ""
        if loot_reading is not None:
            norm_item = "".join(
                ch for ch in (loot_reading.item_name or "").lower() if ch.isalnum()
            )
            dedup_key = (
                loot_reading.kind,
                norm_item,
                loot_reading.quantity,
                loot_reading.cash_amount,
            )
            if (
                dedup_key == self._last_loot_key
                and (now - self._last_loot_emitted_at) < 4.0
                and not manual_trigger
            ):
                loot_reading = None
            else:
                self._last_loot_key = dedup_key
                self._last_loot_emitted_at = now
                loot_crop_path = self._save_crop_thumbnail(loot_crop, now)
                if loot_reading.kind.value == "cash":
                    msg = f"Cash ${loot_reading.cash_amount:,}"
                else:
                    msg = f"{loot_reading.item_name} x{loot_reading.quantity}"
                self._emit_loot_status("captured", msg)
            if not manual_trigger:
                self._loot_armed_until = 0.0
        elif manual_trigger:
            loot_crop_path = self._save_crop_thumbnail(loot_crop, now)
            self._emit_loot_status("missed", "No loot detected")
        elif loot_text and (
            "nothing found" in loot_text.lower()
            or "found nothing" in loot_text.lower()
            or "no item" in loot_text.lower()
        ):
            self._loot_armed_until = 0.0
            self._emit_loot_status("missed", "Nothing found")
        return loot_reading, loot_crop_path

    def _enqueue_loot_crop(
        self,
        now: float,
        loot_crop: Image.Image,
        *,
        manual_trigger: bool,
        require_anchor: bool = True,
        emit_scanning: bool = True,
    ) -> None:
        try:
            self._loot_queue.put_nowait((now, loot_crop, manual_trigger, require_anchor))
        except queue.Full:
            # Drop oldest stale crop so the newest loot popup is never lost.
            try:
                self._loot_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._loot_queue.put_nowait((now, loot_crop, manual_trigger, require_anchor))
            except queue.Full:
                return
        if emit_scanning:
            self._emit_loot_status("scanning", "Scanning loot...")

    def _watch_loot_loop(self) -> None:
        while not self._stop_event.is_set():
            self._loot_watch_wake.wait(timeout=LOOT_WATCH_SECONDS)
            self._loot_watch_wake.clear()
            if self._stop_event.is_set():
                break

            try:
                now = float(self._clock())
                manual_trigger = self._manual_loot_event.is_set()
                if manual_trigger:
                    self._manual_loot_event.clear()

                rect = self._last_window_rect
                is_fg = self._window_is_foreground
                if rect is None or (not is_fg and not manual_trigger):
                    self._modal_open = False
                    self._modal_confirm_at = 0.0
                    continue

                with self._config_lock:
                    loot_region = self._regions.get("loot")
                if loot_region is None:
                    continue

                loot_crop = self._grabber.grab_region(rect, loot_region)

                if manual_trigger:
                    self._enqueue_loot_crop(
                        now, loot_crop, manual_trigger=True, require_anchor=False
                    )
                    continue

                loot_gray = to_diff_gray(loot_crop)
                modal_now = _looks_like_loot_modal(loot_gray)
                if modal_now:
                    if not self._modal_open:
                        # False -> True edge: queue immediately plus one 150ms fade-in confirm frame.
                        self._modal_open = True
                        self._modal_opened_at = now
                        self._modal_confirm_at = now + 0.15
                        self._modal_last_gray = loot_gray
                        self._modal_last_enqueued_at = now
                        self._decision_sent = False
                        self._prev_e_down = False
                        self._prev_t_down = False
                        self._prev_lbtn_down = False
                        self._enqueue_loot_crop(
                            now, loot_crop, manual_trigger=False, require_anchor=True
                        )
                    elif (
                        self._modal_last_gray is not None
                        and (now - self._modal_last_enqueued_at) >= 0.25
                        and frame_diff_score(self._modal_last_gray, loot_gray) >= 0.035
                    ):
                        # Re-trigger when SEARCHING... morphs into ITEM FOUND inside the same modal box.
                        self._modal_last_gray = loot_gray
                        self._modal_last_enqueued_at = now
                        self._modal_opened_at = now
                        self._modal_confirm_at = 0.0
                        self._decision_sent = False
                        self._enqueue_loot_crop(
                            now,
                            loot_crop,
                            manual_trigger=False,
                            require_anchor=True,
                            emit_scanning=True,
                        )
                    elif self._modal_confirm_at > 0.0 and now >= self._modal_confirm_at:
                        self._modal_confirm_at = 0.0
                        if self._last_loot_emitted_at < self._modal_opened_at:
                            self._modal_last_gray = loot_gray
                            self._modal_last_enqueued_at = now
                            self._enqueue_loot_crop(
                                now,
                                loot_crop,
                                manual_trigger=False,
                                require_anchor=True,
                                emit_scanning=False,
                            )
                    self._check_loot_decision(rect, loot_region, now)
                else:
                    self._modal_open = False
                    self._modal_opened_at = 0.0
                    self._modal_confirm_at = 0.0
                    self._modal_last_gray = None
                    self._modal_last_enqueued_at = 0.0
                    self._decision_sent = False
            except Exception as exc:
                if self._on_error is not None:
                    self._on_error(exc)

    def _check_loot_decision(
        self, rect: WindowRect, loot_region: NormalizedRegion, now: float
    ) -> None:
        if self._decision_sent or self._on_event is None:
            return
        backend = self._window_helper.backend
        e_down = bool(backend.is_key_down(VK_E))
        t_down = bool(backend.is_key_down(VK_T))
        lbtn_down = bool(backend.is_key_down(VK_LBUTTON))
        decision = ""
        if t_down and not self._prev_t_down:
            decision = "discarded"
        elif e_down and not self._prev_e_down:
            decision = "taken"
        elif lbtn_down and not self._prev_lbtn_down:
            get_pos = getattr(backend, "get_cursor_pos", None)
            if callable(get_pos):
                cx, cy = get_pos()
                lx = rect.left + rect.width * loot_region.x
                ly = rect.top + rect.height * loot_region.y
                lw = rect.width * loot_region.w
                lh = rect.height * loot_region.h
                if lx <= cx <= lx + lw and ly <= cy <= ly + lh:
                    # NO [T] sits on the right half of the DF1 loot modal.
                    decision = "discarded" if cx > (lx + lw * 0.52) else "taken"
        self._prev_e_down = e_down
        self._prev_t_down = t_down
        self._prev_lbtn_down = lbtn_down
        if decision:
            self._decision_sent = True
            self._on_event(
                CaptureEvent(
                    timestamp=now,
                    source="loot_decision",
                    loot_decision=decision,
                )
            )

    def _process_loot_queue(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._loot_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            ts, loot_crop, manual_trigger, require_anchor = item
            try:
                loot_reading, loot_res = self._ocr_engine.read_loot(loot_crop)
                # Every non-manual capture must contain a genuine DF1 modal anchor.
                if require_anchor and loot_reading is not None and not has_loot_modal_anchor(loot_res.text):
                    loot_reading = None
                if manual_trigger and loot_reading is None and (loot_res.text or "").strip():
                    loot_reading = LootReading(
                        kind=LootKind.ITEM,
                        item_name="Unknown Item",
                        quantity=1,
                        raw_text=loot_res.text.strip(),
                    )
                loot_reading, crop_path = self._finalize_loot_result(
                    loot_crop,
                    loot_reading,
                    loot_res.text,
                    ts,
                    manual_trigger=manual_trigger,
                )
                if loot_reading is None and not manual_trigger:
                    lowered = (loot_res.text or "").lower()
                    is_nothing_found = (
                        "nothing found" in lowered
                        or "found nothing" in lowered
                        or "no item" in lowered
                    )
                    if not is_nothing_found:
                        self._emit_loot_status("idle", "")
                if (loot_reading is not None or manual_trigger) and self._on_event is not None:
                    self._on_event(
                        CaptureEvent(
                            timestamp=ts,
                            loot=loot_reading,
                            loot_crop_path=crop_path,
                            raw_texts={"loot": loot_res.text} if loot_res.text else {},
                            source="manual_loot" if manual_trigger else "loot_async",
                        )
                    )
            except Exception as exc:
                self._emit_loot_status("missed", f"OCR error: {exc}")
                if self._on_error is not None:
                    self._on_error(exc)

    def poll_once(self) -> Optional[CaptureEvent]:
        now = float(self._clock())
        window = self._window_helper.find_game_window()
        if window is None:
            self._last_window_rect = None
            self._window_is_foreground = False
            self._reset_ocr_caches()
            self._loot_armed_until = 0.0
            self._next_boost_poll_at = 0.0
            self._manual_loot_event.clear()
            self._set_status(CaptureStatus.WAITING.value)
            return None

        self._last_window_rect = window.client_rect
        self._window_is_foreground = window.is_foreground
        self._set_status(CaptureStatus.TRACKING.value)

        with self._config_lock:
            regions = dict(self._regions)
            outpost_mode = self._outpost_mode
            diff_threshold = self._loot_diff_threshold
            pending_window = self._loot_pending_window

        raw_texts: dict[str, str] = {}
        xp_reading: Optional[XpReading] = None
        cash_reading: Optional[CashReading] = None
        outpost_reading: Optional[OutpostSidebarReading] = None
        boost_reading: Optional[ExpBoostReading] = None
        loot_reading: Optional[LootReading] = None
        loot_crop_path = ""
        outpost_under_attack = False

        if outpost_mode and "outpost_sidebar" in regions:
            sidebar_crop = self._grabber.grab_region(
                window.client_rect, regions["outpost_sidebar"]
            )
            outpost_reading, sidebar_text = self._read_outpost_sidebar_cached(
                sidebar_crop, now
            )
            raw_texts["outpost_sidebar"] = sidebar_text
            if outpost_reading is not None:
                xp_reading = outpost_reading.to_xp_reading()
                if outpost_reading.cash is not None:
                    cash_reading = CashReading(
                        amount=outpost_reading.cash, raw_text=outpost_reading.raw_text
                    )
                outpost_under_attack = outpost_reading.outpost_under_attack
        else:
            if "xp" in regions:
                xp_crop = self._grabber.grab_region(window.client_rect, regions["xp"])
                xp_gray = to_hud_text_mask(xp_crop)
                if (
                    self._last_xp_reading is not None
                    and self._last_xp_gray is not None
                    and (now - self._last_xp_ocr_at) < 10.0
                    and frame_diff_score(self._last_xp_gray, xp_gray) < 0.002
                ):
                    xp_reading = self._last_xp_reading
                    raw_texts["xp"] = self._last_xp_text
                else:
                    xp_reading, xp_res = self._ocr_engine.read_xp(xp_crop)
                    raw_texts["xp"] = xp_res.text
                    self._last_xp_gray = xp_gray
                    self._last_xp_ocr_at = now
                    self._last_xp_reading = xp_reading
                    self._last_xp_text = xp_res.text
            if "cash" in regions:
                cash_crop = self._grabber.grab_region(
                    window.client_rect, regions["cash"]
                )
                cash_gray = to_hud_text_mask(cash_crop, include_yellow=True)
                if (
                    self._last_cash_reading is not None
                    and self._last_cash_gray is not None
                    and (now - self._last_cash_ocr_at) < 10.0
                    and frame_diff_score(self._last_cash_gray, cash_gray) < 0.002
                ):
                    cash_reading = self._last_cash_reading
                    raw_texts["cash"] = self._last_cash_text
                else:
                    cash_reading, cash_res = self._ocr_engine.read_cash(cash_crop)
                    raw_texts["cash"] = cash_res.text
                    self._last_cash_gray = cash_gray
                    self._last_cash_ocr_at = now
                    self._last_cash_reading = cash_reading
                    self._last_cash_text = cash_res.text
            if "boost" in regions and now >= self._next_boost_poll_at:
                self._next_boost_poll_at = now + BOOST_POLL_SECONDS
                boost_crop = self._grabber.grab_region(
                    window.client_rect, regions["boost"]
                )
                boost_mask = to_hud_text_mask(boost_crop, include_yellow=True)
                if (
                    self._last_boost_reading is not None
                    and self._last_boost_mask is not None
                    and frame_diff_score(self._last_boost_mask, boost_mask) < 0.002
                ):
                    boost_reading = self._last_boost_reading
                    raw_texts["boost"] = self._last_boost_text
                else:
                    boost_reading, boost_res = self._ocr_engine.read_exp_boost(boost_crop)
                    raw_texts["boost"] = boost_res.text
                    self._last_boost_mask = boost_mask
                    self._last_boost_reading = boost_reading
                    self._last_boost_text = boost_res.text
            # Track consecutive missing Inner City XP reads so brief flickers never trigger
            # an expensive Outpost sidebar OCR pass.
            if xp_reading is not None:
                self._xp_absent_streak = 0
                self._outpost_probe_failures = 0
                self._last_probe_sidebar_gray = None
            else:
                self._xp_absent_streak += 1
            if (
                window.is_foreground
                and self._xp_absent_streak >= 3
                and "outpost_sidebar" in regions
                and now >= self._next_outpost_probe_at
            ):
                sidebar_crop = self._grabber.grab_region(
                    window.client_rect, regions["outpost_sidebar"]
                )
                probe_gray = to_diff_gray(sidebar_crop)
                is_static = (
                    self._last_probe_sidebar_gray is not None
                    and frame_diff_score(self._last_probe_sidebar_gray, probe_gray) < 0.015
                )
                self._last_probe_sidebar_gray = probe_gray
                if is_static:
                    probed, probed_text = self._read_outpost_sidebar_cached(
                        sidebar_crop, now
                    )
                    if probed is not None and (
                        probed.outpost_under_attack
                        or (probed.level is not None and probed.current_xp is not None)
                    ):
                        outpost_reading = probed
                        raw_texts["outpost_sidebar"] = probed_text
                        self._outpost_probe_failures = 0
                        self._next_outpost_probe_at = now + 8.0
                    else:
                        self._outpost_probe_failures += 1
                        backoff = min(
                            30.0,
                            8.0 * (2 ** min(self._outpost_probe_failures - 1, 2)),
                        )
                        self._next_outpost_probe_at = now + backoff

        if self._loot_watch_thread is None:
            manual_trigger = self._manual_loot_event.is_set()
            if manual_trigger:
                self._manual_loot_event.clear()

            key_released = self._take_key_release()
            if key_released:
                self._loot_armed_until = now + pending_window

            if "loot" in regions:
                is_armed = manual_trigger or now <= self._loot_armed_until
                key_down = getattr(self._loot_poller, "_was_down", False)
                passive_ready = (
                    window.is_foreground
                    and now >= self._next_passive_loot_at
                    and self._last_loot_gray is not None
                )
                if is_armed or self._last_loot_gray is None or key_down or passive_ready:
                    loot_crop = self._grabber.grab_region(window.client_rect, regions["loot"])
                    loot_gray = to_diff_gray(loot_crop)
                    diff = (
                        frame_diff_score(self._last_loot_gray, loot_gray)
                        if self._last_loot_gray is not None
                        else 0.0
                    )
                    should_read_loot = manual_trigger or (
                        now <= self._loot_armed_until and diff >= diff_threshold
                    )
                    passive_trigger = (
                        not should_read_loot
                        and passive_ready
                        and diff >= max(diff_threshold, 0.06)
                    )
                    if should_read_loot or passive_trigger:
                        if passive_trigger:
                            self._next_passive_loot_at = now + 1.2
                        if manual_trigger or is_armed:
                            self._emit_loot_status("scanning", "Scanning loot...")
                        loot_reading, loot_res = self._ocr_engine.read_loot(loot_crop)
                        raw_texts["loot"] = loot_res.text
                        loot_reading, loot_crop_path = self._finalize_loot_result(
                            loot_crop,
                            loot_reading,
                            loot_res.text,
                            now,
                            manual_trigger=manual_trigger,
                        )
                    self._last_loot_gray = loot_gray

        event = CaptureEvent(
            timestamp=now,
            xp=xp_reading,
            cash=cash_reading,
            outpost=outpost_reading,
            exp_boost=boost_reading,
            loot=loot_reading,
            loot_crop_path=loot_crop_path,
            outpost_under_attack=outpost_under_attack,
            raw_texts=raw_texts,
            source="capture",
        )
        if self._on_event is not None:
            self._on_event(event)
        return event

    def _take_key_release(self) -> bool:
        if self._key_thread is None:
            return self._loot_poller.poll(
                is_target_foreground=self._window_is_foreground
            )
        released = self._key_released_event.is_set()
        self._key_released_event.clear()
        return released

    def _sample_loot_key(self) -> None:
        while not self._stop_event.wait(KEY_SAMPLE_SECONDS):
            with self._config_lock:
                released = self._loot_poller.poll(
                    is_target_foreground=self._window_is_foreground
                )
            if released:
                self._key_released_event.set()
                self._loot_watch_wake.set()
                self._wake_event.set()

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    self.poll_once()
                except Exception as exc:
                    if self._on_error is not None:
                        self._on_error(exc)
                with self._config_lock:
                    wait_seconds = self._poll_interval
                self._wake_event.wait(timeout=wait_seconds)
                self._wake_event.clear()
        finally:
            if self._owns_grabber:
                self._grabber.close()
            self._set_status(CaptureStatus.STOPPED.value)

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._loot_watch_wake.clear()
        self._key_released_event.clear()
        self._loot_ocr_thread = threading.Thread(
            target=self._process_loot_queue,
            name="df-tracker-loot-ocr",
            daemon=True,
        )
        self._loot_ocr_thread.start()
        self._loot_watch_thread = threading.Thread(
            target=self._watch_loot_loop,
            name="df-tracker-loot-watch",
            daemon=True,
        )
        self._loot_watch_thread.start()
        self._key_thread = threading.Thread(
            target=self._sample_loot_key,
            name="df-tracker-loot-key",
            daemon=True,
        )
        self._key_thread.start()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="df-tracker-capture",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._loot_watch_wake.set()
        self._wake_event.set()
        try:
            self._loot_queue.put_nowait(None)
        except queue.Full:
            pass
        for thr in (
            self._thread,
            self._loot_watch_thread,
            self._loot_ocr_thread,
            self._key_thread,
        ):
            if thr is not None and thr.is_alive():
                thr.join(timeout=timeout)
        self._loot_ocr_thread = None
        self._loot_watch_thread = None
        self._key_thread = None
        self._thread = None
