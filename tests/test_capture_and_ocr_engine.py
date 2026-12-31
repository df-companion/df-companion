from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sys
import threading
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from df_tracker.capture import (
    CaptureEvent,
    CaptureStatus,
    CaptureWorker,
    DEFAULT_CAPTURE_REGIONS,
    INNER_CITY_CAPTURE_REGIONS,
    KeyReleasePoller,
    NormalizedRegion,
    OUTPOST_CAPTURE_REGIONS,
    OcrLine,
    OcrResult,
    PixelRect,
    RapidOcrEngine,
    ScreenGrabber,
    Win32WindowHelper,
    WindowRect,
    frame_diff_score,
    preprocess_hud_crop,
    preprocess_white_hud_crop,
    region_to_pixel_rect,
    virtual_key_code,
)
from df_tracker.capture.win32_window import (
    BORDERLESS_STRIP_MASK,
    CtypesWin32Backend,
    GWL_EXSTYLE,
    GWL_STYLE,
    VK_F,
    WS_BORDER,
    WS_CAPTION,
    WS_EX_CLIENTEDGE,
    WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
    WS_EX_WINDOWEDGE,
    WS_MAXIMIZEBOX,
    WS_MINIMIZEBOX,
    WS_POPUP,
    WS_SYSMENU,
    WS_THICKFRAME,
)
from df_tracker.core.models import (
    CashReading,
    ExpBoostReading,
    LootKind,
    LootReading,
    XpReading,
)
from df_tracker.data.item_catalog import ItemCatalog


@dataclass
class FakeWindowEntry:
    hwnd: int
    title: str
    process_name: str
    pid: int
    client_origin: tuple[int, int]
    client_size: tuple[int, int]
    window_rect: WindowRect
    style: int = WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU | WS_BORDER
    ex_style: int = WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE
    is_visible: bool = True
    monitor_rect: WindowRect = field(default_factory=lambda: WindowRect(0, 0, 1920, 1080))


class FakeWin32Backend:
    def __init__(self, windows: Optional[list[FakeWindowEntry]] = None) -> None:
        self.windows: dict[int, FakeWindowEntry] = {
            w.hwnd: w for w in (windows or [])
        }
        self.foreground_hwnd: int = 0
        self.key_states: dict[int, bool] = {}
        self.set_window_pos_calls: list[tuple[int, int, int, int, int, int]] = []

    def enum_windows(self) -> list[int]:
        return list(self.windows.keys())

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def is_window_visible(self, hwnd: int) -> bool:
        entry = self.windows.get(hwnd)
        return bool(entry and entry.is_visible)

    def get_window_text(self, hwnd: int) -> str:
        entry = self.windows.get(hwnd)
        return entry.title if entry else ""

    def get_window_pid(self, hwnd: int) -> int:
        entry = self.windows.get(hwnd)
        return entry.pid if entry else 0

    def get_process_name(self, pid: int) -> str:
        for entry in self.windows.values():
            if entry.pid == pid:
                return entry.process_name
        return ""

    def get_client_rect_screen(self, hwnd: int) -> Optional[WindowRect]:
        entry = self.windows.get(hwnd)
        if entry is None:
            return None
        ox, oy = entry.client_origin
        cw, ch = entry.client_size
        return WindowRect(ox, oy, ox + cw, oy + ch)

    def get_window_rect(self, hwnd: int) -> Optional[WindowRect]:
        entry = self.windows.get(hwnd)
        return entry.window_rect if entry else None

    def get_foreground_window(self) -> int:
        return self.foreground_hwnd

    def get_window_long(self, hwnd: int, index: int) -> int:
        entry = self.windows[hwnd]
        if index == GWL_STYLE:
            return entry.style
        if index == GWL_EXSTYLE:
            return entry.ex_style
        return 0

    def set_window_long(self, hwnd: int, index: int, value: int) -> int:
        entry = self.windows[hwnd]
        prev = self.get_window_long(hwnd, index)
        if index == GWL_STYLE:
            entry.style = value
        elif index == GWL_EXSTYLE:
            entry.ex_style = value
        return prev

    def set_window_pos(
        self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
    ) -> bool:
        self.set_window_pos_calls.append((hwnd, x, y, width, height, flags))
        entry = self.windows.get(hwnd)
        if entry is None:
            return False
        if width > 0 and height > 0:
            entry.window_rect = WindowRect(x, y, x + width, y + height)
            entry.client_origin = (x, y)
            entry.client_size = (width, height)
        return True

    def get_monitor_rect_for_window(self, hwnd: int) -> Optional[WindowRect]:
        entry = self.windows.get(hwnd)
        return entry.monitor_rect if entry else None

    def is_key_down(self, vk_code: int) -> bool:
        return bool(self.key_states.get(vk_code, False))


def test_win32_helper_locates_dead_frontier_client_and_ignores_tracker_and_hidden_windows() -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowEntry(
                hwnd=10,
                title="DF Companion - Dead Frontier Companion",
                process_name="python.exe",
                pid=100,
                client_origin=(50, 50),
                client_size=(800, 600),
                window_rect=WindowRect(42, 20, 858, 658),
            ),
            FakeWindowEntry(
                hwnd=20,
                title="Dead Frontier",
                process_name="DeadFrontier.exe",
                pid=200,
                client_origin=(0, 0),
                client_size=(0, 0),
                window_rect=WindowRect(0, 0, 0, 0),
                is_visible=False,
            ),
            FakeWindowEntry(
                hwnd=30,
                title="Dead Frontier Standalone Client",
                process_name="DeadFrontier.exe",
                pid=300,
                client_origin=(108, 131),
                client_size=(1280, 720),
                window_rect=WindowRect(100, 100, 1396, 859),
            ),
        ]
    )
    backend.foreground_hwnd = 30
    helper = Win32WindowHelper(backend=backend)

    found = helper.find_game_window()

    assert found is not None
    assert found.hwnd == 30
    assert found.process_name == "DeadFrontier.exe"
    assert found.client_rect == WindowRect(108, 131, 1388, 851)
    assert found.client_rect.width == 1280
    assert found.client_rect.height == 720
    assert found.is_foreground is True
    assert helper.is_window_foreground(30) is True
    assert helper.is_window_foreground(10) is False


def test_win32_helper_matches_by_process_name_even_when_title_differs() -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowEntry(
                hwnd=44,
                title="UnityPlayer",
                process_name="DFStandalone.exe",
                pid=404,
                client_origin=(20, 40),
                client_size=(1600, 900),
                window_rect=WindowRect(12, 10, 1628, 948),
            )
        ]
    )
    helper = Win32WindowHelper(backend=backend)

    found = helper.find_game_window()

    assert found is not None
    assert found.hwnd == 44
    assert found.is_foreground is False


def test_win32_helper_toggles_and_restores_borderless_windowed_style() -> None:
    original_rect = WindowRect(120, 80, 1416, 839)
    entry = FakeWindowEntry(
        hwnd=55,
        title="Dead Frontier",
        process_name="DeadFrontier.exe",
        pid=505,
        client_origin=(128, 111),
        client_size=(1280, 720),
        window_rect=original_rect,
        monitor_rect=WindowRect(0, 0, 2560, 1440),
    )
    original_style = entry.style
    original_ex_style = entry.ex_style
    backend = FakeWin32Backend([entry])
    helper = Win32WindowHelper(backend=backend)

    enabled = helper.toggle_borderless(55)

    assert enabled is True
    assert helper.is_borderless(55) is True
    assert (entry.style & BORDERLESS_STRIP_MASK) == 0
    assert (entry.style & WS_POPUP) == WS_POPUP
    assert (entry.ex_style & (WS_EX_CLIENTEDGE | WS_EX_WINDOWEDGE)) == 0
    assert entry.window_rect == WindowRect(0, 0, 2560, 1440)

    enabled_after_restore = helper.toggle_borderless(55)

    assert enabled_after_restore is False
    assert helper.is_borderless(55) is False
    assert entry.style == original_style
    assert entry.ex_style == original_ex_style
    assert entry.window_rect == original_rect


def test_win32_helper_sets_and_clears_overlay_click_through_styles() -> None:
    entry = FakeWindowEntry(
        hwnd=77,
        title="DF Companion Overlay",
        process_name="python.exe",
        pid=707,
        client_origin=(10, 10),
        client_size=(300, 120),
        window_rect=WindowRect(10, 10, 310, 130),
        ex_style=0,
    )
    backend = FakeWin32Backend([entry])
    helper = Win32WindowHelper(backend=backend)

    assert helper.is_click_through(77) is False

    new_ex = helper.set_click_through(77, True)

    assert (new_ex & (WS_EX_TRANSPARENT | WS_EX_LAYERED)) == (
        WS_EX_TRANSPARENT | WS_EX_LAYERED
    )
    assert helper.is_click_through(77) is True

    restored_ex = helper.set_click_through(77, False)

    assert (restored_ex & WS_EX_TRANSPARENT) == 0
    assert (restored_ex & WS_EX_LAYERED) == WS_EX_LAYERED
    assert helper.is_click_through(77) is False


def test_key_release_poller_emits_single_release_event_for_default_and_custom_keys() -> None:
    backend = FakeWin32Backend()
    poller = KeyReleasePoller(backend=backend)

    assert poller.vk_code == VK_F == virtual_key_code("F")
    assert poller.poll() is False

    backend.key_states[VK_F] = True
    assert poller.poll() is False
    assert poller.poll() is False

    backend.key_states[VK_F] = False
    assert poller.poll() is True
    assert poller.poll() is False

    poller.set_key("E")
    vk_e = virtual_key_code("E")
    assert poller.vk_code == vk_e

    backend.key_states[vk_e] = True
    assert poller.poll(is_target_foreground=False) is False
    poller_fg = KeyReleasePoller(backend=backend, key="E", require_foreground=True)
    assert poller_fg.poll(is_target_foreground=False) is False
    backend.key_states[vk_e] = False
    assert poller_fg.poll(is_target_foreground=False) is False

    backend.key_states[vk_e] = True
    assert poller_fg.poll(is_target_foreground=True) is False
    backend.key_states[vk_e] = False
    assert poller_fg.poll(is_target_foreground=True) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_ctypes_win32_backend_enumerates_live_windows_safely() -> None:
    backend = CtypesWin32Backend()
    hwnds = backend.enum_windows()
    fg = backend.get_foreground_window()

    assert isinstance(hwnds, list)
    assert all(isinstance(h, int) for h in hwnds)
    assert isinstance(fg, int)
    assert isinstance(backend.is_key_down(VK_F), bool)


def test_region_to_pixel_rect_converts_and_clamps_within_window_bounds() -> None:
    win_rect = WindowRect(100, 200, 1100, 700)

    inside = region_to_pixel_rect(win_rect, NormalizedRegion(0.1, 0.2, 0.3, 0.4))
    assert inside == PixelRect(left=200, top=300, width=300, height=200)
    assert inside.to_mss_monitor() == {"left": 200, "top": 300, "width": 300, "height": 200}

    overflow = region_to_pixel_rect(win_rect, NormalizedRegion(-0.2, 0.8, 1.5, 0.5))
    assert overflow.left == 100
    assert overflow.right <= 1100
    assert overflow.top == 600
    assert overflow.bottom == 700
    assert overflow.width == 1000
    assert overflow.height == 100


class _FakeMssShot:
    def __init__(self, image: Image.Image) -> None:
        rgb = image.convert("RGB")
        self.size = rgb.size
        r, g, b = rgb.split()
        alpha = Image.new("L", rgb.size, 255)
        self.bgra = Image.merge("RGBA", (b, g, r, alpha)).tobytes()


class _FakeMssSession:
    def __init__(self, desktop_image: Image.Image) -> None:
        self.desktop = desktop_image
        self.grabbed_monitors: list[dict[str, int]] = []
        self.closed = False

    def grab(self, monitor: dict[str, int]) -> _FakeMssShot:
        self.grabbed_monitors.append(dict(monitor))
        box = (
            monitor["left"],
            monitor["top"],
            monitor["left"] + monitor["width"],
            monitor["top"] + monitor["height"],
        )
        return _FakeMssShot(self.desktop.crop(box))

    def close(self) -> None:
        self.closed = True


def test_screen_grabber_captures_normalized_crop_via_mss_backend() -> None:
    desktop = Image.new("RGB", (400, 300), (10, 20, 30))
    draw = ImageDraw.Draw(desktop)
    draw.rectangle((120, 60, 220, 110), fill=(210, 140, 60))

    session = _FakeMssSession(desktop)
    grabber = ScreenGrabber(mss_factory=lambda: session)
    try:
        win_rect = WindowRect(100, 50, 300, 250)
        crop = grabber.grab_region(win_rect, NormalizedRegion(0.1, 0.05, 0.5, 0.25))
        assert crop.size == (100, 50)
        assert crop.getpixel((10, 10)) == (210, 140, 60)
        assert session.grabbed_monitors[-1] == {
            "left": 120,
            "top": 60,
            "width": 100,
            "height": 50,
        }
    finally:
        grabber.close()
    assert session.closed is True
    assert set(DEFAULT_CAPTURE_REGIONS.keys()) >= {"xp", "cash", "loot", "outpost_sidebar"}


def test_default_inner_city_and_outpost_capture_region_presets_match_updated_hud() -> None:
    assert set(DEFAULT_CAPTURE_REGIONS.keys()) >= {
        "xp",
        "boost",
        "cash",
        "loot",
        "outpost_sidebar",
    }
    assert DEFAULT_CAPTURE_REGIONS == INNER_CITY_CAPTURE_REGIONS
    assert set(OUTPOST_CAPTURE_REGIONS.keys()) >= {
        "xp",
        "boost",
        "cash",
        "loot",
        "outpost_sidebar",
    }

    xp = INNER_CITY_CAPTURE_REGIONS["xp"]
    assert xp.x == pytest.approx(0.0, abs=0.02)
    assert xp.y == pytest.approx(0.17, abs=0.02)
    assert xp.w == pytest.approx(0.26, abs=0.04)
    assert xp.h == pytest.approx(0.06, abs=0.02)

    boost = INNER_CITY_CAPTURE_REGIONS["boost"]
    assert boost.x == pytest.approx(0.0, abs=0.02)
    assert boost.y == pytest.approx(0.30, abs=0.03)
    assert boost.w == pytest.approx(0.20, abs=0.04)
    assert boost.h == pytest.approx(0.08, abs=0.03)

    loot = INNER_CITY_CAPTURE_REGIONS["loot"]
    assert loot.x + loot.w / 2.0 == pytest.approx(0.5, abs=0.05)
    assert loot.y + loot.h / 2.0 == pytest.approx(0.47, abs=0.08)

    for preset in (INNER_CITY_CAPTURE_REGIONS, OUTPOST_CAPTURE_REGIONS):
        sidebar = preset["outpost_sidebar"]
        assert sidebar.x == pytest.approx(0.04, abs=0.02)
        assert sidebar.y == pytest.approx(0.22, abs=0.02)
        assert sidebar.w == pytest.approx(0.21, abs=0.03)
        assert sidebar.h == pytest.approx(0.38, abs=0.04)
        for region in preset.values():
            assert 0.0 <= region.x <= 1.0
            assert 0.0 <= region.y <= 1.0
            assert region.w > 0.0
            assert region.h > 0.0
            assert region.x + region.w <= 1.0
            assert region.y + region.h <= 1.0


def test_frame_diff_score_detects_identical_vs_changed_loot_crops() -> None:
    dark = Image.new("RGB", (200, 60), (12, 10, 8))
    dark_copy = Image.new("RGB", (200, 60), (12, 10, 8))
    white = Image.new("RGB", (200, 60), (255, 255, 255))
    popup = dark.copy()
    ImageDraw.Draw(popup).rectangle((20, 12, 180, 48), fill=(230, 220, 200))

    assert frame_diff_score(dark, dark_copy) == pytest.approx(0.0)
    assert frame_diff_score(Image.new("RGB", (20, 20), (0, 0, 0)), white) == pytest.approx(1.0)
    popup_score = frame_diff_score(dark, popup)
    assert 0.1 < popup_score < 0.9


def test_preprocess_hud_crop_upscales_and_enhances_contrast_with_padding() -> None:
    raw = Image.new("RGB", (100, 24), (14, 10, 8))
    ImageDraw.Draw(raw).rectangle((10, 6, 90, 18), fill=(232, 216, 192))

    processed = preprocess_hud_crop(raw, scale=3, pad=16)

    assert processed.mode == "RGB"
    assert processed.size == (100 * 3 + 32, 24 * 3 + 32)
    arr = np.asarray(processed)
    assert int(arr.min()) == 0
    assert int(arr.max()) == 255


def _load_hud_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    ):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _render_df_hud_crop(
    text: str,
    width: int,
    height: int,
    font_size: int = 13,
    text_color: tuple[int, int, int] = (232, 216, 192),
    bg_color: tuple[int, int, int] = (14, 10, 8),
) -> Image.Image:
    image = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(image)
    font = _load_hud_font(font_size)
    draw.multiline_text((8, 6), text, fill=text_color, font=font, spacing=5)
    return image


@pytest.fixture(scope="module")
def real_ocr_engine() -> RapidOcrEngine:
    return RapidOcrEngine()


def test_rapid_ocr_engine_initializes_lazily_on_first_read() -> None:
    calls: list[int] = []

    def fake_factory() -> Any:
        calls.append(1)

        def _run(_img: Any) -> tuple[list[Any], list[float]]:
            return (
                [[[[0, 0], [10, 0], [10, 10], [0, 10]], "Cash: $500", 0.99]],
                [0.01],
            )

        return _run

    engine = RapidOcrEngine(engine_factory=fake_factory)
    assert engine.is_initialized is False
    assert len(calls) == 0

    img = Image.new("RGB", (64, 24), (10, 10, 10))
    reading, ocr_res = engine.read_cash(img)

    assert engine.is_initialized is True
    assert len(calls) == 1
    assert reading == CashReading(amount=500, raw_text="Cash: $500")
    assert ocr_res.text == "Cash: $500"

    engine.read_text(img)
    assert len(calls) == 1


def test_rapid_ocr_reads_synthetic_inner_city_xp_hud_image(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    crop = _render_df_hud_crop("Lv. 179: 5,117K / 7,000K (73%)", width=270, height=28)

    reading, ocr_res = real_ocr_engine.read_xp(crop)

    assert reading is not None, f"Failed to parse XP from OCR text: {ocr_res.text!r}"
    assert reading.level == 179
    assert reading.current_xp == 5_117_000
    assert reading.target_xp == 7_000_000
    assert reading.percent == pytest.approx(73.0)


def test_preprocess_white_hud_crop_isolates_white_text_from_textured_asphalt_and_color_clutter() -> None:
    rng = np.random.default_rng(42)
    asphalt = rng.integers(85, 175, size=(32, 140, 1), dtype=np.uint8)
    canvas = np.repeat(asphalt, 3, axis=2)
    canvas[4:28, 4:34] = (245, 205, 65)
    canvas[4:28, 105:135] = (65, 225, 75)
    raw = Image.fromarray(canvas, mode="RGB")
    draw = ImageDraw.Draw(raw)
    draw.rectangle((48, 8, 92, 24), fill=(0, 0, 0))
    draw.rectangle((50, 10, 90, 22), fill=(255, 255, 255))

    processed = preprocess_white_hud_crop(raw, scale=3, pad=16)

    assert processed.mode == "RGB"
    assert processed.size == (140 * 3 + 32, 32 * 3 + 32)
    arr = np.asarray(processed)
    assert int(arr[0, 0, 0]) == 255
    assert int(arr[-1, -1, 0]) == 255
    yellow_region = arr[16 + 18 : 16 + 72, 16 + 18 : 16 + 90]
    green_region = arr[16 + 18 : 16 + 72, 16 + 320 : 16 + 395]
    text_core = arr[16 + 36 : 16 + 60, 16 + 156 : 16 + 264]
    assert float(yellow_region.mean()) > 250.0
    assert float(green_region.mean()) > 250.0
    assert float(text_core.mean()) < 10.0


def _render_textured_asphalt_white_hud_crop(
    text: str,
    width: int = 290,
    height: int = 34,
    font_size: int = 15,
) -> Image.Image:
    rng = np.random.default_rng(180)
    base = rng.integers(90, 165, size=(height, width, 1), dtype=np.uint8)
    tint = rng.integers(-8, 9, size=(height, width, 3), dtype=np.int16)
    bg = np.clip(np.repeat(base, 3, axis=2).astype(np.int16) + tint, 0, 255).astype(np.uint8)
    bg[2:14, 15:75] = np.clip(bg[2:14, 15:75].astype(np.int16) + 25, 0, 185).astype(np.uint8)
    bg[16:30, 180:255] = (175, 145, 70)
    image = Image.fromarray(bg, mode="RGB")
    draw = ImageDraw.Draw(image)
    font = _load_hud_font(font_size)
    draw.text(
        (8, 8),
        text,
        fill=(255, 255, 255),
        font=font,
        stroke_width=1,
        stroke_fill=(0, 0, 0),
    )
    return image


def test_rapid_ocr_reads_white_outlined_lvl_xp_on_textured_grey_asphalt(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    crop = _render_textured_asphalt_white_hud_crop("LVL 180: 509,739 / 7,000K (7%)")

    white_only_res = real_ocr_engine.read_text(
        preprocess_white_hud_crop(crop), preprocess=False, joiner=" "
    )
    assert "180" in white_only_res.text
    assert "509" in white_only_res.text

    reading, ocr_res = real_ocr_engine.read_xp(crop)

    assert reading is not None, f"Failed to parse textured asphalt XP from: {ocr_res.text!r}"
    assert reading.level == 180
    assert reading.current_xp == 509_739
    assert reading.target_xp == 7_000_000
    assert reading.percent == pytest.approx(7.0)
    assert reading.precision_step == 1


def test_rapid_ocr_read_xp_tries_white_hud_first_and_falls_back_to_standard_and_raw(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    seen_shapes: list[tuple[int, int]] = []

    def fake_factory_fallback_to_raw() -> Any:
        def _run(arr: np.ndarray) -> tuple[list[Any], list[float]]:
            seen_shapes.append((int(arr.shape[1]), int(arr.shape[0])))
            if len(seen_shapes) < 5:
                return ([], [0.01])
            return (
                [[[[0, 0], [10, 0], [10, 10], [0, 10]], "LVL 180: 509,739 / 7,000K (7%)", 0.96]],
                [0.01],
            )

        return _run

    stub_engine = RapidOcrEngine(engine_factory=fake_factory_fallback_to_raw)
    sample = Image.new("RGB", (120, 28), (100, 100, 100))
    reading, ocr_res = stub_engine.read_xp(sample)

    assert reading is not None
    assert reading.level == 180
    assert reading.current_xp == 509_739
    assert len(seen_shapes) == 5
    assert seen_shapes[0][0] > sample.width
    assert seen_shapes[-1] == (120, 28)

    amber_crop = _render_df_hud_crop(
        "LVL 180: 509,739 / 7,000K (7%)",
        width=280,
        height=30,
        font_size=14,
        text_color=(215, 155, 55),
        bg_color=(14, 10, 8),
    )
    amber_reading, amber_res = real_ocr_engine.read_xp(amber_crop)
    assert amber_reading is not None, f"Fallback failed on amber XP crop: {amber_res.text!r}"
    assert amber_reading.level == 180
    assert amber_reading.current_xp == 509_739
    assert amber_reading.target_xp == 7_000_000
    assert amber_reading.percent == pytest.approx(7.0)
    assert amber_reading.precision_step == 1


def test_rapid_ocr_reads_synthetic_inner_city_green_exp_boost_image(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    crop = _render_df_hud_crop(
        "+312% EXP BOOST",
        width=200,
        height=30,
        font_size=14,
        text_color=(87, 217, 71),
        bg_color=(14, 10, 8),
    )

    reading, ocr_res = real_ocr_engine.read_exp_boost(crop)

    assert reading is not None, f"Failed to parse green boost from: {ocr_res.text!r}"
    assert reading.exp_boost_percent == 312
    assert reading.boost_multiplier == pytest.approx(4.12)


def test_rapid_ocr_reads_synthetic_cash_hud_image(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    crop = _render_df_hud_crop("Cash: $12,450", width=160, height=28)

    reading, ocr_res = real_ocr_engine.read_cash(crop)

    assert reading is not None, f"Failed to parse Cash from OCR text: {ocr_res.text!r}"
    assert reading.amount == 12_450


def test_rapid_ocr_reads_synthetic_loot_popup_image(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    crop = _render_df_hud_crop("You found 45 x 5.56mm Rifle Ammo", width=290, height=28)

    reading, ocr_res = real_ocr_engine.read_loot(crop)

    assert reading is not None, f"Failed to parse Loot from OCR text: {ocr_res.text!r}"
    assert reading.kind == LootKind.ITEM
    assert reading.quantity == 45
    assert reading.item_name == "5.56mm Rifle Ammo"


def test_rapid_ocr_reads_synthetic_outpost_sidebar_image(
    real_ocr_engine: RapidOcrEngine,
) -> None:
    sidebar_text = (
        "Athlete Level 179\n"
        "5,117,625 / 7,000,000\n"
        "Cash: $12,450\n"
        "+50% Exp Boost\n"
        "OUTPOST IS UNDER ATTACK!"
    )
    crop = _render_df_hud_crop(sidebar_text, width=250, height=118)

    reading, ocr_res = real_ocr_engine.read_outpost_sidebar(crop)

    assert reading is not None, f"Failed to parse Outpost sidebar: {ocr_res.text!r}"
    assert reading.level == 179
    assert reading.current_xp == 5_117_625
    assert reading.target_xp == 7_000_000
    assert reading.cash == 12_450
    assert reading.exp_boost_percent == 50
    assert reading.outpost_under_attack is True


class _StubOcrEngine:
    def __init__(
        self,
        xp_text: str = "Lv. 179: 5,117K / 7,000K (73%)",
        cash_text: str = "Cash: $12,450",
        loot_text: str = "You found 45 x 5.56mm Rifle Ammo",
    ) -> None:
        self.xp_text = xp_text
        self.cash_text = cash_text
        self.loot_text = loot_text
        self.loot_calls = 0
        self.boost_text = ""
        self.boost_calls = 0

    def read_xp(self, _image: Image.Image) -> tuple[Optional[XpReading], OcrResult]:
        from df_tracker.core.ocr_parser import parse_inner_city_xp

        return (
            parse_inner_city_xp(self.xp_text),
            OcrResult(text=self.xp_text, confidence=0.99, lines=(OcrLine(self.xp_text, 0.99),)),
        )

    def read_cash(self, _image: Image.Image) -> tuple[Optional[CashReading], OcrResult]:
        from df_tracker.core.ocr_parser import parse_cash

        return (
            parse_cash(self.cash_text),
            OcrResult(text=self.cash_text, confidence=0.99, lines=(OcrLine(self.cash_text, 0.99),)),
        )

    def read_loot(self, _image: Image.Image) -> tuple[Optional[LootReading], OcrResult]:
        from df_tracker.core.ocr_parser import parse_loot_popup

        self.loot_calls += 1
        return (
            parse_loot_popup(self.loot_text),
            OcrResult(text=self.loot_text, confidence=0.99, lines=(OcrLine(self.loot_text, 0.99),)),
        )

    def read_exp_boost(
        self, _image: Image.Image
    ) -> tuple[Optional[ExpBoostReading], OcrResult]:
        from df_tracker.core.ocr_parser import parse_inner_city_boost

        self.boost_calls += 1
        return (
            parse_inner_city_boost(self.boost_text),
            OcrResult(text=self.boost_text, confidence=0.99, lines=()),
        )

    def read_outpost_sidebar(self, _image: Image.Image) -> tuple[None, OcrResult]:
        return None, OcrResult(text="", confidence=0.0, lines=())


class _FakeGrabber:
    def __init__(self) -> None:
        self.loot_image: Image.Image = Image.new("RGB", (200, 50), (14, 10, 8))
        self.xp_image: Image.Image = Image.new("RGB", (200, 30), (14, 10, 8))
        self.cash_image: Image.Image = Image.new("RGB", (140, 30), (14, 10, 8))
        self.closed = False

    def grab_region(self, _window_rect: WindowRect, region: NormalizedRegion) -> Image.Image:
        if region == DEFAULT_CAPTURE_REGIONS["loot"]:
            return self.loot_image.copy()
        if region == DEFAULT_CAPTURE_REGIONS["cash"]:
            return self.cash_image.copy()
        return self.xp_image.copy()

    def close(self) -> None:
        self.closed = True


def test_capture_worker_runs_off_main_thread_and_transitions_waiting_to_tracking() -> None:
    backend = FakeWin32Backend()
    helper = Win32WindowHelper(backend=backend)
    grabber = _FakeGrabber()
    ocr = _StubOcrEngine()

    statuses: list[str] = []
    events: list[CaptureEvent] = []
    callback_threads: list[int] = []
    waiting_event = threading.Event()
    tracking_event = threading.Event()

    def on_status(status: str) -> None:
        statuses.append(status)
        callback_threads.append(threading.get_ident())
        if status == CaptureStatus.WAITING.value:
            waiting_event.set()
        elif status == CaptureStatus.TRACKING.value:
            tracking_event.set()

    def on_event(ev: CaptureEvent) -> None:
        events.append(ev)

    worker = CaptureWorker(
        window_helper=helper,
        grabber=grabber,
        ocr_engine=ocr,
        poll_interval_seconds=0.02,
        on_event=on_event,
        on_status_change=on_status,
    )

    main_tid = threading.get_ident()
    worker.start()
    try:
        assert waiting_event.wait(timeout=2.0)
        assert worker.status == CaptureStatus.WAITING.value

        backend.windows[101] = FakeWindowEntry(
            hwnd=101,
            title="Dead Frontier",
            process_name="DeadFrontier.exe",
            pid=999,
            client_origin=(0, 0),
            client_size=(1280, 720),
            window_rect=WindowRect(0, 0, 1280, 720),
        )
        backend.foreground_hwnd = 101

        assert tracking_event.wait(timeout=2.0)
        assert worker.status == CaptureStatus.TRACKING.value
    finally:
        worker.stop(timeout=2.0)

    assert worker.is_running is False
    assert all(tid != main_tid for tid in callback_threads)
    assert CaptureStatus.WAITING.value in statuses
    assert CaptureStatus.TRACKING.value in statuses
    assert len(events) >= 1
    assert events[0].xp is not None
    assert events[0].xp.level == 179
    assert events[0].cash is not None
    assert events[0].cash.amount == 12_450


def test_capture_worker_triggers_loot_on_search_key_release_and_manual_snapshot_with_jpeg(
    tmp_path: Path,
) -> None:
    entry = FakeWindowEntry(
        hwnd=202,
        title="Dead Frontier",
        process_name="DeadFrontier.exe",
        pid=2020,
        client_origin=(0, 0),
        client_size=(1280, 720),
        window_rect=WindowRect(0, 0, 1280, 720),
    )
    backend = FakeWin32Backend([entry])
    backend.foreground_hwnd = 202
    helper = Win32WindowHelper(backend=backend)
    grabber = _FakeGrabber()
    ocr = _StubOcrEngine()

    events: list[CaptureEvent] = []
    worker = CaptureWorker(
        window_helper=helper,
        grabber=grabber,
        ocr_engine=ocr,
        poll_interval_seconds=0.05,
        loot_key="F",
        loot_diff_threshold=0.05,
        save_crop_thumbnails=True,
        crop_dir=tmp_path,
        on_event=events.append,
    )

    first = worker.poll_once()
    assert first is not None
    assert first.loot is None
    assert ocr.loot_calls == 0

    backend.key_states[VK_F] = True
    worker.poll_once()
    assert ocr.loot_calls == 0

    popup = grabber.loot_image.copy()
    ImageDraw.Draw(popup).rectangle((10, 8, 190, 42), fill=(235, 220, 195))
    grabber.loot_image = popup
    backend.key_states[VK_F] = False

    after_release = worker.poll_once()
    assert after_release is not None
    assert after_release.loot is not None
    assert after_release.loot.item_name == "5.56mm Rifle Ammo"
    assert after_release.loot.quantity == 45
    assert after_release.loot_crop_path != ""
    saved_path = Path(after_release.loot_crop_path)
    assert saved_path.exists()
    assert saved_path.suffix.lower() == ".jpg"
    with Image.open(saved_path) as saved_img:
        assert saved_img.format == "JPEG"

    ocr.loot_text = "You found Medkit"
    worker.trigger_loot_snapshot()
    manual_ev = worker.poll_once()
    assert manual_ev is not None
    assert manual_ev.loot is not None
    assert manual_ev.loot.item_name == "Medkit"
    assert Path(manual_ev.loot_crop_path).exists()
    assert manual_ev.loot_crop_path != after_release.loot_crop_path


def test_dfprofiler_batch_category_parser_and_client() -> None:
    import json

    from df_tracker.data.market_client import (
        DFProfilerMarketClient,
        HttpResponse,
        parse_dfprofiler_batch_prices,
    )

    payload = {
        "tradelist_maxresults": "3",
        "tradelist_0_itemname": "Medkit",
        "tradelist_0_price": "10000",
        "tradelist_0_quantity": "2",
        "tradelist_1_itemname": "Medkit",
        "tradelist_1_price": "6000",
        "tradelist_1_quantity": "1",
        "tradelist_2_itemname": "Bandages",
        "tradelist_2_price": "900",
        "tradelist_2_quantity": "1",
    }
    parsed = parse_dfprofiler_batch_prices(payload)
    assert parsed == {
        "Medkit": (5000, 5500, 2),
        "Bandages": (900, 900, 1),
    }

    calls: list[dict[str, str]] = []

    def fake_transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        calls.append(dict(kwargs.get("data") or {}))
        return HttpResponse(status_code=200, body=json.dumps(payload))

    client = DFProfilerMarketClient(db=None, transport=fake_transport)
    batch = client.fetch_category_prices("medical", trade_zone="Outpost Zone")
    assert batch["Medkit"] == (5000, 5500, 2)
    assert calls == [{"category": "medical", "location": "21", "term": ""}]
    assert client.last_status_code == 200





def _boost_worker(
    regions: dict[str, NormalizedRegion], now: list[float], outpost_mode: bool = False
) -> tuple[CaptureWorker, _StubOcrEngine]:
    backend = FakeWin32Backend(
        [
            FakeWindowEntry(
                hwnd=303,
                title="Dead Frontier",
                process_name="DeadFrontier.exe",
                pid=3030,
                client_origin=(0, 0),
                client_size=(1280, 720),
                window_rect=WindowRect(0, 0, 1280, 720),
            )
        ]
    )
    ocr = _StubOcrEngine()
    ocr.boost_text = "+312% EXP BOOST"
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=_FakeGrabber(),
        ocr_engine=ocr,
        regions=regions,
        outpost_mode=outpost_mode,
        clock=lambda: now[0],
    )
    return worker, ocr


def test_capture_worker_polls_inner_city_boost_region_at_a_reduced_rate() -> None:
    now = [100.0]
    worker, ocr = _boost_worker(dict(INNER_CITY_CAPTURE_REGIONS), now)

    first = worker.poll_once()
    assert first is not None and first.exp_boost is not None
    assert first.exp_boost.exp_boost_percent == 312
    assert first.exp_boost.boost_multiplier == pytest.approx(4.12)
    assert first.raw_texts["boost"] == "+312% EXP BOOST"

    now[0] += 1.0
    second = worker.poll_once()
    assert second is not None and second.exp_boost is None
    assert "boost" not in second.raw_texts

    now[0] += 30.0
    third = worker.poll_once()
    assert third is not None and third.exp_boost is not None
    assert ocr.boost_calls == 1


def test_capture_worker_skips_boost_when_unconfigured_or_in_outpost_mode() -> None:
    without_boost = {
        key: region
        for key, region in INNER_CITY_CAPTURE_REGIONS.items()
        if key != "boost"
    }
    for regions, outpost_mode in (
        (without_boost, False),
        (dict(INNER_CITY_CAPTURE_REGIONS), True),
    ):
        worker, ocr = _boost_worker(regions, [100.0], outpost_mode)
        event = worker.poll_once()
        assert event is not None and event.exp_boost is None
        assert ocr.boost_calls == 0


def _titled_window(hwnd: int, title: str, process_name: str) -> FakeWindowEntry:
    return FakeWindowEntry(
        hwnd=hwnd,
        title=title,
        process_name=process_name,
        pid=hwnd,
        client_origin=(0, 0),
        client_size=(1280, 720),
        window_rect=WindowRect(0, 0, 1280, 720),
    )


@pytest.mark.parametrize(
    "process_name", ["chrome.exe", "msedge.exe", "firefox.exe", "explorer.exe", "Discord.exe"]
)
def test_win32_helper_ignores_other_apps_with_dead_frontier_in_the_title(
    process_name: str,
) -> None:
    backend = FakeWin32Backend(
        [_titled_window(1, "Dead Frontier Online Zombie MMO - The Yard", process_name)]
    )
    assert Win32WindowHelper(backend=backend).find_game_window() is None


def test_win32_helper_prefers_game_process_over_a_focused_title_only_match() -> None:
    backend = FakeWin32Backend(
        [
            _titled_window(1, "Dead Frontier notes", "someviewer.exe"),
            _titled_window(2, "Dead Frontier", "DeadFrontier.exe"),
        ]
    )
    backend.foreground_hwnd = 1
    found = Win32WindowHelper(backend=backend).find_game_window()
    assert found is not None and found.hwnd == 2


def test_default_ocr_engine_avoids_enlarging_strips_and_limits_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rapidocr_onnxruntime

    options: dict[str, object] = {}

    def _fake_rapidocr(**kwargs: object):
        options.update(kwargs)
        return lambda _array: (None, None)

    monkeypatch.setattr(rapidocr_onnxruntime, "RapidOCR", _fake_rapidocr)
    RapidOcrEngine().read_text(Image.new("RGB", (400, 60)))

    assert options["det_limit_type"] == "min"
    assert options["det_limit_side_len"] <= 256
    assert options["intra_op_num_threads"] <= 2


def test_rapid_ocr_reads_yellow_banked_xp_line(real_ocr_engine: RapidOcrEngine) -> None:
    crop = _render_textured_asphalt_white_hud_crop("LVL 184: 21,521K / 7,000K (307%)")
    pixels = np.asarray(crop).copy()
    glyphs = pixels.min(axis=2) > 200
    pixels[glyphs] = (255, 255, 0)
    reading, _ = real_ocr_engine.read_xp(Image.fromarray(pixels))
    assert reading is not None
    assert (reading.level, reading.current_xp) == (184, 21_521_000)


def test_sort_ocr_lines_and_engine_timing_and_fallbacks() -> None:
    from df_tracker.capture.ocr_engine import _sort_ocr_lines

    lines = [
        OcrLine("right", 0.9, ((100, 10), (140, 10), (140, 26), (100, 26))),
        OcrLine("left", 0.9, ((10, 12), (50, 12), (50, 28), (10, 28))),
        OcrLine("nobox", 0.9, ()),
        OcrLine("row2", 0.9, ((20, 60), (60, 60), (60, 76), (20, 76))),
    ]
    ordered = _sort_ocr_lines(lines)
    assert [line.text for line in ordered] == ["nobox", "left", "right", "row2"]

    timings: list[float] = []
    calls = {"n": 0}

    def factory() -> Any:
        def _run(_arr: np.ndarray) -> Any:
            calls["n"] += 1
            if calls["n"] == 1:
                return ([], [0.01])
            if calls["n"] == 2:
                return ([[[[0, 0], [10, 0], [10, 10], [0, 10]], "Cash: $777", 0.95]], [0.01])
            return ([[[[0, 0], [10, 0], [10, 10], [0, 10]], "LVL 10: 50K / 100K (50%)", 0.95]], [0.01])

        return _run

    engine = RapidOcrEngine(engine_factory=factory, on_ocr_timing=timings.append)
    img = np.zeros((24, 80, 3), dtype=np.uint8)
    cash_reading, _ = engine.read_cash(img)
    assert cash_reading is None or cash_reading.amount == 777
    assert timings

    no_pre = RapidOcrEngine(engine_factory=factory, enable_preprocessing=False)
    xp_reading, _ = no_pre.read_xp(img)
    assert xp_reading is not None and xp_reading.level == 10

    calls_loot = {"n": 0}

    def loot_factory() -> Any:
        def _run(_arr: np.ndarray) -> Any:
            calls_loot["n"] += 1
            if calls_loot["n"] < 3:
                return ([[[[0, 0], [10, 0], [10, 10], [0, 10]], "   ", 0.9]], [0.01])
            return ([[[[0, 0], [10, 0], [10, 10], [0, 10]], "ITEM FOUND\nBandages\nYES [E]", 0.95]], [0.01])

        return _run

    loot_engine = RapidOcrEngine(engine_factory=loot_factory)
    loot_reading, _ = loot_engine.read_loot(Image.new("RGB", (60, 40), (10, 10, 10)))
    assert loot_reading is not None and loot_reading.item_name == "Bandages"


def test_looks_like_loot_modal_and_capture_worker_controls(tmp_path: Path) -> None:
    import time
    from df_tracker.capture.ocr_engine import _looks_like_loot_modal

    assert _looks_like_loot_modal(np.zeros((0, 0), dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.zeros((10, 10, 3), dtype=np.uint8)) is False
    assert _looks_like_loot_modal(np.full((30, 60), 200, dtype=np.uint8)) is False

    dark_only = np.full((30, 60), 20, dtype=np.uint8)
    assert _looks_like_loot_modal(dark_only) is False

    modal = np.full((30, 60), 20, dtype=np.uint8)
    modal[2:5, 20:40] = 240
    modal[22:25, 20:40] = 240
    assert _looks_like_loot_modal(modal) is True

    class _StaticGrabber:
        def __init__(self, img: Image.Image) -> None:
            self.img = img

        def grab_region(self, _wr: WindowRect, _reg: NormalizedRegion) -> Image.Image:
            return self.img

        def close(self) -> None:
            pass

    backend = FakeWin32Backend([_titled_window(1, "Dead Frontier", "DeadFrontier.exe")])
    backend.foreground_hwnd = 1
    statuses: list[tuple[str, str]] = []
    errors: list[Exception] = []
    events: list[CaptureEvent] = []
    stub_ocr = _StubOcrEngine(loot_text="Nothing found")
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=_StaticGrabber(Image.fromarray(modal, mode="L").convert("RGB")),
        ocr_engine=stub_ocr,
        poll_interval_seconds=0.05,
        save_crop_thumbnails=True,
        crop_dir=tmp_path / "crops",
        on_event=events.append,
        on_loot_status=lambda st, msg: statuses.append((st, msg)),
        on_error=errors.append,
    )

    with pytest.raises(ValueError):
        CaptureWorker(poll_interval_seconds=0.0)
    with pytest.raises(ValueError):
        worker.set_poll_interval(-1.0)

    worker.set_poll_interval(0.1)
    worker.set_regions(INNER_CITY_CAPTURE_REGIONS)
    worker.set_loot_key("E")
    worker.set_outpost_mode(False)
    worker.set_save_crop_thumbnails(True, tmp_path / "crops2")
    worker._enqueue_loot_crop(1.0, Image.new("RGB", (20, 20)), manual_trigger=False)
    for idx in range(12):
        worker._enqueue_loot_crop(float(idx), Image.new("RGB", (20, 20)), manual_trigger=False)

    worker.start()
    try:
        worker.start()
        worker.trigger_loot_snapshot()
        time.sleep(0.25)
    finally:
        worker.stop(timeout=2.0)

    assert worker.is_running is False
    assert any(st == "missed" for st, _ in statuses)

    class _BoomOcr(_StubOcrEngine):
        def read_loot(self, _image: Image.Image) -> tuple[None, OcrResult]:
            raise RuntimeError("ocr crash")

    boom_errors: list[Exception] = []
    boom_statuses: list[tuple[str, str]] = []
    boom_worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=_StaticGrabber(Image.fromarray(modal, mode="L").convert("RGB")),
        ocr_engine=_BoomOcr(),
        on_error=boom_errors.append,
        on_loot_status=lambda st, msg: boom_statuses.append((st, msg)),
    )
    boom_worker._enqueue_loot_crop(1.0, Image.new("RGB", (20, 20)), manual_trigger=True, require_anchor=False)
    boom_worker._loot_queue.put(None)
    boom_worker._process_loot_queue()
    assert boom_errors
    assert any("OCR error" in msg for _, msg in boom_statuses)


def test_capture_worker_xp_and_cash_frame_diff_cache_and_dedup() -> None:
    class _StaticGrabber:
        def grab_region(self, _wr: WindowRect, _reg: NormalizedRegion) -> Image.Image:
            return Image.new("RGB", (64, 20), (15, 15, 15))

        def close(self) -> None:
            pass

    now = [100.0]
    backend = FakeWin32Backend([_titled_window(1, "Dead Frontier", "DeadFrontier.exe")])
    backend.foreground_hwnd = 1
    ocr = _StubOcrEngine(loot_text="ITEM FOUND\nBandages\nYES [E]")
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=_StaticGrabber(),
        ocr_engine=ocr,
        clock=lambda: now[0],
    )
    first = worker.poll_once()
    assert first is not None and first.xp is not None and first.cash is not None
    now[0] = 102.0
    second = worker.poll_once()
    assert second is not None and second.xp == first.xp and second.cash == first.cash

    crop = Image.new("RGB", (32, 20), (10, 10, 10))
    reading, _ = ocr.read_loot(crop)
    assert reading is not None
    r1, _ = worker._finalize_loot_result(crop, reading, "ITEM FOUND", 10.0, manual_trigger=False)
    r2, _ = worker._finalize_loot_result(crop, reading, "ITEM FOUND", 11.0, manual_trigger=False)
    assert r1 is not None and r2 is None


def test_screen_grabber_and_preprocess_edge_cases() -> None:
    from df_tracker.capture.screen_grabber import _otsu_from_hist, _otsu_threshold

    with pytest.raises(ValueError):
        preprocess_hud_crop(Image.new("RGB", (10, 10)), scale=0)
    with pytest.raises(ValueError):
        preprocess_hud_crop(Image.new("RGB", (10, 10)), pad=-1)
    with pytest.raises(ValueError):
        preprocess_white_hud_crop(Image.new("RGB", (10, 10)), scale=0)
    with pytest.raises(ValueError):
        preprocess_white_hud_crop(Image.new("RGB", (10, 10)), pad=-1)

    fixed = preprocess_hud_crop(
        Image.new("RGB", (10, 10), (100, 100, 100)),
        threshold=128,
        invert_dark_bg=False,
        scale=1,
        pad=0,
    )
    assert fixed.size == (10, 10)
    assert _otsu_from_hist(np.zeros(256, dtype=np.float64)) == 128
    assert _otsu_threshold(np.zeros((0, 0), dtype=np.uint8)) == 128
    assert frame_diff_score(np.zeros((0, 0), dtype=np.uint8), np.zeros((4, 4), dtype=np.uint8)) == 0.0
    assert frame_diff_score(np.zeros((4, 4), dtype=np.uint8), np.zeros((8, 8), dtype=np.uint8)) == 0.0
    assert region_to_pixel_rect(WindowRect(0, 0, 0, 0), NormalizedRegion(0.1, 0.1, 0.5, 0.5)).is_valid is False
    assert region_to_pixel_rect(WindowRect(0, 0, 100, 100), NormalizedRegion(0.1, 0.1, 0.0, 0.5)).is_valid is False

    class _FailingCloseSession:
        def close(self) -> None:
            raise RuntimeError("close fail")

    grabber = ScreenGrabber(mss_factory=_FailingCloseSession)
    with pytest.raises(ValueError):
        grabber.grab_rect(PixelRect(0, 0, 0, 10))
    grabber._get_session()
    grabber.close()


def test_win32_window_virtual_keys_and_helper_edge_cases() -> None:
    from df_tracker.capture.win32_window import (
        enable_dpi_awareness,
        set_app_user_model_id,
        set_process_below_normal_priority,
    )

    assert virtual_key_code("0x46") == 0x46
    assert virtual_key_code("F5") == 0x74
    assert virtual_key_code("9") == ord("9")
    for bad in (0, 0x100, "", "UNKNOWN_KEY"):
        with pytest.raises(ValueError):
            virtual_key_code(bad)  # type: ignore[arg-type]

    entry = _titled_window(5, "Dead Frontier", "DeadFrontier.exe")
    backend = FakeWin32Backend([entry])
    helper = Win32WindowHelper(backend=backend)
    assert helper.find_game_window() is not None
    entry.is_visible = False
    assert helper.find_game_window() is None
    assert helper.enable_borderless(999) is False
    assert helper.restore_borderless(999) is False

    entry.is_visible = True
    entry.monitor_rect = WindowRect(0, 0, 0, 0)
    assert helper.enable_borderless(5) is False
    entry.monitor_rect = WindowRect(0, 0, 1920, 1080)
    assert helper.enable_borderless(5) is True
    assert helper.enable_borderless(5) is True
    assert helper.restore_borderless(5) is True

    poller = helper.create_key_poller("F")
    poller.reset()
    assert isinstance(set_app_user_model_id(), bool)
    assert isinstance(enable_dpi_awareness(), bool)
    assert isinstance(set_process_below_normal_priority(), bool)
    if sys.platform == "win32":
        from df_tracker.capture.win32_window import get_process_memory_mb

        assert get_process_memory_mb() > 5.0


def test_rapid_ocr_xp_and_cash_backoff_on_consecutive_misses_and_normalized_dedup() -> None:
    calls = {"n": 0}

    def empty_factory() -> Any:
        def _run(_arr: np.ndarray) -> Any:
            calls["n"] += 1
            return ([], [0.01])

        return _run

    engine = RapidOcrEngine(engine_factory=empty_factory)
    img = Image.new("RGB", (120, 28), (15, 15, 15))
    engine.read_xp(img)
    assert calls["n"] == 5
    calls["n"] = 0
    engine.read_xp(img)
    assert calls["n"] == 5
    calls["n"] = 0
    engine.read_xp(img)
    assert calls["n"] == 1

    cash_img = Image.new("RGB", (120, 28), (15, 15, 15))
    for px in range(10, 30):
        cash_img.putpixel((px, 12), (240, 220, 60))
    calls["n"] = 0
    engine.read_cash(cash_img)
    assert calls["n"] == 4
    calls["n"] = 0
    engine.read_cash(cash_img)
    assert calls["n"] == 4
    calls["n"] = 0
    engine.read_cash(cash_img)
    assert calls["n"] == 1

    backend = FakeWin32Backend([_titled_window(1, "Dead Frontier", "DeadFrontier.exe")])
    worker = CaptureWorker(window_helper=Win32WindowHelper(backend=backend), ocr_engine=_StubOcrEngine())
    crop = Image.new("RGB", (60, 30), (10, 10, 10))
    r1 = LootReading(kind=LootKind.ITEM, item_name=".50 Handgun Bullets", quantity=372, raw_text=".50")
    r2 = LootReading(kind=LootKind.ITEM, item_name="50 Handgun Bullets", quantity=372, raw_text="50")
    out1, _ = worker._finalize_loot_result(crop, r1, "ITEM FOUND", 10.0, manual_trigger=False)
    out2, _ = worker._finalize_loot_result(crop, r2, "ITEM FOUND", 10.2, manual_trigger=False)
    assert out1 is not None and out2 is None
