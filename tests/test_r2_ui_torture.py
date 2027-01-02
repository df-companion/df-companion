from __future__ import annotations

import math
from pathlib import Path
import threading
import time
import uuid

from PIL import Image
import pytest
from PySide6.QtCore import QEvent, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QApplication

from df_tracker.app import DFTrackerApp
from df_tracker.capture.ocr_engine import CaptureEvent
from df_tracker.capture.screen_grabber import NormalizedRegion
from df_tracker.core.models import (
    CashReading,
    HudSource,
    LootKind,
    LootReading,
    PriceHistoryPoint,
    XpReading,
)
from df_tracker.ui.calibrator import (
    CALIBRATOR_REGION_KEYS,
    MIN_REGION_SIZE,
    RegionCanvasWidget,
    ScreenSnipOverlay,
    VisualCalibratorWidget,
)
from df_tracker.ui.charts import (
    ChartPoint,
    PerformanceChartWidget,
    PriceHistoryChartWidget,
    format_elapsed_short,
    format_rate_compact,
)
from df_tracker.ui.hotkeys import (
    DEFAULT_HOTKEYS,
    GlobalHotkeyManager,
    parse_hotkey_string,
)
from df_tracker.ui.onboarding import OnboardingWizardDialog
from df_tracker.ui.single_instance import (
    DEFAULT_INSTANCE_KEY,
    SingleInstanceGuard,
    build_instance_key,
)
from df_tracker.ui.themes import (
    DEFAULT_THEME_ID,
    THEME_CLEAN_LIGHT,
    THEME_MODERN_OBSIDIAN,
    ThemeManager,
    clamp_opacity,
    clamp_scale,
    get_theme,
    normalize_theme_id,
)
from df_tracker.ui.tray import TrayController


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _make_mouse_move(widget, x: float, y: float) -> QMouseEvent:
    pos = QPointF(x, y)
    return QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        pos,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _make_mouse_press(widget, x: float, y: float, button=Qt.MouseButton.LeftButton) -> QMouseEvent:
    pos = QPointF(x, y)
    return QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        pos,
        button,
        button,
        Qt.KeyboardModifier.NoModifier,
    )


def _make_mouse_release(widget, x: float, y: float, button=Qt.MouseButton.LeftButton) -> QMouseEvent:
    pos = QPointF(x, y)
    return QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        pos,
        button,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _paint_widget(widget) -> None:
    widget.grab()


def _make_tracker(tmp_path: Path, now_box: list[float]) -> DFTrackerApp:
    return DFTrackerApp(
        db_path=tmp_path / "r2_ui.db",
        crop_dir=tmp_path / "crops",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        clock=lambda: now_box[0],
        beep_fn=lambda _f, _d: None,
        async_audio=False,
    )


class _FakeHotkeyBackend:
    def __init__(self, fail_vks: set[int] | None = None) -> None:
        self.registered: dict[int, tuple[int, int]] = {}
        self.unregistered: list[int] = []
        self.fail_vks = fail_vks or set()

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        if vk in self.fail_vks:
            return False
        self.registered[hotkey_id] = (modifiers, vk)
        return True

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        self.unregistered.append(hotkey_id)
        self.registered.pop(hotkey_id, None)
        return True


def test_performance_chart_empty_single_and_identical_timestamps(qapp: QApplication) -> None:
    chart = PerformanceChartWidget()
    chart.resize(640, 320)
    _paint_widget(chart)
    assert chart.inspect_at_x(200.0) is None

    chart.set_points([ChartPoint(elapsed_seconds=10.0, xp_per_hour=5000.0, cash_per_hour=1200.0)])
    _paint_widget(chart)
    hit = chart.inspect_at_x(chart.width() * 0.5)
    assert hit is not None
    assert hit.xp_per_hour == 5000.0

    same_ts = [
        ChartPoint(elapsed_seconds=42.0, xp_per_hour=float(i * 1000), cash_per_hour=float(i * 500))
        for i in range(10)
    ]
    chart.set_points(same_ts)
    _paint_widget(chart)
    assert chart.inspect_at_x(chart.width() * 0.5) is not None


def test_performance_chart_negative_huge_and_extreme_timestamps(qapp: QApplication) -> None:
    chart = PerformanceChartWidget()
    chart.resize(480, 240)
    chart.set_points(
        [
            ChartPoint(elapsed_seconds=-1e12, xp_per_hour=-50_000.0, cash_per_hour=-999.0),
            ChartPoint(elapsed_seconds=0.0, xp_per_hour=0.0, cash_per_hour=0.0),
            ChartPoint(elapsed_seconds=1e15, xp_per_hour=9.5e12, cash_per_hour=4.2e11),
        ]
    )
    _paint_widget(chart)
    assert chart.inspect_at_x(100.0) is not None
    assert chart.inspect_at_x(300.0) is not None


def test_performance_chart_nan_and_inf_values(qapp: QApplication) -> None:
    chart = PerformanceChartWidget()
    chart.resize(480, 240)
    chart.set_points(
        [
            ChartPoint(elapsed_seconds=0.0, xp_per_hour=float("nan"), cash_per_hour=float("inf")),
            ChartPoint(elapsed_seconds=30.0, xp_per_hour=float("-inf"), cash_per_hour=float("nan")),
        ]
    )
    _paint_widget(chart)


def test_performance_chart_hover_resize_paint_storm(qapp: QApplication) -> None:
    chart = PerformanceChartWidget()
    chart.set_points(
        [
            ChartPoint(elapsed_seconds=float(i * 5), xp_per_hour=float(i * 1200), cash_per_hour=float(i * 300))
            for i in range(120)
        ]
    )
    for w, h in ((320, 180), (800, 400), (1, 1), (1200, 300), (480, 240)):
        chart.resize(w, h)
        chart.resizeEvent(QResizeEvent(QSize(w, h), QSize(480, 240)))
        for x in (-50.0, 0.0, float(w) * 0.25, float(w) * 0.5, float(w) * 0.9, float(w) + 50.0):
            chart.mouseMoveEvent(_make_mouse_move(chart, x, float(h) * 0.5))
        chart.leaveEvent(QEvent(QEvent.Type.Leave))
        _paint_widget(chart)


def test_price_history_chart_empty_single_and_identical_timestamps(qapp: QApplication) -> None:
    chart = PriceHistoryChartWidget()
    chart.resize(520, 280)
    _paint_widget(chart)
    chart.mouseMoveEvent(_make_mouse_move(chart, 200.0, 120.0))
    assert chart.hovered_index is None

    chart.set_data(
        "Medkit",
        [PriceHistoryPoint(item_name="Medkit", trade_zone="Outpost Zone", timestamp=1_700_000_000.0, min_price=5000, avg_price=6000, sample_count=3)],
        scrap_value=1000,
    )
    _paint_widget(chart)
    chart.mouseMoveEvent(_make_mouse_move(chart, 260.0, 140.0))
    assert chart.hovered_index == 0

    same_ts = [
        PriceHistoryPoint(item_name="Medkit", trade_zone="Outpost Zone", timestamp=1_700_000_000.0, min_price=1000 + i * 500, avg_price=None, sample_count=1)
        for i in range(6)
    ]
    chart.set_data("Medkit", same_ts, scrap_value=1200)
    _paint_widget(chart)
    chart.mouseMoveEvent(_make_mouse_move(chart, 260.0, 140.0))
    assert chart.hovered_index is not None


def test_price_history_chart_extreme_timestamps_negative_and_huge_prices(qapp: QApplication) -> None:
    chart = PriceHistoryChartWidget()
    chart.resize(520, 280)
    points = [
        PriceHistoryPoint(item_name="Extreme", trade_zone="Outpost Zone", timestamp=-1e12, min_price=-500, avg_price=-100, sample_count=1),
        PriceHistoryPoint(item_name="Extreme", trade_zone="Outpost Zone", timestamp=1_700_000_000.0, min_price=0, avg_price=0, sample_count=2),
        PriceHistoryPoint(item_name="Extreme", trade_zone="Outpost Zone", timestamp=1e15, min_price=9_999_999_999, avg_price=12_000_000_000, sample_count=5),
    ]
    chart.set_data("Extreme", points, scrap_value=100)
    _paint_widget(chart)
    chart.mouseMoveEvent(_make_mouse_move(chart, 100.0, 140.0))
    chart.mouseMoveEvent(_make_mouse_move(chart, 400.0, 140.0))
    chart.leaveEvent(QEvent(QEvent.Type.Leave))
    assert chart.hovered_index is None


def test_price_history_chart_nan_and_inf_values() -> None:
    import subprocess
    import sys

    code = (
        "import os; os.environ['QT_QPA_PLATFORM']='offscreen'; "
        "from PySide6.QtWidgets import QApplication; "
        "from df_tracker.core.models import PriceHistoryPoint; "
        "from df_tracker.ui.charts import PriceHistoryChartWidget; "
        "app = QApplication([]); "
        "c = PriceHistoryChartWidget(); c.resize(520, 280); "
        "c.set_data('Bad', ["
        "PriceHistoryPoint(item_name='Bad', trade_zone='Outpost Zone', timestamp=1700000000.0, min_price=float('nan'), avg_price=float('inf'), sample_count=1), "
        "PriceHistoryPoint(item_name='Bad', trade_zone='Outpost Zone', timestamp=1700003600.0, min_price=float('inf'), avg_price=float('-inf'), sample_count=1)"
        "], scrap_value=500); "
        "c.grab()"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert res.returncode == 0, f"returncode={res.returncode} stderr={res.stderr}"


def test_format_rate_compact_and_elapsed_short_non_finite() -> None:
    assert format_rate_compact(float("nan")) is not None
    assert format_rate_compact(float("inf")) is not None
    assert format_rate_compact(float("-inf")) is not None
    assert format_elapsed_short(float("nan")) is not None
    assert format_elapsed_short(float("inf")) is not None


def test_price_history_chart_resize_paint_storm(qapp: QApplication) -> None:
    chart = PriceHistoryChartWidget()
    points = [
        PriceHistoryPoint(
            item_name="12.7mm Rifle Bullets",
            trade_zone="Outpost Zone",
            timestamp=1_700_000_000.0 + i * 3600.0,
            min_price=1000 + (i % 7) * 250,
            avg_price=1500 + (i % 5) * 300,
            sample_count=i + 1,
        )
        for i in range(60)
    ]
    chart.set_data("12.7mm Rifle Bullets", points, scrap_value=500)
    for w, h in ((360, 240), (700, 360), (20, 20), (520, 280)):
        chart.resize(w, h)
        for x in (0.0, float(w) * 0.3, float(w) * 0.7, float(w)):
            chart.mouseMoveEvent(_make_mouse_move(chart, x, float(h) * 0.5))
        _paint_widget(chart)


def test_calibrator_preset_switching_and_degenerate_regions(qapp: QApplication) -> None:
    widget = VisualCalibratorWidget()
    widget.resize(800, 500)
    presets_seen: list[str] = []
    widget.preset_applied.connect(presets_seen.append)

    widget.apply_preset("outpost")
    assert widget.active_preset == "outpost"
    widget.apply_preset("inner_city")
    assert widget.active_preset == "inner_city"
    widget.apply_preset("nonexistent_preset")
    assert widget.active_preset == "inner_city"
    assert presets_seen == ["outpost", "inner_city", "inner_city"]

    clamped = widget.set_region("xp", NormalizedRegion(x=0.99, y=0.99, w=0.0, h=-0.5))
    assert clamped.w >= MIN_REGION_SIZE
    assert clamped.h >= MIN_REGION_SIZE
    assert 0.0 <= clamped.x <= 1.0 - clamped.w
    assert 0.0 <= clamped.y <= 1.0 - clamped.h

    crop = widget.crop_region("xp")
    assert crop.size[0] >= 1 and crop.size[1] >= 1


def test_region_canvas_inverted_handle_drag(qapp: QApplication) -> None:
    canvas = RegionCanvasWidget()
    canvas.resize(640, 360)
    canvas.set_region("xp", NormalizedRegion(x=0.2, y=0.2, w=0.2, h=0.2))
    box = canvas._region_rect_canvas("xp")

    canvas.mousePressEvent(_make_mouse_press(canvas, box.left(), box.top()))
    canvas.mouseMoveEvent(_make_mouse_move(canvas, box.right() + 120.0, box.bottom() + 120.0))
    canvas.mouseReleaseEvent(_make_mouse_release(canvas, box.right() + 120.0, box.bottom() + 120.0))

    reg = canvas.regions["xp"]
    assert reg.w >= MIN_REGION_SIZE
    assert reg.h >= MIN_REGION_SIZE
    assert 0.0 <= reg.x + reg.w <= 1.0 + 1e-4
    assert 0.0 <= reg.y + reg.h <= 1.0 + 1e-4


def test_screen_snip_overlay_degenerate_and_inverted_drags(qapp: QApplication) -> None:
    shot = Image.new("RGB", (640, 360), (20, 20, 20))
    completed: list[dict] = []
    overlay = ScreenSnipOverlay(shot, target_rect=QRect(0, 0, 640, 360))
    overlay.snip_completed.connect(completed.append)

    overlay.mousePressEvent(_make_mouse_press(overlay, 100.0, 100.0))
    overlay.mouseMoveEvent(_make_mouse_move(overlay, 102.0, 102.0))
    overlay.mouseReleaseEvent(_make_mouse_release(overlay, 102.0, 102.0))
    assert overlay.current_step_key == "xp"

    inv_xp = overlay.simulate_drag((0.8, 0.7), (0.2, 0.1))
    assert inv_xp is not None
    assert inv_xp.w >= MIN_REGION_SIZE and inv_xp.h >= MIN_REGION_SIZE
    assert overlay.current_step_key == "cash"

    overlay.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier))
    assert overlay.current_step_key == "loot"

    deg_loot = overlay.simulate_drag((0.5, 0.5), (0.5, 0.5))
    assert deg_loot is not None
    assert deg_loot.w >= MIN_REGION_SIZE and deg_loot.h >= MIN_REGION_SIZE
    assert len(completed) == 1
    assert set(completed[0].keys()) == {"xp", "loot"}


def test_calibrator_async_ocr_after_widget_deleted(qapp: QApplication) -> None:
    started = threading.Event()
    release = threading.Event()
    worker_errors: list[BaseException] = []

    orig_excepthook = threading.excepthook

    def _capture_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            worker_errors.append(args.exc_value)

    threading.excepthook = _capture_hook
    try:
        def _slow_callback(_key: str, _crop: Image.Image) -> str:
            started.set()
            release.wait(timeout=2.0)
            return "slow text"

        widget = VisualCalibratorWidget(ocr_preview_callback=_slow_callback)
        widget.refresh_ocr_previews_async(keys=["xp"])
        assert started.wait(timeout=1.0)

        import shiboken6

        shiboken6.delete(widget)
        del widget

        release.set()
        time.sleep(0.15)
        qapp.processEvents()
    finally:
        threading.excepthook = orig_excepthook

    assert not worker_errors, f"Unhandled thread errors: {worker_errors!r}"


def test_onboarding_wizard_full_navigation_and_reopen(qapp: QApplication) -> None:
    wizard = OnboardingWizardDialog(window_detected=True)
    assert wizard.step_count == 6
    assert wizard.current_step == 0
    assert not wizard.back_button.isEnabled()

    wizard.go_back()
    assert wizard.current_step == 0

    for expected in range(1, 6):
        wizard.go_next()
        assert wizard.current_step == expected
        assert wizard.back_button.isEnabled()

    assert wizard.next_button.text() == "Start Tracking"
    wizard.go_next()
    assert wizard.current_step == 5

    wizard.next_button.click()
    assert wizard.result() == OnboardingWizardDialog.DialogCode.Accepted

    for expected in range(4, -1, -1):
        wizard.go_back()
        assert wizard.current_step == expected

    wizard.show()
    wizard.skip_button.click()
    assert wizard.result() == OnboardingWizardDialog.DialogCode.Rejected

    reopened = OnboardingWizardDialog(window_detected=False)
    assert reopened.current_step == 0
    assert reopened.step_count == 6
    reopened.close()


def test_themes_fallback_and_clamping() -> None:
    assert normalize_theme_id("does_not_exist") == DEFAULT_THEME_ID
    assert normalize_theme_id("") == DEFAULT_THEME_ID
    assert normalize_theme_id("  CLEAN_LIGHT ") == THEME_CLEAN_LIGHT

    with pytest.raises(KeyError):
        get_theme("does_not_exist")

    manager = ThemeManager(theme_id="unknown_theme", overlay_opacity=-5.0, dashboard_opacity=99.0, overlay_scale=0.01)
    assert manager.theme_id == DEFAULT_THEME_ID
    assert manager.overlay_opacity == 0.25
    assert manager.dashboard_opacity == 1.0
    assert manager.overlay_scale == 0.75

    manager.set_theme(THEME_MODERN_OBSIDIAN)
    assert manager.theme_id == THEME_MODERN_OBSIDIAN
    with pytest.raises(KeyError):
        manager.set_theme("not_a_theme")

    assert clamp_opacity(0.0) == 0.25
    assert clamp_opacity(2.0) == 1.0
    assert clamp_scale(-1.0) == 0.75
    assert clamp_scale(5.0) == 1.50


def test_hotkeys_parsing_edge_strings_and_manager(qapp: QApplication) -> None:
    for bad in ("", "   ", "+++", "Ctrl+", "Alt+Shift", "Ctrl+A+B"):
        with pytest.raises(ValueError):
            parse_hotkey_string(bad)

    mods, vk = parse_hotkey_string("  ctrl + alt + shift + f  ")
    assert mods != 0 and vk > 0

    backend = _FakeHotkeyBackend(fail_vks={vk})
    manager = GlobalHotkeyManager(backend=backend, install_native_filter=False)
    triggered: list[str] = []
    manager.hotkey_triggered.connect(triggered.append)

    results = manager.register_bindings(
        {
            "ok_action": DEFAULT_HOTKEYS["toggle_overlay"],
            "bad_combo": "Ctrl+Alt",
            "empty_combo": "",
            "blocked_combo": "Ctrl+Alt+Shift+F",
        }
    )
    assert results["ok_action"] is True
    assert results["bad_combo"] is False
    assert results["empty_combo"] is False
    assert results["blocked_combo"] is False
    assert set(manager.failed_actions) == {"bad_combo", "empty_combo", "blocked_combo"}

    hk_id = manager.hotkey_id_for_action("ok_action")
    assert hk_id is not None
    assert manager.dispatch_hotkey_id(hk_id) is True
    assert manager.dispatch_hotkey_id(999_999) is False
    assert triggered == ["ok_action"]

    manager.close()
    manager.close()
    assert manager.hotkey_id_for_action("ok_action") is None


def test_tray_controller_status_and_menu_updates(qapp: QApplication) -> None:
    tray = TrayController()
    assert not tray.icon.isNull()
    events: list[str] = []
    tray.toggle_dashboard_requested.connect(lambda: events.append("dashboard"))
    tray.toggle_overlay_requested.connect(lambda: events.append("overlay"))
    tray.toggle_pause_requested.connect(lambda: events.append("pause"))
    tray.minimize_overlay_requested.connect(lambda: events.append("minimize"))
    tray.toggle_lock_requested.connect(lambda: events.append("lock"))
    tray.manual_loot_requested.connect(lambda: events.append("loot"))
    tray.quit_requested.connect(lambda: events.append("quit"))

    tray.set_paused_state(True)
    assert "Resume" in tray.pause_action.text()
    tray.set_paused_state(False)
    assert "Pause" in tray.pause_action.text()

    tray.set_minimized_state(True)
    assert "Expand" in tray.minimize_action.text()
    tray.set_minimized_state(False)
    assert "Minimize" in tray.minimize_action.text()

    tray.set_locked_state(True)
    assert "Unlock" in tray.lock_action.text()
    tray.set_locked_state(False)
    assert "Lock" in tray.lock_action.text()

    tray.set_status_tooltip("Tracking")
    tray.show()
    tray.show_notification("Title", "Message")
    tray.hide()

    for act in (
        tray.dashboard_action,
        tray.overlay_action,
        tray.minimize_action,
        tray.pause_action,
        tray.lock_action,
        tray.manual_loot_action,
        tray.quit_action,
    ):
        act.trigger()

    assert events == ["dashboard", "overlay", "minimize", "pause", "lock", "loot", "quit"]


def test_single_instance_guard_lifecycle(qapp: QApplication) -> None:
    assert build_instance_key(None) == DEFAULT_INSTANCE_KEY
    key_a = build_instance_key("some/path/tracker.db")
    key_b = build_instance_key("some/path/tracker.db")
    assert key_a == key_b

    unique_key = f"DFCompanion.R2Test.{uuid.uuid4().hex[:12]}"
    primary = SingleInstanceGuard(unique_key, use_win32_mutex=False)
    secondary = SingleInstanceGuard(unique_key, use_win32_mutex=False)
    activations: list[int] = []
    primary.activate_requested.connect(lambda: activations.append(1))

    try:
        assert primary.acquire_or_activate(timeout_ms=200) is True
        assert primary.is_primary is True
        assert primary.acquire_or_activate(timeout_ms=200) is True

        assert secondary.acquire_or_activate(timeout_ms=200) is False
        assert secondary.is_primary is False

        deadline = time.monotonic() + 0.5
        while not activations and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert len(activations) >= 1
    finally:
        secondary.close()
        primary.close()
        primary.close()

    assert primary.is_primary is False
    reacquired = SingleInstanceGuard(unique_key, use_win32_mutex=False)
    try:
        assert reacquired.acquire_or_activate(timeout_ms=200) is True
    finally:
        reacquired.close()


def test_app_loot_correction_alias_learning_and_recalculate(qapp: QApplication, tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    tracker = _make_tracker(tmp_path, now)
    try:
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=now[0],
                xp=XpReading(level=100, current_xp=1000, target_xp=2000, percent=50.0, precision_step=1, raw_text="LVL 100"),
            )
        )
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=now[0] + 1.0,
                loot=LootReading(
                    kind=LootKind.ITEM,
                    item_name="M3dk1t Garbled",
                    quantity=1,
                    raw_text="M3dk1t Garbled",
                ),
            )
        )
        assert len(tracker.valuation_engine.entries) == 1
        tracker.apply_loot_correction(0, "12.7mm Rifle Ammo", quantity=50, learn_alias=True)
        entry = tracker.valuation_engine.entries[0]
        assert entry.item_name == "12.7mm Rifle Ammo"
        assert entry.quantity == 50

        aliases = tracker.db.list_aliases() if hasattr(tracker.db, "list_aliases") else None
        if aliases is not None:
            assert any("m3dk1t" in str(a).lower() for a in aliases)

        tracker.refresh_market_prices()
        assert len(tracker.valuation_engine.entries) == 1
    finally:
        tracker.shutdown()


def test_dashboard_custom_timer_invalid_and_extreme_inputs(qapp: QApplication, tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    tracker = _make_tracker(tmp_path, now)
    try:
        dash = tracker.dashboard
        dash.custom_timer_name_input.setText("   ")
        dash.custom_timer_minutes_spin.setValue(0)
        dash.custom_timer_seconds_spin.setValue(0)
        dash._on_add_custom_timer()
        states = tracker.timer_manager.get_active_states(now=now[0])
        assert len(states) == 1
        assert states[0].timer.name == "Custom Timer"
        assert states[0].timer.duration_seconds == 60.0

        dash.custom_timer_name_input.setText("Extreme")
        dash.custom_timer_minutes_spin.setValue(dash.custom_timer_minutes_spin.maximum())
        dash.custom_timer_seconds_spin.setValue(dash.custom_timer_seconds_spin.maximum())
        dash._on_add_custom_timer()
        states = tracker.timer_manager.get_active_states(now=now[0])
        assert len(states) == 2
        assert all(math.isfinite(s.timer.duration_seconds) and s.timer.duration_seconds > 0 for s in states)
    finally:
        tracker.shutdown()


def test_app_history_tag_filtering_and_deletion(qapp: QApplication, tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    tracker = _make_tracker(tmp_path, now)
    try:
        tracker._on_run_tag_changed("bossing")
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=now[0],
                xp=XpReading(level=100, current_xp=1000, target_xp=2000, percent=50.0, precision_step=1, raw_text="LVL 100"),
            )
        )
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=now[0] + 1.0,
                cash=CashReading(amount=5000, raw_text="$5,000"),
            )
        )
        saved = tracker.save_current_session()
        assert saved is not None
        sid = saved.id

        tracker._on_history_tag_filter_changed("bossing")
        assert tracker.dashboard.history_table.rowCount() >= 1

        tracker._on_history_tag_filter_changed("nonexistent_tag")
        assert tracker.dashboard.history_table.rowCount() == 0

        tracker._on_history_tag_filter_changed("")
        assert tracker.dashboard.history_table.rowCount() >= 1

        assert tracker.delete_saved_session(sid) is True
        assert tracker.delete_saved_session(sid) is False
        assert tracker.db.get_session(sid) is None
    finally:
        tracker.shutdown()


def test_dashboard_load_settings_state_corrupt_values(qapp: QApplication, tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    tracker = _make_tracker(tmp_path, now)
    try:
        corrupt = {
            "theme_id": "nonexistent",
            "overlay_opacity": "not_a_number",
            "dashboard_opacity": None,
            "overlay_scale": float("nan"),
            "min_loot_take_value": "bad_int",
            "poll_interval_seconds": float("inf"),
            "live_window_seconds": "bad",
            "rolling_window_seconds": None,
            "overlay_rows": "not_a_mapping",
            "hotkeys": 12345,
        }
        tracker.dashboard.load_settings_state(corrupt)
    finally:
        tracker.shutdown()


def test_app_shutdown_idempotency(qapp: QApplication, tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    tracker = _make_tracker(tmp_path, now)
    tracker.shutdown()
    tracker.shutdown()
    tracker.shutdown()
