from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_theme_engine_exposes_four_distinct_named_themes() -> None:
    from df_tracker.ui.themes import THEME_ORDER, get_theme, list_themes

    assert THEME_ORDER == (
        "df_native",
        "modern_obsidian",
        "tactical_slate",
        "clean_light",
    )
    themes = list_themes()
    assert [t.id for t in themes] == list(THEME_ORDER)
    assert len({t.bg_primary for t in themes}) == 4
    assert len({t.border_primary for t in themes}) == 4
    assert len({t.accent_primary for t in themes}) == 4
    assert get_theme("df_native").display_name == "DF Native (Outpost)"
    assert get_theme("modern_obsidian").display_name == "Modern Obsidian"
    assert get_theme("tactical_slate").display_name == "Tactical Slate"
    assert get_theme("clean_light").display_name == "Clean Light"
    assert get_theme("clean_light").is_dark is False
    assert get_theme("df_native").is_dark is True


def test_df_native_theme_uses_outpost_signature_palette_and_qss() -> None:
    from df_tracker.ui.themes import build_dashboard_qss, build_overlay_qss, get_theme

    palette = get_theme("df_native")
    assert palette.bg_primary == "#0b0807"
    assert palette.bg_secondary == "#140f0c"
    assert palette.border_primary == "#8a5c32"
    assert palette.border_accent == "#a8763e"
    assert palette.header_text == "#c81d1d"
    assert palette.text_primary == "#e8d8c0"
    assert palette.text_secondary == "#c8a86b"
    assert palette.accent_boost == "#57d947"

    dash_qss = build_dashboard_qss("df_native")
    overlay_qss = build_overlay_qss("df_native", opacity=0.90, scale=1.0)
    assert "#8a5c32" in dash_qss
    assert "#c81d1d" in dash_qss
    assert "#e8d8c0" in dash_qss
    assert "#57d947" in dash_qss
    assert "168, 118, 62" in overlay_qss
    assert "#c81d1d" in overlay_qss
    assert "#57d947" in overlay_qss


def test_overlay_and_dashboard_qss_reflect_clamped_opacity_and_scale() -> None:
    from df_tracker.ui.themes import (
        THEME_ORDER,
        build_dashboard_qss,
        build_overlay_qss,
        clamp_opacity,
        clamp_scale,
    )

    assert clamp_opacity(0.05) == pytest.approx(0.25)
    assert clamp_opacity(1.50) == pytest.approx(1.0)
    assert clamp_scale(0.40) == pytest.approx(0.75)
    assert clamp_scale(2.20) == pytest.approx(1.50)

    low_op_qss = build_overlay_qss("modern_obsidian", opacity=0.25, scale=0.75)
    high_op_qss = build_overlay_qss("modern_obsidian", opacity=1.0, scale=1.50)
    assert low_op_qss != high_op_qss
    assert "rgba(15, 17, 23, 64)" in low_op_qss
    assert "rgba(15, 17, 23, 255)" in high_op_qss
    assert "font-size: 11px;" in low_op_qss
    assert "font-size: 22px;" in high_op_qss

    for theme_id in THEME_ORDER:
        dash_qss = build_dashboard_qss(theme_id, opacity=0.85)
        ov_qss = build_overlay_qss(theme_id, opacity=0.80, scale=1.10)
        assert len(dash_qss) > 200
        assert len(ov_qss) > 200


def test_theme_manager_hot_switches_theme_opacity_and_scale(qapp: QApplication) -> None:
    from df_tracker.ui.themes import ThemeManager

    manager = ThemeManager()
    theme_events: list[str] = []
    overlay_events: list[tuple[str, float, float]] = []
    dashboard_events: list[tuple[str, float]] = []

    manager.theme_changed.connect(theme_events.append)
    manager.overlay_style_changed.connect(
        lambda t, o, s: overlay_events.append((t, o, s))
    )
    manager.dashboard_style_changed.connect(
        lambda t, o: dashboard_events.append((t, o))
    )

    manager.set_theme("tactical_slate")
    manager.set_overlay_opacity(0.55)
    manager.set_overlay_scale(1.25)
    manager.set_dashboard_opacity(0.82)

    assert manager.theme_id == "tactical_slate"
    assert manager.overlay_opacity == pytest.approx(0.55)
    assert manager.overlay_scale == pytest.approx(1.25)
    assert manager.dashboard_opacity == pytest.approx(0.82)
    assert theme_events == ["tactical_slate"]
    assert overlay_events[-1] == ("tactical_slate", pytest.approx(0.55), pytest.approx(1.25))
    assert dashboard_events[-1] == ("tactical_slate", pytest.approx(0.82))


def test_chart_renders_empty_single_and_multi_point_states_across_all_themes(
    qapp: QApplication,
) -> None:
    import sys

    from df_tracker.core.models import SampleRecord
    from df_tracker.ui.charts import ChartPoint, PerformanceChartWidget
    from df_tracker.ui.themes import THEME_ORDER

    chart = PerformanceChartWidget()
    try:
        chart.resize(640, 280)
        for theme_id in THEME_ORDER:
            chart.set_theme(theme_id)
            empty_pixmap = chart.grab()
            assert not empty_pixmap.isNull()
            logical_size = empty_pixmap.deviceIndependentSize().toSize()
            assert (logical_size.width(), logical_size.height()) == (640, 280)

        chart.set_points([ChartPoint(elapsed_seconds=30.0, xp_per_hour=420_000.0, cash_per_hour=18_500.0)])
        single_pixmap = chart.grab()
        assert not single_pixmap.isNull()
        assert len(chart.points) == 1

        samples = [
            SampleRecord(
                session_id=1,
                timestamp=1000.0,
                active_seconds=0.0,
                session_xp_per_hour=300_000.0,
                rolling_xp_per_hour=320_000.0,
                session_cash_per_hour=12_000.0,
                rolling_cash_per_hour=14_000.0,
            ),
            SampleRecord(
                session_id=1,
                timestamp=1060.0,
                active_seconds=60.0,
                session_xp_per_hour=750_000.0,
                rolling_xp_per_hour=810_000.0,
                session_cash_per_hour=28_000.0,
                rolling_cash_per_hour=31_000.0,
            ),
            SampleRecord(
                session_id=1,
                timestamp=1120.0,
                active_seconds=120.0,
                session_xp_per_hour=1_250_000.0,
                rolling_xp_per_hour=1_400_000.0,
                session_cash_per_hour=45_000.0,
                rolling_cash_per_hour=52_000.0,
            ),
        ]
        chart.set_samples(samples)
        assert len(chart.points) == 3

        for theme_id in THEME_ORDER:
            chart.set_theme(theme_id)
            multi_pixmap = chart.grab()
            assert not multi_pixmap.isNull()
            assert multi_pixmap.toImage() != empty_pixmap.toImage()

        assert "matplotlib" not in sys.modules
        assert "pyqtgraph" not in sys.modules
    finally:
        chart.close()
        chart.deleteLater()
        qapp.processEvents()


def test_chart_hover_tooltip_tracks_nearest_point_and_clears_on_leave(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from df_tracker.ui.charts import ChartPoint, PerformanceChartWidget

    chart = PerformanceChartWidget()
    try:
        chart.resize(600, 260)
        chart.set_points(
            [
                ChartPoint(elapsed_seconds=0.0, xp_per_hour=250_000.0, cash_per_hour=10_000.0),
                ChartPoint(elapsed_seconds=300.0, xp_per_hour=900_000.0, cash_per_hour=40_000.0),
                ChartPoint(elapsed_seconds=600.0, xp_per_hour=1_500_000.0, cash_per_hour=75_000.0),
            ]
        )
        chart.grab()

        mid_pos = QPointF(300.0, 130.0)
        move_event = QMouseEvent(
            QEvent.Type.MouseMove,
            mid_pos,
            mid_pos,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        chart.mouseMoveEvent(move_event)
        assert chart.hovered_index == 1
        assert "900" in chart.hover_text
        assert "40" in chart.hover_text
        assert not chart.grab().isNull()

        chart.leaveEvent(QEvent(QEvent.Type.Leave))
        assert chart.hovered_index is None
        assert chart.hover_text == ""
    finally:
        chart.close()
        chart.deleteLater()
        qapp.processEvents()


def test_overlay_window_flags_click_through_and_unlocked_drag_behavior(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from df_tracker.capture.win32_window import (
        WS_EX_LAYERED,
        WS_EX_TRANSPARENT,
    )
    from df_tracker.ui.overlay import MiniHudOverlay

    class FakeWin32OverlayHelper:
        def __init__(self) -> None:
            self.calls: list[tuple[int, bool]] = []
            self.ex_style = WS_EX_LAYERED

        def set_click_through(self, hwnd: int, enabled: bool) -> int:
            self.calls.append((hwnd, enabled))
            if enabled:
                self.ex_style = (self.ex_style | WS_EX_LAYERED) | WS_EX_TRANSPARENT
            else:
                self.ex_style = (self.ex_style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
            return self.ex_style

    fake_win32 = FakeWin32OverlayHelper()
    overlay = MiniHudOverlay(win32_helper=fake_win32, locked=True)
    try:
        flags = overlay.windowFlags()
        assert bool(flags & Qt.WindowType.FramelessWindowHint)
        assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
        assert overlay.is_locked is True
        assert bool(flags & Qt.WindowType.WindowTransparentForInput)
        assert fake_win32.calls[-1][1] is True
        assert bool(fake_win32.ex_style & WS_EX_TRANSPARENT)

        overlay.move(100, 100)
        start_pos = overlay.pos()
        press_locked = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10.0, 10.0),
            QPointF(110.0, 110.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move_locked = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(60.0, 45.0),
            QPointF(160.0, 145.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        overlay.mousePressEvent(press_locked)
        overlay.mouseMoveEvent(move_locked)
        assert overlay.pos() == start_pos

        moved_positions: list[tuple[int, int]] = []
        overlay.position_changed.connect(lambda x, y: moved_positions.append((x, y)))

        overlay.set_locked(False)
        assert overlay.is_locked is False
        assert not bool(overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        assert fake_win32.calls[-1][1] is False
        assert not bool(fake_win32.ex_style & WS_EX_TRANSPARENT)

        press_unlocked = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10.0, 10.0),
            QPointF(110.0, 110.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move_unlocked = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(70.0, 50.0),
            QPointF(170.0, 150.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release_unlocked = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(70.0, 50.0),
            QPointF(170.0, 150.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        overlay.mousePressEvent(press_unlocked)
        overlay.mouseMoveEvent(move_unlocked)
        overlay.mouseReleaseEvent(release_unlocked)

        assert overlay.pos().x() == 160
        assert overlay.pos().y() == 140
        assert moved_positions[-1] == (160, 140)
    finally:
        overlay.close()
        overlay.deleteLater()
        qapp.processEvents()


def test_overlay_updates_kpis_status_dot_timer_flash_themes_opacity_scale_and_rows(
    qapp: QApplication,
) -> None:
    from df_tracker.core.models import (
        SessionSnapshot,
        SessionValuationSummary,
        TimerRecord,
        TimerState,
    )
    from df_tracker.ui.overlay import MiniHudOverlay
    from df_tracker.ui.themes import THEME_ORDER, get_theme

    overlay = MiniHudOverlay(locked=False)
    try:
        snapshot = SessionSnapshot(
            started_at=1000.0,
            active_seconds=1800.0,
            is_paused=False,
            level=179,
            current_xp=5_500_000,
            target_xp=7_000_000,
            xp_gained=900_000,
            xp_lost=50_000,
            net_xp=850_000,
            deaths=1,
            level_ups=0,
            boost_multiplier=1.5,
            session_xp_per_hour=1_700_000.0,
            rolling_xp_per_hour=1_800_000.0,
            base_xp_per_hour=1_133_333.0,
            rolling_base_xp_per_hour=1_200_000.0,
            level_up_eta_seconds=3180.0,
            current_cash=24_500,
            cash_gained=12_000,
            session_cash_per_hour=24_000.0,
            rolling_cash_per_hour=26_000.0,
            loot_scrap_total=15_000,
            loot_market_total=30_000,
        )
        valuation = SessionValuationSummary(
            cash_total=12_000,
            scrap_total=15_000,
            market_sell_total=30_000,
            best_loot_total=32_000,
            best_combined_total=44_000,
            item_count=5,
            cash_drop_count=2,
            unknown_count=0,
        )
        overlay.update_snapshot(snapshot, valuation=valuation)

        kpis = overlay.kpi_texts()
        assert "1.70M" in kpis["xp_rate"]
        assert "1.13M" in kpis["base_xp_rate"]
        assert "53m" in kpis["eta"]
        assert "$88.0K" in kpis["money_rate"]
        assert "12.0K" in kpis["money_breakdown"]
        assert "15.0K" in kpis["money_breakdown"]
        assert "30.0K" in kpis["money_breakdown"]
        assert "00:30:00" in kpis["session"]
        assert "850.0K" in kpis["session"]
        assert "1" in kpis["session"]

        for status_key in ("tracking", "waiting", "paused", "error"):
            overlay.set_status(status_key)
            assert overlay.status_state == status_key
            expected_color = getattr(get_theme(overlay.theme_id), f"status_{status_key}")
            assert overlay.status_dot_color == expected_color

        base_timer = TimerRecord(
            id=1,
            name="1h Exp Boost",
            category="boost",
            duration_seconds=3600.0,
            started_at=1000.0,
            expires_at=4600.0,
        )
        overlay.update_timer(
            TimerState(timer=base_timer, remaining_seconds=600.0, is_expired=False)
        )
        assert overlay.timer_alert_level == "normal"

        overlay.update_timer(
            TimerState(timer=base_timer, remaining_seconds=240.0, is_expired=False)
        )
        assert overlay.timer_alert_level == "amber"
        initial_flash = overlay.timer_flash_on
        overlay.advance_flash_phase()
        assert overlay.timer_flash_on is (not initial_flash)

        overlay.update_timer(
            TimerState(timer=base_timer, remaining_seconds=45.0, is_expired=False)
        )
        assert overlay.timer_alert_level == "red"
        assert "00:45" in overlay.kpi_texts()["timer"]

        overlay.set_row_visible("base_xp_rate", False)
        overlay.set_row_visible("eta", False)
        assert overlay.is_row_visible("base_xp_rate") is False
        assert overlay.is_row_visible("eta") is False
        assert overlay.is_row_visible("xp_rate") is True

        overlay.set_scale(0.75)
        small_w = overlay.minimumWidth()
        overlay.set_scale(1.50)
        large_w = overlay.minimumWidth()
        assert large_w > small_w

        for theme_id in THEME_ORDER:
            overlay.set_theme(theme_id)
            overlay.set_overlay_opacity(0.65)
            assert overlay.theme_id == theme_id
            assert overlay.overlay_opacity == pytest.approx(0.65)
            assert not overlay.grab().isNull()
    finally:
        overlay.close()
        overlay.deleteLater()
        qapp.processEvents()


def test_calibrator_renders_regions_clamps_drag_and_resize_inside_unit_bounds(
    qapp: QApplication,
) -> None:
    from PIL import Image
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.ui.calibrator import VisualCalibratorWidget
    from df_tracker.ui.themes import THEME_ORDER

    calibrator = VisualCalibratorWidget()
    try:
        calibrator.resize(900, 620)
        snapshot = Image.new("RGB", (800, 450), (18, 14, 12))
        calibrator.set_snapshot_image(snapshot)
        assert set(calibrator.regions.keys()) == {"xp", "cash", "loot"}

        for theme_id in THEME_ORDER:
            calibrator.set_theme(theme_id)
            assert not calibrator.grab().isNull()

        calibrator.set_region("xp", NormalizedRegion(0.10, 0.20, 0.25, 0.12))
        canvas = calibrator.canvas
        canvas.resize(800, 450)
        canvas.grab()

        center_pt = canvas.normalized_to_canvas(0.225, 0.26)
        far_top_left = QPointF(-500.0, -500.0)
        canvas.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                center_pt,
                center_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        canvas.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                far_top_left,
                far_top_left,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        canvas.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                far_top_left,
                far_top_left,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        dragged = calibrator.regions["xp"]
        assert dragged.x == pytest.approx(0.0)
        assert dragged.y == pytest.approx(0.0)
        assert dragged.w == pytest.approx(0.25)
        assert dragged.h == pytest.approx(0.12)

        se_handle = canvas.normalized_to_canvas(dragged.x + dragged.w, dragged.y + dragged.h)
        far_bottom_right = QPointF(2000.0, 2000.0)
        canvas.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                se_handle,
                se_handle,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        canvas.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                far_bottom_right,
                far_bottom_right,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        canvas.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                far_bottom_right,
                far_bottom_right,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        resized = calibrator.regions["xp"]
        assert 0.0 <= resized.x <= 1.0
        assert 0.0 <= resized.y <= 1.0
        assert resized.x + resized.w <= 1.0 + 1e-6
        assert resized.y + resized.h <= 1.0 + 1e-6
        assert resized.w == pytest.approx(1.0)
        assert resized.h == pytest.approx(1.0)
    finally:
        calibrator.close()
        calibrator.deleteLater()
        qapp.processEvents()


def test_calibrator_presets_and_live_ocr_preview_update_for_all_regions(
    qapp: QApplication,
) -> None:
    from PIL import Image

    from df_tracker.capture.screen_grabber import (
        INNER_CITY_CAPTURE_REGIONS,
        OUTPOST_CAPTURE_REGIONS,
    )
    from df_tracker.ui.calibrator import VisualCalibratorWidget

    preview_calls: list[tuple[str, tuple[int, int]]] = []

    def fake_ocr_preview(region_key: str, crop: Image.Image) -> str:
        preview_calls.append((region_key, crop.size))
        return {
            "xp": "Lv. 179: 5,117K / 7,000K (73%)",
            "cash": "Cash: $12,450",
            "loot": "You found 40 x 5.56mm Rifle Ammo",
        }[region_key]

    calibrator = VisualCalibratorWidget(ocr_preview_callback=fake_ocr_preview)
    try:
        calibrator.set_snapshot_image(Image.new("RGB", (1000, 600), (15, 11, 9)))

        calibrator.outpost_preset_button.click()
        for key in ("xp", "cash", "loot"):
            assert calibrator.regions[key] == OUTPOST_CAPTURE_REGIONS[key]

        previews = calibrator.preview_texts()
        assert "Lv. 179" in previews["xp"]
        assert "$12,450" in previews["cash"]
        assert "5.56mm Rifle Ammo" in previews["loot"]

        calibrator.inner_city_preset_button.click()
        for key in ("xp", "cash", "loot"):
            assert calibrator.regions[key] == INNER_CITY_CAPTURE_REGIONS[key]

        called_keys = {entry[0] for entry in preview_calls}
        assert called_keys == {"xp", "cash", "loot"}
        assert all(w > 0 and h > 0 for _, (w, h) in preview_calls)
    finally:
        calibrator.close()
        calibrator.deleteLater()
        qapp.processEvents()


def test_calibrator_ocr_backend_integration_and_minimum_resize_guard(
    qapp: QApplication,
) -> None:
    from PIL import Image
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from df_tracker.capture.ocr_engine import OcrResult
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.core.models import (
        CashReading,
        LootKind,
        LootReading,
        XpReading,
    )
    from df_tracker.ui.calibrator import MIN_REGION_SIZE, VisualCalibratorWidget

    class FakeOcrBackend:
        def read_xp(self, image: Image.Image) -> tuple[XpReading, OcrResult]:
            text = "Lv. 179: 5,117K / 7,000K (73%)"
            return (
                XpReading(
                    level=179,
                    current_xp=5_117_000,
                    target_xp=7_000_000,
                    percent=73.1,
                    precision_step=1_000,
                    raw_text=text,
                ),
                OcrResult(text=text, confidence=0.96),
            )

        def read_cash(self, image: Image.Image) -> tuple[CashReading, OcrResult]:
            text = "Cash: $9,850"
            return (
                CashReading(amount=9_850, raw_text=text),
                OcrResult(text=text, confidence=0.95),
            )

        def read_loot(self, image: Image.Image) -> tuple[LootReading, OcrResult]:
            text = "You found Medkit"
            return (
                LootReading(
                    kind=LootKind.ITEM,
                    item_name="Medkit",
                    quantity=1,
                    raw_text=text,
                ),
                OcrResult(text=text, confidence=0.92),
            )

        def read_outpost_sidebar(self, image: Image.Image) -> tuple[None, OcrResult]:
            return None, OcrResult(text="", confidence=0.0)

    calibrator = VisualCalibratorWidget(ocr_engine=FakeOcrBackend())
    try:
        calibrator.resize(900, 620)
        calibrator.canvas.resize(800, 450)
        calibrator.canvas.grab()
        previews = calibrator.refresh_ocr_previews()
        assert "Lv.179" in previews["xp"]
        assert "$9,850" in previews["cash"]
        assert "Medkit" in previews["loot"]

        calibrator.set_region("cash", NormalizedRegion(0.20, 0.20, 0.20, 0.20))
        nw_pt = calibrator.canvas.normalized_to_canvas(0.20, 0.20)
        inverted_pt = calibrator.canvas.normalized_to_canvas(0.80, 0.80)
        calibrator.canvas.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                nw_pt,
                nw_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        calibrator.canvas.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                inverted_pt,
                inverted_pt,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        calibrator.canvas.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                inverted_pt,
                inverted_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        clamped = calibrator.regions["cash"]
        assert clamped.w >= MIN_REGION_SIZE - 1e-6
        assert clamped.h >= MIN_REGION_SIZE - 1e-6
        assert clamped.x + clamped.w <= 1.0 + 1e-6
        assert clamped.y + clamped.h <= 1.0 + 1e-6
    finally:
        calibrator.close()
        calibrator.deleteLater()
        qapp.processEvents()


def test_screen_snip_overlay_drag_skip_cancel_and_paint(qapp: QApplication) -> None:
    from PIL import Image
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QMouseEvent
    from df_tracker.ui.calibrator import ScreenSnipOverlay

    captured_list: list[dict] = []
    cancelled: list[bool] = []
    img = Image.new("RGB", (640, 360), (20, 15, 12))

    snip = ScreenSnipOverlay(img, steps=["xp", "cash"])
    snip.resize(640, 360)
    snip.snip_completed.connect(captured_list.append)
    snip.snip_cancelled.connect(lambda: cancelled.append(True))

    try:
        assert not snip.grab().isNull()

        snip.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier))
        assert snip.current_step_key == "cash"

        p1 = QPointF(100.0, 100.0)
        p2 = QPointF(260.0, 160.0)
        snip.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                p1,
                p1,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        snip.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                p2,
                p2,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert not snip.grab().isNull()
        snip.mouseReleaseEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                p2,
                p2,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert len(captured_list) == 1
        assert "cash" in captured_list[0]

        snip2 = ScreenSnipOverlay(img, steps=["xp"])
        snip2.snip_cancelled.connect(lambda: cancelled.append(True))
        snip2.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        snip2.mousePressEvent(
            QMouseEvent(
                QEvent.Type.MouseButtonPress,
                p1,
                p1,
                Qt.MouseButton.RightButton,
                Qt.MouseButton.RightButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert len(cancelled) == 2
        snip2.deleteLater()
    finally:
        snip.close()
        snip.deleteLater()
        qapp.processEvents()


def test_dashboard_thumbnails_button_crisp_icon_and_lightbox_dialog(
    qapp: QApplication, tmp_path
) -> None:
    from PIL import Image
    from df_tracker.core.models import ValuatedLootItem, ValuationAction
    from df_tracker.ui.dashboard import DashboardWindow, LootImageLightboxDialog

    crop_path = tmp_path / "loot_sample.jpg"
    Image.new("RGB", (434, 390), (45, 32, 22)).save(crop_path, format="JPEG")

    dash = DashboardWindow()
    try:
        assert dash.loot_view_thumbnails_button.text() == "Thumbnails"
        icon = dash._get_loot_gallery_icon(str(crop_path))
        assert icon is not None
        sizes = icon.availableSizes()
        assert sizes
        assert sizes[0].width() >= 180
        assert sizes[0].height() >= 140

        entry = ValuatedLootItem(
            timestamp=100.0,
            item_name="Christmas Stocking",
            raw_ocr_text="ITEM FOUND\nCHRISTMAS STOCKING\nYES [E]",
            parsed_item_text="CHRISTMAS STOCKING",
            kind="item",
            quantity=1,
            cash_value=0,
            scrap_unit_value=0,
            scrap_value=0,
            market_unit_price=45000,
            market_value=45000,
            best_value=45000,
            best_action=ValuationAction.SELL,
            match_type="exact",
            confidence=1.0,
            crop_path=str(crop_path),
        )
        fixed = []
        lightbox = LootImageLightboxDialog(entry, on_fix=lambda: fixed.append(True))
        try:
            assert not lightbox.grab().isNull()
            lightbox._handle_fix()
            assert fixed == [True]
        finally:
            lightbox.close()
            lightbox.deleteLater()
    finally:
        dash.close()
        dash.deleteLater()
        qapp.processEvents()


def test_chart_monotonic_append_and_perf_timeline_no_red_fill(qapp: QApplication) -> None:
    from df_tracker.core.perf_monitor import PerfMonitor
    from df_tracker.ui.charts import ChartPoint, PerfTimelineChart, PerformanceChartWidget

    chart = PerformanceChartWidget()
    try:
        chart.resize(600, 220)
        chart.append_point(ChartPoint(elapsed_seconds=10.0, xp_per_hour=100.0, cash_per_hour=1000.0))
        chart.append_point(ChartPoint(elapsed_seconds=30.0, xp_per_hour=200.0, cash_per_hour=2000.0))
        chart.append_point(ChartPoint(elapsed_seconds=20.0, xp_per_hour=150.0, cash_per_hour=1500.0))
        chart.append_point(ChartPoint(elapsed_seconds=20.0, xp_per_hour=160.0, cash_per_hour=1600.0))
        elapsed = [pt.elapsed_seconds for pt in chart._points]
        assert elapsed == [10.0, 20.0, 30.0]
        assert chart._points[1].cash_per_hour == 1600.0
    finally:
        chart.deleteLater()

    pm = PerfMonitor()
    pm.record_ocr_ms(950.0, elapsed_seconds=10.0, memory_mb=120.0, timestamp=1010.0)
    pm.sample_tick(20.0, memory_mb=120.0, timestamp=1020.0)
    pm.sample_tick(5.0, memory_mb=118.0, timestamp=1005.0)
    pm.sample_tick(12.0, memory_mb=119.0, timestamp=1012.0)

    perf_chart = PerfTimelineChart()
    try:
        perf_chart.resize(640, 220)
        perf_chart.set_data(pm.history(), pm.spikes())
        pix = perf_chart.grab()
        assert not pix.isNull()
        img = pix.toImage()
        red_pixels = 0
        for x in range(80, 560, 12):
            for y in range(60, 180, 12):
                c = img.pixelColor(x, y)
                if c.red() > 180 and c.green() < 70 and c.blue() < 70:
                    red_pixels += 1
        assert red_pixels == 0
    finally:
        perf_chart.deleteLater()
        qapp.processEvents()


def test_flame_chart_widget_renders_spans_and_hover_tooltip(qapp: QApplication) -> None:
    import time
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from df_tracker.core.tracer import SpanTracer
    from df_tracker.ui.charts import FlameChartWidget

    tracer = SpanTracer()
    with tracer.start_span("capture.poll", category="capture"):
        with tracer.start_span("ocr.read_loot", category="ocr"):
            time.sleep(0.005)
        with tracer.start_span("ui.update", category="ui"):
            time.sleep(0.002)

    flame = FlameChartWidget()
    try:
        flame.resize(640, 260)
        flame.set_spans(tracer.latest_trace_spans())
        assert not flame.grab().isNull()
        assert len(flame._bars) == 3
        first_rect = flame._bars[0][0]
        pt = first_rect.center()
        flame.mouseMoveEvent(
            QMouseEvent(
                QEvent.Type.MouseMove,
                pt,
                pt,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert flame._hovered_span is not None
        assert not flame.grab().isNull()
    finally:
        flame.deleteLater()
        qapp.processEvents()
