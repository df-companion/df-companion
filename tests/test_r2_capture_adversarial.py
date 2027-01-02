from __future__ import annotations

import math
import threading
import time
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np
from PIL import Image
import pytest

from df_tracker.capture.ocr_engine import (
    OcrLine,
    RapidOcrEngine,
    _coerce_pil_image,
    _looks_like_loot_modal,
    _sort_ocr_lines,
    to_hud_text_mask,
)
from df_tracker.capture.screen_grabber import (
    NormalizedRegion,
    PixelRect,
    ScreenGrabber,
    frame_diff_score,
    preprocess_hud_crop,
    preprocess_loot_crop,
    preprocess_white_hud_crop,
    region_to_pixel_rect,
)
from df_tracker.capture.win32_window import (
    BORDERLESS_STRIP_MASK,
    GWL_EXSTYLE,
    GWL_STYLE,
    WS_CAPTION,
    WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
    WS_THICKFRAME,
    Win32WindowHelper,
    WindowRect,
    virtual_key_code,
)


class _FakeMssSession:
    def __init__(self, session_id: int) -> None:
        self.session_id = session_id
        self.closed = False
        self.grab_calls = 0

    def grab(self, monitor: dict[str, int]) -> Any:
        if self.closed:
            raise RuntimeError(f"session {self.session_id} already closed")
        self.grab_calls += 1
        w = monitor["width"]
        h = monitor["height"]
        return SimpleNamespace(size=(w, h), bgra=bytes(w * h * 4))

    def close(self) -> None:
        self.closed = True


class _FakeWin32Backend:
    def __init__(self) -> None:
        self.windows: dict[int, dict[str, Any]] = {}
        self.foreground: int = 0
        self.cursor: tuple[int, int] = (0, 0)
        self.keys_down: set[int] = set()
        self.raise_on: dict[str, Exception] = {}
        self.calls: list[tuple[str, Any]] = []

    def _maybe_raise(self, name: str) -> None:
        exc = self.raise_on.get(name)
        if exc is not None:
            raise exc

    def add_window(
        self,
        hwnd: int,
        *,
        title: str = "Dead Frontier",
        process_name: str = "DeadFrontier.exe",
        pid: int = 1234,
        client_rect: Optional[WindowRect] = WindowRect(0, 0, 1280, 720),
        window_rect: Optional[WindowRect] = WindowRect(0, 0, 1280, 720),
        monitor_rect: Optional[WindowRect] = WindowRect(0, 0, 1920, 1080),
        visible: bool = True,
        style: int = WS_CAPTION | WS_THICKFRAME,
        ex_style: int = 0,
    ) -> None:
        self.windows[hwnd] = {
            "title": title,
            "process_name": process_name,
            "pid": pid,
            "client_rect": client_rect,
            "window_rect": window_rect,
            "monitor_rect": monitor_rect,
            "visible": visible,
            "style": style,
            "ex_style": ex_style,
        }

    def enum_windows(self) -> list[int]:
        self._maybe_raise("enum_windows")
        return list(self.windows.keys())

    def is_window(self, hwnd: int) -> bool:
        self._maybe_raise("is_window")
        return hwnd in self.windows

    def is_window_visible(self, hwnd: int) -> bool:
        self._maybe_raise("is_window_visible")
        info = self.windows.get(hwnd)
        return bool(info and info["visible"])

    def get_window_text(self, hwnd: int) -> str:
        self._maybe_raise("get_window_text")
        info = self.windows.get(hwnd)
        return info["title"] if info else ""

    def get_window_pid(self, hwnd: int) -> int:
        self._maybe_raise("get_window_pid")
        info = self.windows.get(hwnd)
        return info["pid"] if info else 0

    def get_process_name(self, pid: int) -> str:
        self._maybe_raise("get_process_name")
        for info in self.windows.values():
            if info["pid"] == pid:
                return info["process_name"]
        return ""

    def get_client_rect_screen(self, hwnd: int) -> Optional[WindowRect]:
        self._maybe_raise("get_client_rect_screen")
        info = self.windows.get(hwnd)
        return info["client_rect"] if info else None

    def get_window_rect(self, hwnd: int) -> Optional[WindowRect]:
        self._maybe_raise("get_window_rect")
        info = self.windows.get(hwnd)
        return info["window_rect"] if info else None

    def get_foreground_window(self) -> int:
        self._maybe_raise("get_foreground_window")
        return self.foreground

    def get_window_long(self, hwnd: int, index: int) -> int:
        self._maybe_raise("get_window_long")
        info = self.windows[hwnd]
        return info["style"] if index == GWL_STYLE else info["ex_style"]

    def set_window_long(self, hwnd: int, index: int, value: int) -> int:
        self._maybe_raise("set_window_long")
        self.calls.append(("set_window_long", (hwnd, index, value)))
        info = self.windows[hwnd]
        key = "style" if index == GWL_STYLE else "ex_style"
        prev = info[key]
        info[key] = value
        return prev

    def set_window_pos(
        self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
    ) -> bool:
        self._maybe_raise("set_window_pos")
        self.calls.append(("set_window_pos", (hwnd, x, y, width, height, flags)))
        info = self.windows.get(hwnd)
        if info is None:
            return False
        if width > 0 and height > 0:
            info["window_rect"] = WindowRect(x, y, x + width, y + height)
        return True

    def get_monitor_rect_for_window(self, hwnd: int) -> Optional[WindowRect]:
        self._maybe_raise("get_monitor_rect_for_window")
        info = self.windows.get(hwnd)
        return info["monitor_rect"] if info else None

    def is_key_down(self, vk_code: int) -> bool:
        self._maybe_raise("is_key_down")
        return vk_code in self.keys_down

    def get_cursor_pos(self) -> tuple[int, int]:
        self._maybe_raise("get_cursor_pos")
        return self.cursor


@pytest.mark.parametrize(
    "payload,exc_type",
    [
        ({"x": None, "y": 0.1, "w": 0.2, "h": 0.2}, TypeError),
        ({"x": 0.1, "y": 0.2, "w": "bad", "h": 0.2}, ValueError),
        ({"x": 0.1, "y": 0.2, "w": 0.2}, KeyError),
        ({}, KeyError),
    ],
)
def test_normalized_region_from_dict_rejects_invalid_values(
    payload: dict[str, Any], exc_type: type[Exception]
) -> None:
    with pytest.raises(exc_type):
        NormalizedRegion.from_dict(payload)


def test_normalized_region_from_dict_parses_numeric_strings() -> None:
    region = NormalizedRegion.from_dict(
        {"x": "0.1", "y": "0.2", "w": "0.3", "h": "0.4"}
    )
    assert region == NormalizedRegion(0.1, 0.2, 0.3, 0.4)


@pytest.mark.parametrize(
    "val",
    [float("nan"), float("inf"), float("-inf"), "nan", "inf"],
)
def test_normalized_region_from_dict_rejects_non_finite(val: Any) -> None:
    with pytest.raises(ValueError):
        NormalizedRegion.from_dict({"x": val, "y": 0.0, "w": 0.5, "h": 0.5})


def test_normalized_region_clamped_nan_does_not_become_one() -> None:
    clamped = NormalizedRegion(
        float("nan"), float("nan"), float("nan"), float("nan")
    ).clamped()
    assert clamped.x == 0.0
    assert clamped.y == 0.0
    assert clamped.w == 0.0
    assert clamped.h == 0.0


def test_normalized_region_to_pixel_rect_handles_invalid_and_empty() -> None:
    assert region_to_pixel_rect(
        WindowRect(0, 0, 0, 0), NormalizedRegion(0.1, 0.1, 0.5, 0.5)
    ) == PixelRect(0, 0, 0, 0)
    assert region_to_pixel_rect(
        WindowRect(0, 0, 100, 100), NormalizedRegion(0.5, 0.5, 0.0, 0.5)
    ) == PixelRect(0, 0, 0, 0)


def test_frame_diff_score_mismatched_and_empty_shapes() -> None:
    assert frame_diff_score(
        np.zeros((0, 0), dtype=np.uint8), np.zeros((4, 4), dtype=np.uint8)
    ) == 0.0
    assert frame_diff_score(
        np.zeros((4, 0), dtype=np.uint8), np.zeros((0, 4), dtype=np.uint8)
    ) == 0.0
    a = np.zeros((10, 20), dtype=np.uint8)
    b = np.full((5, 7), 255, dtype=np.uint8)
    assert frame_diff_score(a, b) == pytest.approx(1.0)


def test_frame_diff_score_mismatched_1d_arrays_do_not_crash() -> None:
    score = frame_diff_score(
        np.zeros((10,), dtype=np.uint8), np.full((20,), 255, dtype=np.uint8)
    )
    assert 0.0 <= score <= 1.0


def test_frame_diff_score_single_channel_3d_array_does_not_crash() -> None:
    a = np.zeros((4, 4, 1), dtype=np.uint8)
    b = np.full((4, 4, 1), 255, dtype=np.uint8)
    assert frame_diff_score(a, b) == pytest.approx(1.0)


def test_frame_diff_score_float_unit_range_preserves_difference() -> None:
    a = np.zeros((4, 4), dtype=np.float32)
    b = np.full((4, 4), 0.9, dtype=np.float32)
    assert frame_diff_score(a, b) > 0.5


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "P", "1"])
@pytest.mark.parametrize("size", [(0, 0), (1, 1)])
@pytest.mark.parametrize("pad", [0, 4])
def test_preprocess_hud_and_loot_crop_edge_modes_and_sizes(
    mode: str, size: tuple[int, int], pad: int
) -> None:
    img = Image.new(mode, size)
    hud = preprocess_hud_crop(img, pad=pad)
    loot = preprocess_loot_crop(img, pad=pad)
    assert hud.mode == "RGB"
    assert loot.mode == "RGB"
    if size == (0, 0):
        assert hud.size == (pad * 2, pad * 2)
        assert loot.size == (pad * 2, pad * 2)
    else:
        assert hud.size == (size[0] * 3 + pad * 2, size[1] * 3 + pad * 2)
        assert loot.size == (size[0] + pad * 2, size[1] + pad * 2)


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "P", "1"])
@pytest.mark.parametrize("pad", [0, 4])
def test_preprocess_white_hud_crop_1x1_edge_modes(mode: str, pad: int) -> None:
    img = Image.new(mode, (1, 1))
    out = preprocess_white_hud_crop(img, pad=pad)
    assert out.mode == "RGB"
    assert out.size == (2 + pad * 2, 2 + pad * 2)


def test_preprocess_white_hud_crop_0x0_default_scale_does_not_crash() -> None:
    out = preprocess_white_hud_crop(Image.new("RGB", (0, 0)), pad=0)
    assert out.size == (0, 0)


def test_preprocess_white_hud_crop_0x0_scale_1_ok() -> None:
    out = preprocess_white_hud_crop(Image.new("RGB", (0, 0)), scale=1, pad=0)
    assert out.size == (0, 0)


def test_screen_grabber_close_from_main_allows_worker_thread_reuse() -> None:
    created: list[_FakeMssSession] = []

    def factory() -> _FakeMssSession:
        sess = _FakeMssSession(len(created))
        created.append(sess)
        return sess

    grabber = ScreenGrabber(mss_factory=factory)
    rect = PixelRect(0, 0, 8, 8)
    ready = threading.Event()
    proceed = threading.Event()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            grabber.grab_rect(rect)
            ready.set()
            proceed.wait(timeout=2.0)
            grabber.grab_rect(rect)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    assert ready.wait(timeout=2.0)
    grabber.close()
    proceed.set()
    thread.join(timeout=2.0)

    assert not errors
    assert len(created) == 2
    assert created[0].closed is True
    assert created[1].closed is False


@pytest.mark.parametrize(
    "raw_output",
    [
        None,
        [],
        (None, None),
        ([[], [None], [[[0, 0], [10, 10]]]], None),
        ([[[[0, 0], [10, 10]], "", 0.9]], None),
        ([[[[0, 0], [10, 10]], "   ", 0.9]], None),
        ([(None, "XP: 100", 0.9)], None),
        ("corrupt", None),
    ],
)
def test_rapid_ocr_engine_tolerates_malformed_empty_outputs(raw_output: Any) -> None:
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: raw_output),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert isinstance(res.text, str)


def test_rapid_ocr_engine_handles_empty_tuple_output() -> None:
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: ()),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert res.text == ""
    assert res.lines == ()


def test_rapid_ocr_engine_handles_non_numeric_confidence() -> None:
    raw = ([([[0, 0], [10, 0], [10, 10], [0, 10]], "XP: 10", "bad")], None)
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: raw),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert res.text == "XP: 10"


def test_rapid_ocr_engine_skips_none_text() -> None:
    raw = ([([[0, 0], [10, 0], [10, 10], [0, 10]], None, 0.9)], None)
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: raw),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert res.text == ""
    assert res.lines == ()


def test_rapid_ocr_engine_handles_numpy_box_array() -> None:
    box = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], dtype=np.float32)
    raw = ([(box, "XP: 50", 0.95)], None)
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: raw),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert res.text == "XP: 50"


def test_rapid_ocr_engine_nan_box_and_nan_confidence() -> None:
    nan = float("nan")
    raw = (
        [
            ([[nan, nan], [nan, nan]], "A", nan),
            ([[0, 0], [10, 0], [10, 10], [0, 10]], "B", 0.8),
        ],
        None,
    )
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _arr: raw),
        enable_preprocessing=False,
    )
    res = engine.read_text(Image.new("RGB", (20, 20)))
    assert len(res.lines) == 2
    assert math.isfinite(res.confidence)
    assert 0.0 <= res.confidence <= 1.0


def test_sort_ocr_lines_edge_cases() -> None:
    assert _sort_ocr_lines([]) == []
    single = OcrLine("only", 0.9, ())
    assert _sort_ocr_lines([single]) == [single]

    lines = [
        OcrLine("empty", 0.9, ()),
        OcrLine("inf", 0.9, ((float("inf"), float("inf")),)),
        OcrLine("nan", 0.9, ((float("nan"), float("nan")),)),
        OcrLine("normal", 0.9, ((10.0, 20.0), (50.0, 30.0))),
    ]
    ordered = _sort_ocr_lines(lines)
    assert len(ordered) == 4


def test_coerce_pil_image_edge_cases() -> None:
    img = Image.new("RGB", (4, 4))
    assert _coerce_pil_image(img) is img
    arr_img = _coerce_pil_image(np.zeros((4, 4, 3), dtype=np.uint8))
    assert arr_img.size == (4, 4)
    with pytest.raises(TypeError):
        _coerce_pil_image(None)
    with pytest.raises(TypeError):
        _coerce_pil_image(np.zeros((4, 4, 3), dtype=np.float32))


def test_to_hud_text_mask_edge_cases() -> None:
    empty_mask = to_hud_text_mask(Image.new("RGB", (0, 0)))
    assert empty_mask.shape == (0, 0)

    white_mask = to_hud_text_mask(Image.new("RGB", (2, 2), (255, 255, 255)))
    assert int((white_mask == 255).sum()) == 4

    yellow_off = to_hud_text_mask(
        Image.new("RGB", (2, 2), (255, 220, 40)), include_yellow=False
    )
    yellow_on = to_hud_text_mask(
        Image.new("RGB", (2, 2), (255, 220, 40)), include_yellow=True
    )
    assert int((yellow_off == 255).sum()) == 0
    assert int((yellow_on == 255).sum()) == 4

    big_mask = to_hud_text_mask(Image.new("RGB", (300, 120), (0, 0, 0)))
    assert big_mask.shape == (48, 128)


def test_to_hud_text_mask_degenerate_zero_height_wide_image() -> None:
    mask = to_hud_text_mask(Image.new("RGB", (200, 0)))
    assert mask.size == 0


def test_looks_like_loot_modal_edge_cases() -> None:
    assert _looks_like_loot_modal(np.zeros((0, 0), dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.zeros((4, 4, 3), dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.zeros((10,), dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.full((20, 40), 255, dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.zeros((20, 40), dtype=np.uint8)) is False

    modal = np.full((30, 60), 20, dtype=np.uint8)
    modal[2:5, 20:26] = 220
    modal[18:20, 20:26] = 160
    assert _looks_like_loot_modal(modal) is True


@pytest.mark.parametrize(
    "spec",
    ["", "   ", "UNKNOWN", "é", "日本語", "0x00", "0x100", "0xZZ", 0, -1, 256],
)
def test_virtual_key_code_rejects_invalid_inputs(spec: Any) -> None:
    with pytest.raises(ValueError):
        virtual_key_code(spec)


def test_virtual_key_code_rejects_bool() -> None:
    with pytest.raises((TypeError, ValueError)):
        virtual_key_code(True)


def test_window_rect_inverted_zero_and_minimized() -> None:
    inverted = WindowRect(100, 100, 50, 50)
    assert inverted.width == 0
    assert inverted.height == 0
    assert inverted.area == 0
    assert inverted.is_valid is False

    zero = WindowRect(0, 0, 0, 0)
    assert zero.is_valid is False
    assert zero.to_mss_monitor() == {"left": 0, "top": 0, "width": 0, "height": 0}

    minimized = WindowRect(-32000, -32000, -31840, -31972)
    assert minimized.width == 160
    assert minimized.height == 28
    assert minimized.is_valid is True


def test_win32_window_helper_missing_process_and_browser_exclusion() -> None:
    backend = _FakeWin32Backend()
    backend.add_window(1, title="Dead Frontier", process_name="")
    backend.add_window(2, title="Dead Frontier Wiki", process_name="chrome.exe", pid=2)
    backend.add_window(
        3, title="DF Companion", process_name="DeadFrontier.exe", pid=3
    )

    helper = Win32WindowHelper(backend=backend)
    matches = helper.find_matching_windows()
    assert [w.hwnd for w in matches] == [1]


def test_win32_window_helper_borderless_toggle_and_restore_edge_cases() -> None:
    backend = _FakeWin32Backend()
    backend.add_window(10, monitor_rect=None)
    backend.add_window(
        20,
        window_rect=WindowRect(100, 50, 1380, 770),
        monitor_rect=WindowRect(0, 0, 1920, 1080),
        style=WS_CAPTION | WS_THICKFRAME,
        ex_style=0,
    )
    helper = Win32WindowHelper(backend=backend)

    assert helper.enable_borderless(999) is False
    assert helper.restore_borderless(999) is False
    assert helper.toggle_borderless(10) is False
    assert helper.is_borderless(10) is False

    assert helper.toggle_borderless(20) is True
    assert helper.is_borderless(20) is True
    assert (backend.windows[20]["style"] & BORDERLESS_STRIP_MASK) == 0
    assert backend.windows[20]["window_rect"] == WindowRect(0, 0, 1920, 1080)

    assert helper.enable_borderless(20) is True
    assert helper.toggle_borderless(20) is False
    assert helper.is_borderless(20) is False
    assert backend.windows[20]["style"] == (WS_CAPTION | WS_THICKFRAME)
    assert backend.windows[20]["window_rect"] == WindowRect(100, 50, 1380, 770)

    assert helper.enable_borderless(20) is True
    del backend.windows[20]
    assert helper.restore_borderless(20) is False
    assert helper.is_borderless(20) is False


def test_win32_window_helper_click_through_preserves_layered() -> None:
    backend = _FakeWin32Backend()
    backend.add_window(30, ex_style=0)
    helper = Win32WindowHelper(backend=backend)

    assert helper.is_click_through(30) is False
    helper.set_click_through(30, True)
    assert helper.is_click_through(30) is True
    helper.set_click_through(30, False)
    assert helper.is_click_through(30) is False
    assert backend.windows[30]["ex_style"] & WS_EX_LAYERED
    assert not (backend.windows[30]["ex_style"] & WS_EX_TRANSPARENT)


def test_win32_window_helper_survives_oserror_during_enum() -> None:
    backend = _FakeWin32Backend()
    backend.add_window(1, title="Dead Frontier", process_name="DeadFrontier.exe")
    backend.raise_on["get_window_text"] = OSError("access denied")
    helper = Win32WindowHelper(backend=backend)
    assert helper.find_matching_windows() == []
