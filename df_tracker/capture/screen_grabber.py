from __future__ import annotations

from dataclasses import dataclass
import math
import threading
from typing import Any, Callable, Mapping, Optional, Union

import numpy as np
from PIL import Image, ImageEnhance, ImageOps

from df_tracker.capture.win32_window import WindowRect


def _clamp01(value: float) -> float:
    f = float(value)
    if math.isnan(f):
        return 0.0
    if f <= 0.0:
        return 0.0
    if f >= 1.0:
        return 1.0
    return f


@dataclass(frozen=True)
class NormalizedRegion:
    x: float
    y: float
    w: float
    h: float

    def clamped(self) -> NormalizedRegion:
        x1 = _clamp01(self.x)
        y1 = _clamp01(self.y)
        x2 = _clamp01(self.x + max(0.0, float(self.w)))
        y2 = _clamp01(self.y + max(0.0, float(self.h)))
        return NormalizedRegion(
            x=x1,
            y=y1,
            w=max(0.0, x2 - x1),
            h=max(0.0, y2 - y1),
        )

    def to_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NormalizedRegion:
        x = float(data["x"])
        y = float(data["y"])
        w = float(data["w"])
        h = float(data["h"])
        if not all(math.isfinite(v) for v in (x, y, w, h)):
            raise ValueError("Region coordinates must be finite")
        return cls(x=x, y=y, w=w, h=h)


@dataclass(frozen=True)
class PixelRect:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    @property
    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0

    def to_mss_monitor(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


INNER_CITY_CAPTURE_REGIONS: dict[str, NormalizedRegion] = {
    "xp": NormalizedRegion(0.0, 0.17, 0.26, 0.06),
    "boost": NormalizedRegion(0.0, 0.30, 0.20, 0.08),
    "cash": NormalizedRegion(0.0, 0.23, 0.20, 0.06),
    "loot": NormalizedRegion(0.28, 0.35, 0.44, 0.24),
    "outpost_sidebar": NormalizedRegion(0.04, 0.22, 0.21, 0.38),
}

OUTPOST_CAPTURE_REGIONS: dict[str, NormalizedRegion] = {
    "outpost_sidebar": NormalizedRegion(0.04, 0.22, 0.21, 0.38),
    "xp": NormalizedRegion(0.04, 0.22, 0.21, 0.14),
    "cash": NormalizedRegion(0.04, 0.36, 0.21, 0.08),
    "boost": NormalizedRegion(0.04, 0.44, 0.21, 0.10),
    "loot": NormalizedRegion(0.28, 0.35, 0.44, 0.24),
}

DEFAULT_CAPTURE_REGIONS: dict[str, NormalizedRegion] = dict(INNER_CITY_CAPTURE_REGIONS)


def region_to_pixel_rect(
    window_rect: WindowRect, region: NormalizedRegion
) -> PixelRect:
    if not window_rect.is_valid:
        return PixelRect(window_rect.left, window_rect.top, 0, 0)

    clamped = region.clamped()
    if clamped.w <= 0.0 or clamped.h <= 0.0:
        return PixelRect(window_rect.left, window_rect.top, 0, 0)

    win_w = window_rect.width
    win_h = window_rect.height

    left = window_rect.left + int(round(clamped.x * win_w))
    top = window_rect.top + int(round(clamped.y * win_h))
    right = window_rect.left + int(round((clamped.x + clamped.w) * win_w))
    bottom = window_rect.top + int(round((clamped.y + clamped.h) * win_h))

    left = max(window_rect.left, min(left, window_rect.right - 1))
    top = max(window_rect.top, min(top, window_rect.bottom - 1))
    right = max(left + 1, min(right, window_rect.right))
    bottom = max(top + 1, min(bottom, window_rect.bottom))

    return PixelRect(
        left=left,
        top=top,
        width=right - left,
        height=bottom - top,
    )


def to_diff_gray(image: Union[Image.Image, np.ndarray]) -> np.ndarray:
    if isinstance(image, np.ndarray):
        arr = image
        if arr.ndim == 2 and arr.dtype == np.uint8:
            return arr
        if arr.ndim == 3:
            if arr.shape[2] == 0:
                return np.zeros((arr.shape[0], arr.shape[1]), dtype=np.uint8)
            if arr.shape[2] == 1:
                arr = arr[..., 0]
            elif arr.shape[2] >= 3:
                rgb = arr[..., :3]
                if np.issubdtype(rgb.dtype, np.floating):
                    rgb = np.where(np.isfinite(rgb), rgb, 0.0)
                    if rgb.size > 0 and float(rgb.max()) <= 1.0 and float(rgb.min()) >= 0.0:
                        rgb = rgb * 255.0
                    rgb = np.clip(rgb, 0.0, 255.0)
                r = rgb[..., 0].astype(np.uint16)
                g = rgb[..., 1].astype(np.uint16)
                b = rgb[..., 2].astype(np.uint16)
                return ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)
            else:
                arr = arr[..., 0]
        if np.issubdtype(arr.dtype, np.floating):
            finite = np.where(np.isfinite(arr), arr, 0.0)
            if finite.size > 0 and float(finite.max()) <= 1.0 and float(finite.min()) >= 0.0:
                return np.clip(finite * 255.0, 0.0, 255.0).astype(np.uint8)
            return np.clip(finite, 0.0, 255.0).astype(np.uint8)
        return arr.astype(np.uint8, copy=False)

    w, h = image.size
    img = image
    if w * h > 4096:
        img = img.resize((min(w, 96), min(h, 32)), Image.Resampling.NEAREST)
    if img.mode != "L":
        img = img.convert("L")
    return np.frombuffer(img.tobytes(), dtype=np.uint8).reshape((img.height, img.width))


def _to_grayscale_array(image: Union[Image.Image, np.ndarray]) -> np.ndarray:
    return to_diff_gray(image)


def frame_diff_score(
    prev_image: Union[Image.Image, np.ndarray],
    curr_image: Union[Image.Image, np.ndarray],
) -> float:
    prev_arr = to_diff_gray(prev_image)
    curr_arr = to_diff_gray(curr_image)

    if prev_arr.size == 0 or curr_arr.size == 0:
        return 0.0

    if prev_arr.ndim != 2 or curr_arr.ndim != 2:
        return 0.0

    if prev_arr.shape != curr_arr.shape:
        h, w = prev_arr.shape
        resized = Image.fromarray(curr_arr, mode="L").resize(
            (w, h), Image.Resampling.BILINEAR
        )
        curr_arr = np.asarray(resized, dtype=np.uint8)

    # Compute exact |a - b| in uint8 using max - min without promoting to float32/int16.
    diff = np.subtract(np.maximum(prev_arr, curr_arr), np.minimum(prev_arr, curr_arr))
    score = float(diff.mean()) / 255.0
    return max(0.0, min(1.0, score))


def _otsu_from_hist(hist: np.ndarray) -> int:
    hist_f = hist.astype(np.float64, copy=False)
    total = float(hist_f.sum())
    if total == 0.0:
        return 128

    bins = np.arange(256, dtype=np.float64)
    w_bg = np.cumsum(hist_f)
    w_fg = total - w_bg
    sum_bg = np.cumsum(hist_f * bins)
    sum_total = sum_bg[-1]

    valid = (w_bg > 0) & (w_fg > 0)
    if not np.any(valid):
        return 128
    mean_bg = np.zeros(256, dtype=np.float64)
    mean_fg = np.zeros(256, dtype=np.float64)
    mean_bg[valid] = sum_bg[valid] / w_bg[valid]
    mean_fg[valid] = (sum_total - sum_bg[valid]) / w_fg[valid]
    variance = np.where(valid, w_bg * w_fg * (mean_bg - mean_fg) ** 2, -1.0)
    return int(np.argmax(variance))


def _otsu_threshold(gray_arr: np.ndarray) -> int:
    if gray_arr.size == 0:
        return 128
    return _otsu_from_hist(np.bincount(gray_arr.ravel(), minlength=256))


_WHITE_LUT_CACHE: dict[int, np.ndarray] = {}


def _get_white_ink_lut(min_value: int) -> np.ndarray:
    mv = max(0, min(255, int(min_value)))
    lut = _WHITE_LUT_CACHE.get(mv)
    if lut is not None:
        return lut
    soft_span = max(1.0, min(40.0, 255.0 - float(mv)))
    vals = np.arange(256, dtype=np.float32)
    ink = np.clip((float(mv) + soft_span - vals) * (255.0 / soft_span), 0.0, 255.0).astype(
        np.uint8
    )
    _WHITE_LUT_CACHE[mv] = ink
    return ink


def preprocess_hud_crop(
    image: Image.Image,
    *,
    scale: int = 3,
    contrast: float = 1.8,
    threshold: Optional[int] = None,
    auto_threshold: bool = True,
    invert_dark_bg: bool = True,
    pad: int = 16,
) -> Image.Image:
    if scale < 1:
        raise ValueError("scale must be >= 1")
    if pad < 0:
        raise ValueError("pad must be >= 0")

    gray = image if image.mode == "L" else image.convert("L")
    hist = np.asarray(gray.histogram(), dtype=np.float64)
    total = float(hist.sum())

    if total > 0.0:
        cutoff_px = max(0.0, total * 0.01)
        cdf = np.cumsum(hist)
        lo = int(np.searchsorted(cdf, cutoff_px, side="right"))
        hi = int(np.searchsorted(cdf, max(0.0, total - cutoff_px - 1.0), side="left"))
        if lo >= hi:
            lut = np.arange(256, dtype=np.float32)
        else:
            lut = np.clip(
                (np.arange(256, dtype=np.float32) - lo) * (255.0 / (hi - lo)), 0.0, 255.0
            )

        if contrast != 1.0:
            mean_val = float(np.dot(lut, hist)) / total
            lut = np.clip(mean_val + (lut - mean_val) * float(contrast), 0.0, 255.0)
        lut_u8 = lut.astype(np.uint8)

        if threshold is not None:
            th = int(threshold)
            lut_u8 = np.where(lut_u8 >= th, np.uint8(255), np.uint8(0))
        elif auto_threshold:
            mapped_hist = np.bincount(lut_u8, weights=hist, minlength=256)
            if int(np.count_nonzero(mapped_hist)) > 1:
                otsu = _otsu_from_hist(mapped_hist)
                lut_u8 = np.where(lut_u8 > otsu, np.uint8(255), np.uint8(0))

        mean_after = float(np.dot(lut_u8, hist)) / total
        if invert_dark_bg and mean_after < 128.0:
            lut_u8 = np.uint8(255) - lut_u8
            mean_after = 255.0 - mean_after

        fill = 255 if mean_after >= 128.0 else 0
        if scale > 1:
            # Upscale before applying the binary LUT so thin word spaces stay separated for OCR.
            gray = gray.resize(
                (gray.width * scale, gray.height * scale),
                Image.Resampling.BILINEAR,
            )
        processed = gray.point(lut_u8.tolist())
    else:
        fill = 255
        processed = gray

    if pad > 0:
        processed = ImageOps.expand(processed, border=pad, fill=fill)

    return processed.convert("RGB")


def preprocess_loot_crop(
    image: Image.Image,
    *,
    scale: int = 1,
    pad: int = 8,
) -> Image.Image:
    """Use max(R, G, B) channel luminance so colored Mastercrafted/rare loot text stays bright."""
    if scale < 1:
        raise ValueError("scale must be >= 1")
    if pad < 0:
        raise ValueError("pad must be >= 0")

    rgb = image if image.mode == "RGB" else image.convert("RGB")
    arr = np.asarray(rgb, dtype=np.uint8)
    if arr.size == 0:
        processed = Image.fromarray(np.zeros((0, 0), dtype=np.uint8), mode="L")
    else:
        max_ch = arr.max(axis=2)
        processed = ImageOps.autocontrast(Image.fromarray(max_ch, mode="L"))
        if scale > 1:
            processed = processed.resize(
                (processed.width * scale, processed.height * scale),
                Image.Resampling.BILINEAR,
            )

    if pad > 0:
        processed = ImageOps.expand(processed, border=pad, fill=0)

    return processed.convert("RGB")


def preprocess_white_hud_crop(
    image: Image.Image,
    *,
    scale: int = 2,
    min_value: int = 185,
    max_saturation: float = 0.25,
    pad: int = 16,
    include_yellow: bool = False,
) -> Image.Image:
    if scale < 1:
        raise ValueError("scale must be >= 1")
    if pad < 0:
        raise ValueError("pad must be >= 0")

    rgb = image if image.mode == "RGB" else image.convert("RGB")
    arr = np.asarray(rgb, dtype=np.uint8)
    if arr.size == 0:
        out = np.full((0, 0), 255, dtype=np.uint8)
    else:
        r = arr[:, :, 0]
        g = arr[:, :, 1]
        if include_yellow:
            # The XP line turns yellow once a level-up is banked; yellow and white differ only in blue.
            c_max = np.maximum(r, g)
            c_min = np.minimum(r, g)
        else:
            b = arr[:, :, 2]
            c_max = np.maximum(np.maximum(r, g), b)
            c_min = np.minimum(np.minimum(r, g), b)

        # Pure integer saturation check: (c_max - c_min) <= max_saturation * c_max
        sat_num = int(round(float(max_saturation) * 256.0))
        mv = int(min_value)
        c_diff = np.subtract(c_max, c_min, dtype=np.uint16)
        c_diff <<= 8
        is_white_glyph = (c_max >= mv) & (c_diff <= (c_max.astype(np.uint16) * sat_num))
        lut = _get_white_ink_lut(mv)
        out = np.where(is_white_glyph, lut[c_max], np.uint8(255))

    processed = Image.fromarray(out, mode="L")
    if scale > 1:
        processed = processed.resize(
            (processed.width * scale, processed.height * scale),
            Image.Resampling.BILINEAR,
        )
    if pad > 0:
        processed = ImageOps.expand(processed, border=pad, fill=255)

    return processed.convert("RGB")


def _default_mss_factory() -> Any:
    import mss

    return mss.MSS()


class ScreenGrabber:
    def __init__(self, mss_factory: Optional[Callable[[], Any]] = None) -> None:
        self._mss_factory = mss_factory or _default_mss_factory
        self._local = threading.local()
        self._lock = threading.Lock()
        self._sessions: list[Any] = []
        self._generation = 0

    def _get_session(self) -> Any:
        # mss holds Win32 GDI handles per thread, so each thread gets its own session.
        with self._lock:
            gen = self._generation
        entry = getattr(self._local, "session", None)
        if entry is None or entry[1] != gen:
            session = self._mss_factory()
            self._local.session = (session, gen)
            with self._lock:
                self._sessions.append(session)
            return session
        return entry[0]

    def grab_rect(self, rect: PixelRect) -> Image.Image:
        if not rect.is_valid:
            raise ValueError(f"Cannot grab invalid PixelRect: {rect}")
        session = self._get_session()
        shot = session.grab(rect.to_mss_monitor())
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def grab_region(
        self, window_rect: WindowRect, region: NormalizedRegion
    ) -> Image.Image:
        rect = region_to_pixel_rect(window_rect, region)
        return self.grab_rect(rect)

    def close(self) -> None:
        with self._lock:
            self._generation += 1
            sessions = list(self._sessions)
            self._sessions.clear()
        for session in sessions:
            close_fn = getattr(session, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
        if hasattr(self._local, "session"):
            delattr(self._local, "session")
