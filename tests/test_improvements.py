from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from df_tracker.core.models import (
    SessionValuationSummary,
    TimerPreset,
    ValuatedLootItem,
    ValuationAction,
    XpReading,
)
from df_tracker.core.session_engine import SessionEngine
from df_tracker.core.timers import TimerManager
from df_tracker.ui.calibrator import SNIP_STEP_INSTRUCTIONS, ScreenSnipOverlay, load_reference_game_snapshot
from df_tracker.ui.dashboard import DashboardWindow, HotkeyCaptureEdit
from df_tracker.ui.overlay import MiniHudOverlay, OVERLAY_ROW_KEYS


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_session_engine_tracks_live_rolling_and_session_xp_rates() -> None:
    engine = SessionEngine(live_window_seconds=60.0, rolling_window_seconds=300.0)
    engine.start(timestamp=0.0)
    engine.ingest_xp(XpReading(180, 0, 7_000_000, 0.0, 1), timestamp=0.0)
    engine.ingest_xp(XpReading(180, 100_000, 7_000_000, 1.4, 1), timestamp=60.0)
    engine.ingest_xp(XpReading(180, 100_000, 7_000_000, 1.4, 1), timestamp=240.0)
    engine.ingest_xp(XpReading(180, 160_000, 7_000_000, 2.3, 1), timestamp=300.0)

    snap = engine.snapshot(timestamp=300.0)
    assert snap.live_window_seconds == 60.0
    assert snap.rolling_window_seconds == 300.0
    assert snap.live_xp_per_hour == 60_000 * 60
    assert snap.rolling_xp_per_hour == 160_000 * 12
    assert snap.session_xp_per_hour == 160_000 * 12

    engine.set_live_window_seconds(120.0)
    snap2 = engine.snapshot(timestamp=300.0)
    assert snap2.live_window_seconds == 120.0
    assert snap2.live_xp_per_hour == 60_000 * 30


def test_overlay_icons_hotkeys_strip_and_configurable_rows() -> None:
    _ensure_qapp()
    overlay = MiniHudOverlay(locked=True)
    assert "live_xp_rate" in OVERLAY_ROW_KEYS
    assert "rolling_xp_rate" in OVERLAY_ROW_KEYS
    assert "hotkeys" in OVERLAY_ROW_KEYS

    overlay.set_hotkeys(
        {
            "toggle_lock": "Ctrl+Alt+L",
            "toggle_pause": "Ctrl+Alt+P",
            "minimize_overlay": "Ctrl+Alt+M",
            "manual_loot": "Ctrl+Alt+F",
            "loot_pass": "Ctrl+Alt+Y",
            "loot_fail": "Ctrl+Alt+N",
        }
    )
    hk_text = overlay.kpi_texts()["hotkeys"]
    assert "Ctrl+Alt+L" in hk_text
    assert "Ctrl+Alt+F" in hk_text
    assert "Ctrl+Alt+Y" in hk_text
    assert "Ctrl+Alt+N" in hk_text

    assert not overlay._lock_badge.pixmap().isNull()
    assert "Locked" in overlay._lock_badge.toolTip()
    assert not overlay.pause_button.icon().isNull()
    assert not overlay.minimize_button.icon().isNull()
    overlay.set_locked(False)
    assert "Unlocked" in overlay._lock_badge.toolTip()
    assert not overlay.minimize_button.isHidden()


def test_screen_snip_overlay_guided_drag_skip_and_cancel() -> None:
    _ensure_qapp()
    shot = load_reference_game_snapshot()
    snipper = ScreenSnipOverlay(shot, steps=["xp", "cash", "loot"])
    captured: list[tuple[str, object]] = []
    completed: list[dict] = []
    snipper.region_snipped.connect(lambda k, r: captured.append((k, r)))
    snipper.snip_completed.connect(lambda d: completed.append(d))

    assert snipper.current_step_key == "xp"
    assert "LVL" in SNIP_STEP_INSTRUCTIONS["xp"]["sample"]
    snipper.simulate_drag((0.02, 0.16), (0.28, 0.24))
    assert snipper.current_step_key == "cash"
    snipper.skip_current_step()
    assert snipper.current_step_key == "loot"
    snipper.simulate_drag((0.30, 0.40), (0.70, 0.56))

    assert len(captured) == 2
    assert len(completed) == 1
    assert set(completed[0].keys()) == {"xp", "loot"}


def test_settings_wheel_guard_blocks_unfocused_scroll_changes() -> None:
    _ensure_qapp()
    dash = DashboardWindow()
    dash.tabs.setCurrentIndex(7)
    dash.poll_interval_spinbox.clearFocus()
    before = dash.poll_interval_spinbox.value()

    wheel = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPointF(0, 120).toPoint(),
        QPointF(0, 120).toPoint(),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(dash.poll_interval_spinbox, wheel)
    assert dash.poll_interval_spinbox.value() == before
    dash.close()


def test_hotkey_capture_edit_records_validates_and_rejects_bare_keys() -> None:
    _ensure_qapp()
    edit = HotkeyCaptureEdit("Alt+Shift+O", require_modifier=True)
    recorded: list[str] = []
    errors: list[str] = []
    edit.hotkey_recorded.connect(recorded.append)
    edit.validation_error.connect(errors.append)

    edit.start_recording()
    assert edit.is_recording
    edit.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier))
    assert len(errors) == 1
    assert edit.is_recording

    edit.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert not edit.is_recording
    assert edit.text() == "Alt+Shift+O"

    edit.start_recording()
    edit.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_K,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )
    )
    assert not edit.is_recording
    assert recorded == ["Ctrl+Alt+K"]
    assert edit.text() == "Ctrl+Alt+K"


def test_update_timers_and_loot_reuse_existing_row_widgets() -> None:
    _ensure_qapp()
    dash = DashboardWindow()
    tm = TimerManager(clock=lambda: 100.0)
    tm.start_preset(TimerPreset.BOOST_1H)
    states1 = tm.get_active_states(now=110.0)
    dash.update_timers(states1)
    first_widget = dash.timers_table.cellWidget(0, 4)

    states2 = tm.get_active_states(now=111.0)
    dash.update_timers(states2)
    assert dash.timers_table.cellWidget(0, 4) is first_widget
    assert dash.timers_table.item(0, 2).text() != states1[0].timer.name

    item1 = ValuatedLootItem(
        timestamp=1.0,
        item_name="Medkit",
        quantity=1,
        scrap_value=100,
        market_value=5000,
        best_action=ValuationAction.SELL,
    )
    item2 = ValuatedLootItem(
        timestamp=2.0,
        item_name="Bandages",
        quantity=2,
        scrap_value=50,
        market_value=1900,
        best_action=ValuationAction.SELL,
    )
    summary = SessionValuationSummary(item_count=1, scrap_total=100, market_sell_total=5000)
    dash.update_loot_entries([item1], summary)
    row0_fix = dash.loot_table.cellWidget(0, 7)

    dash.update_loot_entries([item1, item2], summary)
    assert dash.loot_table.cellWidget(0, 7) is row0_fix
    assert dash.loot_table.rowCount() == 2
    dash.close()


def test_app_icon_is_multi_resolution_and_app_user_model_id_is_safe() -> None:
    import sys
    from df_tracker.capture.win32_window import set_app_user_model_id
    from df_tracker.ui.tray import create_app_icon

    _ensure_qapp()
    icon = create_app_icon()
    assert not icon.isNull()
    widths = sorted(s.width() for s in icon.availableSizes())
    assert 16 in widths and 32 in widths and 256 in widths

    ok = set_app_user_model_id("DFTracker.Companion.Test")
    if sys.platform == "win32":
        assert ok is True
    else:
        assert ok is False


def test_overlay_initial_position_is_bottom_right_not_centered() -> None:
    from df_tracker.app import DFTrackerApp

    app = _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        screen = app.primaryScreen().availableGeometry()
        geom = tracker.overlay.geometry()
        assert geom.right() <= screen.right()
        assert geom.bottom() <= screen.bottom()
        assert geom.left() >= screen.left()
        assert geom.top() >= screen.top()
        assert geom.center().x() > screen.center().x()
        assert geom.center().y() > screen.center().y()
    finally:
        tracker.shutdown()


def test_overlay_text_has_no_missing_font_glyphs() -> None:
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import QLabel, QPushButton

    _ensure_qapp()
    overlay = MiniHudOverlay(theme="df_native", locked=False)
    overlay.set_hotkeys(
        {
            "toggle_lock": "Alt+Shift+L",
            "toggle_pause": "Alt+Shift+P",
            "minimize_overlay": "Alt+Shift+M",
            "toggle_overlay": "Alt+Shift+O",
        }
    )
    overlay.ensurePolished()
    widgets = [*overlay.findChildren(QLabel), *overlay.findChildren(QPushButton)]
    missing: list[tuple[str, str]] = []
    for widget in widgets:
        text = widget.text()
        if not text:
            continue
        metrics = QFontMetrics(widget.font())
        for ch in text:
            if ch.isspace():
                continue
            if not metrics.inFont(ch):
                missing.append((widget.objectName() or type(widget).__name__, ch))
    assert not missing, f"Missing font glyphs in overlay: {missing}"


def test_live_and_timer_spinboxes_ignore_unfocused_wheel_events() -> None:
    _ensure_qapp()
    dash = DashboardWindow()
    try:
        wheel = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPointF(0, 120).toPoint(),
            QPointF(0, 120).toPoint(),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        for widget in (
            dash.boost_spinbox,
            dash.custom_timer_minutes_spin,
            dash.custom_timer_seconds_spin,
        ):
            widget.clearFocus()
            before = widget.value()
            QApplication.sendEvent(widget, wheel)
            assert widget.value() == before
    finally:
        dash.close()


def test_launch_screen_snipper_hides_and_restores_tracker_windows() -> None:
    from df_tracker.app import DFTrackerApp

    _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        tracker.show_windows()
        assert tracker.dashboard.isVisible()
        assert tracker.overlay.isVisible()

        snipper = tracker.launch_screen_snipper("all")
        assert not tracker.dashboard.isVisible()
        assert not tracker.overlay.isVisible()
        assert snipper.isVisible()

        snipper.simulate_drag((0.02, 0.16), (0.28, 0.24))
        snipper.simulate_drag((0.02, 0.24), (0.20, 0.30))
        snipper.simulate_drag((0.30, 0.40), (0.70, 0.56))
        assert not snipper.isVisible()
        assert tracker.dashboard.isVisible()
        assert tracker.overlay.isVisible()

        snipper2 = tracker.launch_screen_snipper("xp")
        assert not tracker.dashboard.isVisible()
        assert not tracker.overlay.isVisible()
        snipper2.keyPressEvent(
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        assert not snipper2.isVisible()
        assert tracker.dashboard.isVisible()
        assert tracker.overlay.isVisible()
    finally:
        tracker.shutdown()


def test_snip_completion_does_not_block_ui_thread_during_slow_ocr() -> None:
    import time

    from df_tracker.app import DFTrackerApp

    app = _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        def slow_ocr(key: str, _crop: object) -> str:
            time.sleep(0.25)
            return f"parsed-{key}"

        tracker.dashboard.calibrator.set_ocr_preview_callback(slow_ocr)
        tracker.show_windows()
        updated: list[dict] = []
        tracker.dashboard.calibrator.previews_updated.connect(updated.append)

        snipper = tracker.launch_screen_snipper("all")
        snipper.simulate_drag((0.02, 0.16), (0.28, 0.24))
        snipper.simulate_drag((0.02, 0.24), (0.20, 0.30))

        t0 = time.perf_counter()
        snipper.simulate_drag((0.30, 0.40), (0.70, 0.56))
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.15, f"Snip completion blocked UI thread for {elapsed:.3f}s"
        assert not snipper.isVisible()
        assert tracker.dashboard.isVisible()

        deadline = time.perf_counter() + 3.0
        while not updated and time.perf_counter() < deadline:
            app.processEvents()
            time.sleep(0.01)

        assert updated, "Async OCR preview never emitted previews_updated"
        previews = tracker.dashboard.calibrator.preview_texts()
        assert previews["xp"] == "parsed-xp"
        assert previews["cash"] == "parsed-cash"
        assert previews["loot"] == "parsed-loot"
    finally:
        tracker.shutdown()


def test_session_engine_sliding_windows_recompute_on_window_resize() -> None:
    import pytest

    from df_tracker.core.models import XpReading
    from df_tracker.core.session_engine import SessionEngine

    engine = SessionEngine(rolling_window_seconds=300.0, live_window_seconds=60.0)
    engine.start(1000.0)
    engine.ingest_xp(
        XpReading(level=50, current_xp=0, target_xp=1_000_000, percent=0.0, precision_step=1),
        timestamp=1000.0,
    )
    engine.ingest_xp(
        XpReading(level=50, current_xp=10_000, target_xp=1_000_000, percent=1.0, precision_step=1),
        timestamp=1050.0,
    )
    engine.ingest_xp(
        XpReading(level=50, current_xp=15_000, target_xp=1_000_000, percent=1.5, precision_step=1),
        timestamp=1150.0,
    )
    snap_before = engine.snapshot(1150.0)
    assert snap_before.live_xp_per_hour == pytest.approx(5_000 * 3600.0 / 60.0)
    assert snap_before.rolling_xp_per_hour == pytest.approx(15_000 * 3600.0 / 150.0)

    engine.set_live_window_seconds(120.0)
    snap_after = engine.snapshot(1150.0)
    assert snap_after.live_xp_per_hour == pytest.approx(15_000 * 3600.0 / 120.0)

    engine.set_rolling_window_seconds(90.0)
    snap_shrunk = engine.snapshot(1150.0)
    assert snap_shrunk.rolling_xp_per_hour == pytest.approx(5_000 * 3600.0 / 90.0)


def test_loot_table_caps_visible_rows_and_preserves_fix_index() -> None:
    from df_tracker.core.models import SessionValuationSummary, ValuatedLootItem, ValuationAction
    from df_tracker.ui.dashboard import DashboardWindow, MAX_VISIBLE_LOOT_ROWS

    _ensure_qapp()
    dash = DashboardWindow()
    try:
        entries = [
            ValuatedLootItem(
                timestamp=1000.0 + i,
                item_name=f"Item {i}",
                quantity=1,
                scrap_value=100,
                best_value=100,
                best_action=ValuationAction.SCRAP,
            )
            for i in range(120)
        ]
        summary = SessionValuationSummary(
            item_count=120, scrap_total=12_000, best_loot_total=12_000, best_combined_total=12_000
        )
        dash.update_loot_entries(entries, summary, revision=120)
        assert dash.loot_table.rowCount() == MAX_VISIBLE_LOOT_ROWS
        assert dash.loot_table.item(0, 2).text() == f"Item {120 - MAX_VISIBLE_LOOT_ROWS}"
        assert dash.loot_table.item(MAX_VISIBLE_LOOT_ROWS - 1, 2).text() == "Item 119"
        fix_btn = dash.loot_table.cellWidget(MAX_VISIBLE_LOOT_ROWS - 1, 7)
        assert fix_btn is not None
        assert fix_btn.property("entry_index") == 119
    finally:
        dash.close()


def test_chart_renders_600_points_cleanly() -> None:
    from df_tracker.ui.charts import ChartPoint, PerformanceChartWidget

    _ensure_qapp()
    chart = PerformanceChartWidget()
    try:
        chart.resize(640, 240)
        for i in range(600):
            chart.append_point(
                ChartPoint(
                    elapsed_seconds=float(i),
                    xp_per_hour=100_000.0 + i * 500.0,
                    cash_per_hour=50_000.0 + i * 200.0,
                )
            )
        assert len(chart.points) == 600
        assert not chart.grab().isNull()
        assert chart.inspect_at_x(chart.width() / 2.0) is not None
    finally:
        chart.close()


def test_parse_loot_popup_handles_modern_df1_modals_and_rejects_searching() -> None:
    from df_tracker.core.models import LootKind
    from df_tracker.core.ocr_parser import parse_loot_popup

    r1 = parse_loot_popup(
        "ITEMFOUND\n12.7MM RIFLE BULLETS (397]\nWIlL YOU TAKE THEM?\nYES [E]\nNO [T]\n3 1 INVENTORY SLOTS FREE\nm"
    )
    assert r1 is not None
    assert r1.kind == LootKind.ITEM
    assert r1.item_name == "12.7MM RIFLE BULLETS"
    assert r1.quantity == 397

    r2 = parse_loot_popup(
        "ITEM FOUND\n12 GAUGE SHELLS [257]\nWIll YOU TAke theM?\nYES [E]\nNO (T]"
    )
    assert r2 is not None
    assert r2.item_name == "12 GAUGE SHELLS"
    assert r2.quantity == 257

    assert parse_loot_popup("SEARCHING 58%") is None
    assert parse_loot_popup("SEAROHING 58%") is None
    assert parse_loot_popup("E\nSEARCHN6 97%..") is None
    assert parse_loot_popup("www.deadfrontier.com/onlinezombiemmo/index.php") is None
    assert parse_loot_popup("LAUNCH STANDALONE CLIENT") is None


def test_catalog_and_dfprofiler_match_bullets_vs_ammo_and_price_unmatched() -> None:
    from df_tracker.core.models import LootKind, LootReading
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog
    from df_tracker.data.market_client import parse_dfprofiler_prices

    catalog = ItemCatalog()
    match = catalog.match("12.7MM RIFLE BULLETS")
    assert match is not None
    assert match.item.name == "12.7mm Rifle Ammo"
    assert match.item.scrap_value == 5

    payload = {
        "tradelist_maxresults": "2",
        "tradelist_0_itemname": "12.7mm Rifle Bullets",
        "tradelist_0_price": "2000",
        "tradelist_0_quantity": "200",
        "tradelist_1_itemname": "12.7mm Rifle Bullets",
        "tradelist_1_price": "3000",
        "tradelist_1_quantity": "200",
    }
    parsed = parse_dfprofiler_prices(payload, "12.7mm Rifle Ammo")
    assert parsed == (10, 12, 2)

    seen_lookups: list[str] = []

    def lookup(name: str) -> int:
        seen_lookups.append(name)
        return 250

    engine = ValuationEngine(catalog=catalog, price_lookup=lookup)
    entry = engine.add_loot_reading(
        LootReading(kind=LootKind.ITEM, item_name="Brand New Uncataloged Thing", quantity=2)
    )
    assert seen_lookups == ["Brand New Uncataloged Thing"]
    assert entry.market_value == 500


def test_capture_worker_stays_armed_on_searching_and_dedups_identical_loot() -> None:
    from PIL import Image

    from df_tracker.capture.ocr_engine import CaptureWorker, OcrResult
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.capture.win32_window import WindowInfo, WindowRect
    from df_tracker.core.models import LootKind, LootReading

    class _FakeWin:
        def find_game_window(self):
            r = WindowRect(0, 0, 800, 600)
            return WindowInfo(1, "Dead Frontier", "DeadFrontier.exe", 10, r, r, True, True)

        def create_key_poller(self, key, require_foreground=False):
            class _P:
                _was_down = False

                def poll(self, is_target_foreground=False):
                    return False

            return _P()

    class _FakeGrabber:
        def __init__(self):
            self.n = 0

        def grab_region(self, _rect, _region):
            self.n += 1
            v = (self.n * 80) % 255
            return Image.new("RGB", (64, 64), (v, v, v))

        def close(self):
            pass

    seq = [
        (None, OcrResult("SEARCHING 58%", 0.9)),
        (LootReading(kind=LootKind.ITEM, item_name="12 GAUGE SHELLS", quantity=257), OcrResult("ITEM FOUND", 0.95)),
        (LootReading(kind=LootKind.ITEM, item_name="12 GAUGE SHELLS", quantity=257), OcrResult("ITEM FOUND", 0.95)),
    ]

    class _FakeOcr:
        def read_loot(self, _img):
            return seq.pop(0)

    now = [100.0]
    worker = CaptureWorker(
        window_helper=_FakeWin(),
        grabber=_FakeGrabber(),
        ocr_engine=_FakeOcr(),
        regions={"loot": NormalizedRegion(0.25, 0.25, 0.5, 0.5)},
        loot_pending_window_seconds=5.0,
        clock=lambda: now[0],
    )
    worker.poll_once()
    now[0] = 100.5
    worker._loot_armed_until = 105.5
    ev1 = worker.poll_once()
    assert ev1 is not None and ev1.loot is None
    assert worker._loot_armed_until == 105.5

    now[0] = 101.0
    ev2 = worker.poll_once()
    assert ev2 is not None and ev2.loot is not None and ev2.loot.quantity == 257

    now[0] = 102.0
    worker._loot_armed_until = 107.0
    ev3 = worker.poll_once()
    assert ev3 is not None and ev3.loot is None


def test_parse_loot_popup_ignores_corrupted_no_button_after_item_found() -> None:
    from df_tracker.core.ocr_parser import parse_loot_popup

    reading = parse_loot_popup(
        "ITEMFOUND\n9MM RIFLE BULLETS (335]\nWIlL You TAKE ThEM?\nYES [E]\n[) ON\n19 INVENTORY SLOTS FREE\nm"
    )
    assert reading is not None
    assert reading.item_name == "9MM RIFLE BULLETS"
    assert reading.quantity == 335


def test_mark_last_loot_pass_and_fail_update_valuation_and_db() -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.capture.ocr_engine import CaptureEvent
    from df_tracker.core.models import LootKind, LootReading

    _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=1000.0,
                loot=LootReading(kind=LootKind.ITEM, item_name="Medkit", quantity=1),
            )
        )
        assert len(tracker.valuation_engine.entries) == 1
        pass_msg = tracker.mark_last_loot_pass()
        assert pass_msg is not None and "Medkit" in pass_msg
        assert tracker.valuation_engine.entries[0].corrected is True

        fail_msg = tracker.mark_last_loot_fail()
        assert fail_msg is not None and "Medkit" in fail_msg
        assert len(tracker.valuation_engine.entries) == 0
    finally:
        tracker.shutdown()


def test_onboarding_wizard_steps_through_six_pages_with_screenshot() -> None:
    from df_tracker.ui.onboarding import OnboardingWizardDialog

    _ensure_qapp()
    dlg = OnboardingWizardDialog(window_detected=True)
    try:
        assert dlg.step_count == 6
        assert dlg.current_step == 0
        for expected in range(1, 6):
            dlg.go_next()
            assert dlg.current_step == expected
        dlg.go_back()
        assert dlg.current_step == 4
        assert dlg.screenshot_preview_label.pixmap() is not None
        assert not dlg.screenshot_preview_label.pixmap().isNull()
    finally:
        dlg.close()


def test_price_snapshot_client_loads_gzip_and_honors_304_etag() -> None:
    import gzip
    import json

    from df_tracker.data.database import Database
    from df_tracker.data.price_snapshot import PriceSnapshotClient

    db = Database(":memory:")
    try:
        payload = {
            "updated_at": 1_700_000_000.0,
            "trade_zone": "Outpost Zone",
            "items": {
                "12 Gauge Shells": {"min": 13, "avg": 20, "count": 200},
                "9mm Rifle Ammo": {"min": 6, "avg": 11, "count": 150},
            },
        }
        gz_bytes = gzip.compress(json.dumps(payload).encode("utf-8"))
        seen_etags: list[str | None] = []
        calls = [0]

        def fake_fetch(_url: str, etag: str | None = None):
            seen_etags.append(etag)
            calls[0] += 1
            if calls[0] == 1:
                return 200, gz_bytes, '"etag-v1"'
            return 304, b"", etag

        client = PriceSnapshotClient(db, fetch_fn=fake_fetch)
        assert client.sync_zone("Outpost Zone") == 2
        rec = db.get_price_cache("12 Gauge Shells", "Outpost Zone")
        assert rec is not None and rec.market_price == 13
        assert client.sync_zone("Outpost Zone") == 0
        assert seen_etags == [None, '"etag-v1"']
    finally:
        db.close()


def test_overlay_resizes_immediately_when_rows_toggled() -> None:
    _ensure_qapp()
    overlay = MiniHudOverlay()
    try:
        overlay.show()
        h_before = overlay.height()
        overlay.set_row_visible("eta", False)
        overlay.set_row_visible("last_loot", False)
        h_smaller = overlay.height()
        assert h_smaller < h_before

        overlay.set_row_visible("eta", True)
        overlay.set_row_visible("last_loot", True)
        assert overlay.height() >= h_smaller
    finally:
        overlay.close()


def test_dashboard_highlights_overlay_settings_and_switches_loot_views() -> None:
    from df_tracker.core.models import SessionValuationSummary, ValuatedLootItem, ValuationAction
    from df_tracker.ui.dashboard import DashboardWindow

    _ensure_qapp()
    dash = DashboardWindow()
    try:
        dash.highlight_overlay_settings()
        assert dash.tabs.currentIndex() == 7
        assert "border: 2px solid" in dash.overlay_group.styleSheet()

        entries = [
            ValuatedLootItem(
                timestamp=1000.0,
                item_name="12 Gauge Shells",
                quantity=257,
                scrap_value=771,
                market_value=3341,
                best_value=3341,
                best_action=ValuationAction.SELL,
            )
        ]
        summary = SessionValuationSummary(
            item_count=1,
            scrap_total=771,
            market_sell_total=3341,
            best_loot_total=3341,
            best_combined_total=3341,
        )
        dash.update_loot_entries(entries, summary, revision=1)
        dash.loot_view_thumbnails_button.click()
        assert dash.loot_view_stack.currentIndex() == 1
        assert dash.loot_thumbnail_list.count() == 1
    finally:
        dash.close()


def test_onboarding_welcome_copy_uses_plain_language() -> None:
    from PySide6.QtWidgets import QLabel

    from df_tracker.ui.onboarding import OnboardingWizardDialog

    _ensure_qapp()
    dlg = OnboardingWizardDialog(window_detected=True)
    try:
        texts = " ".join(lbl.text().lower() for lbl in dlg.findChildren(QLabel))
        assert "memory reading" not in texts
        assert "injection" not in texts
        assert "screenshot" in texts
        assert "outpost" in texts
        assert "use at your own risk" in texts
        assert "no longer formally approves" in texts

        emitted: list[bool] = []
        dlg.customize_overlay_requested.connect(lambda: emitted.append(True))
        dlg.customize_overlay_button.click()
        assert emitted == [True]
    finally:
        dlg.close()


def test_capture_worker_captures_subsecond_loot_popup_and_classifies_async() -> None:
    import time
    from PIL import Image

    from df_tracker.capture.ocr_engine import CaptureWorker, OcrResult
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.capture.win32_window import WindowInfo, WindowRect
    from df_tracker.core.models import LootKind, LootReading

    class _FakeWin:
        def find_game_window(self):
            r = WindowRect(0, 0, 800, 600)
            return WindowInfo(1, "Dead Frontier", "DeadFrontier.exe", 10, r, r, True, True)

        def create_key_poller(self, key, require_foreground=False):
            class _P:
                _was_down = False

                def poll(self, is_target_foreground=False):
                    return False

            return _P()

    popup_img = Image.new("RGB", (64, 64), (20, 20, 20))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(popup_img)
    draw.rectangle((16, 4, 48, 16), fill=(245, 245, 245))
    draw.rectangle((16, 44, 48, 56), fill=(245, 245, 245))
    terrain_img = Image.new("RGB", (64, 64), (160, 160, 160))
    t_start = time.monotonic()

    class _FlashGrabber:
        def grab_region(self, _rect, _region):
            elapsed = time.monotonic() - t_start
            # Popup is only visible from 0.12s to 0.37s (0.25s total) before closing.
            if 0.12 <= elapsed <= 0.37:
                return popup_img
            return terrain_img

        def close(self):
            pass

    class _SlowOcr:
        def read_xp(self, _img):
            return None, OcrResult("", 0.0)

        def read_cash(self, _img):
            return None, OcrResult("", 0.0)

        def read_loot(self, img):
            time.sleep(0.35)
            avg = img.getpixel((0, 0))[0]
            if avg < 50:
                return (
                    LootReading(kind=LootKind.ITEM, item_name="12.7mm Rifle Bullets", quantity=397),
                    OcrResult("ITEM FOUND", 0.95),
                )
            return None, OcrResult("", 0.0)

    captured_loot: list[LootReading] = []
    worker = CaptureWorker(
        window_helper=_FakeWin(),
        grabber=_FlashGrabber(),
        ocr_engine=_SlowOcr(),
        regions={"loot": NormalizedRegion(0.25, 0.25, 0.5, 0.5)},
        poll_interval_seconds=2.0,
        on_event=lambda ev: captured_loot.append(ev.loot) if ev.loot is not None else None,
    )
    worker.start()
    try:
        deadline = time.monotonic() + 2.5
        while not captured_loot and time.monotonic() < deadline:
            time.sleep(0.02)
        assert captured_loot
        assert captured_loot[0].item_name == "12.7mm Rifle Bullets"
        assert captured_loot[0].quantity == 397
    finally:
        worker.stop()


def test_color_tag_stripping_and_non_modal_noise_rejection() -> None:
    from df_tracker.core.ocr_parser import has_loot_modal_anchor, parse_loot_popup

    r = parse_loot_popup(
        "ITEMFOUND\n(GREY) EXTERMINATOR REACTIVE\nWIll You TaKe It?\nYES [E]\n[1] ON\n29 INVENTORY SLOTS FREE"
    )
    assert r is not None
    assert r.item_name == "EXTERMINATOR REACTIVE"
    assert r.quantity == 1

    assert parse_loot_popup("BEARCHIND BU%....") is None
    assert parse_loot_popup("SEARCHINC4B%.") is None
    assert parse_loot_popup("SEAACHIMG 89") is None

    assert has_loot_modal_anchor("DYSFUNKTIONAL\nRAW FORCE") is False
    assert has_loot_modal_anchor("BEARCHIND BU%....") is False
    assert has_loot_modal_anchor("ITEMFOUND\n(GREY) EXTERMINATOR REACTIVE") is True
    assert has_loot_modal_anchor("You found 40 x 5.56mm Rifle Ammo") is True


def test_auto_session_starts_on_inner_city_and_stops_on_outpost() -> None:
    from df_tracker.app import DFTrackerApp, INNER_CITY_ABSENCE_STOP_SECONDS
    from df_tracker.capture.ocr_engine import CaptureEvent
    from df_tracker.core.models import XpReading

    _ensure_qapp()
    now = [1000.0]
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        clock=lambda: now[0],
        async_audio=False,
    )
    try:
        assert tracker._settings["auto_session_inner_city"] is True
        xp1 = XpReading(level=207, current_xp=13_000_000, target_xp=15_000_000, percent=86.6, precision_step=1000)
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp1, source="capture"))
        first_sid = tracker._active_session_id
        assert first_sid is not None
        assert tracker.session_engine.is_paused is False

        # Brief miss (< threshold) must not stop the session.
        now[0] += INNER_CITY_ABSENCE_STOP_SECONDS - 2.0
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=None, source="capture"))
        assert tracker.session_engine.is_paused is False

        # Sustained absence (>= threshold) stops & saves the session for Outpost.
        now[0] += 3.0
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=None, source="capture"))
        now[0] += INNER_CITY_ABSENCE_STOP_SECONDS
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=None, source="capture"))
        assert tracker.session_engine.is_paused is True
        assert tracker.overlay.kpi_texts()["status"] == "PAUSED (INVENTORY)"

        now[0] += 3.0
        xp_inv = XpReading(level=207, current_xp=13_010_000, target_xp=15_000_000, percent=86.7, precision_step=1000)
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp_inv, source="capture"))
        assert tracker._active_session_id == first_sid
        assert tracker.session_engine.is_paused is False

        from df_tracker.core.models import OutpostSidebarReading
        now[0] += 5.0
        tracker.handle_capture_event(
            CaptureEvent(
                timestamp=now[0],
                outpost=OutpostSidebarReading(level=207, current_xp=13_010_000, target_xp=15_000_000, percent=86.7, cash=1000),
                source="capture",
            )
        )
        assert tracker.session_engine.is_paused is True
        assert tracker.overlay.kpi_texts()["status"] == "OUTPOST (STOPPED)"

        # Returning to Inner City starts a brand-new session.
        now[0] += 5.0
        xp2 = XpReading(level=207, current_xp=13_050_000, target_xp=15_000_000, percent=87.0, precision_step=1000)
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp2, source="capture"))
        assert tracker._active_session_id != first_sid
        assert tracker.session_engine.is_paused is False
        assert tracker.db.get_session(first_sid) is not None

        # Disabling the setting keeps the same session across Outpost absence.
        sid_kept = tracker._active_session_id
        tracker.set_auto_session_inner_city(False)
        now[0] += INNER_CITY_ABSENCE_STOP_SECONDS + 10.0
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=None, source="capture"))
        now[0] += 5.0
        tracker.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp2, source="capture"))
        assert tracker._active_session_id == sid_kept
    finally:
        tracker.shutdown()


def test_modal_detector_separates_loot_modal_from_player_nameplates() -> None:
    import numpy as np

    from df_tracker.capture.ocr_engine import _looks_like_loot_modal

    modal = np.full((32, 96), 30, dtype=np.uint8)
    modal[2:8, 30:66] = 240
    modal[22:28, 30:66] = 230
    assert _looks_like_loot_modal(modal) is True

    bright_terrain = np.full((32, 96), 140, dtype=np.uint8)
    assert _looks_like_loot_modal(bright_terrain) is False

    dark_with_bottom_nameplate = np.full((32, 96), 30, dtype=np.uint8)
    dark_with_bottom_nameplate[24:29, 30:66] = 235
    assert _looks_like_loot_modal(dark_with_bottom_nameplate) is False

    empty_dark = np.full((32, 96), 25, dtype=np.uint8)
    assert _looks_like_loot_modal(empty_dark) is False


def test_capture_worker_4_of_4_fast_loot_burst_with_fade_and_noise() -> None:
    import time
    from PIL import Image, ImageDraw

    from df_tracker.capture.ocr_engine import CaptureWorker, OcrResult
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.capture.win32_window import WindowInfo, WindowRect
    from df_tracker.core.models import LootKind, LootReading

    def make_modal(marker_r: int) -> Image.Image:
        img = Image.new("RGB", (96, 64), (marker_r, 20, 20))
        d = ImageDraw.Draw(img)
        d.rectangle((24, 4, 72, 16), fill=(245, 245, 245))
        d.rectangle((24, 44, 72, 56), fill=(245, 245, 245))
        return img

    terrain = Image.new("RGB", (96, 64), (150, 150, 150))
    noise = Image.new("RGB", (96, 64), (35, 35, 35))
    ImageDraw.Draw(noise).rectangle((24, 48, 72, 58), fill=(230, 230, 230))

    items = {
        11: ("XM25", 1),
        12: ("Criss Victor", 1),
        13: ("12 Gauge Shells", 211),
        14: ("9mm Rifle Ammo", 335),
    }

    class _FakeWin:
        def find_game_window(self):
            r = WindowRect(0, 0, 800, 600)
            return WindowInfo(1, "Dead Frontier", "DeadFrontier.exe", 10, r, r, True, True)

        def create_key_poller(self, key, require_foreground=False):
            class _P:
                _was_down = False

                def poll(self, is_target_foreground=False):
                    return False

            return _P()

    t0 = time.monotonic()

    class _BurstGrabber:
        def grab_region(self, _rect, _region):
            e = time.monotonic() - t0
            if 0.05 <= e < 0.30:
                return make_modal(11)
            if 0.30 <= e < 0.50:
                return noise
            if 0.50 <= e < 0.75:
                return make_modal(12)
            if 0.75 <= e < 0.95:
                return terrain
            if 0.95 <= e < 1.20:
                return make_modal(13)
            if 1.20 <= e < 1.40:
                return noise
            if 1.40 <= e < 1.65:
                return make_modal(14)
            return terrain

        def close(self):
            pass

    class _FakeOcr:
        def read_xp(self, _img):
            return None, OcrResult("", 0.0)

        def read_cash(self, _img):
            return None, OcrResult("", 0.0)

        def read_loot(self, img):
            r = img.getpixel((0, 0))[0]
            if r in items:
                name, qty = items[r]
                return (
                    LootReading(kind=LootKind.ITEM, item_name=name, quantity=qty),
                    OcrResult(f"ITEM FOUND\n{name}\nYES [E]", 0.95),
                )
            return (
                LootReading(kind=LootKind.ITEM, item_name="GILIGANS SECRONOM SYNDICATE", quantity=1),
                OcrResult("GILIGANS\nSECRONOM SYNDICATE", 0.90),
            )

    captured: list[str] = []
    worker = CaptureWorker(
        window_helper=_FakeWin(),
        grabber=_BurstGrabber(),
        ocr_engine=_FakeOcr(),
        regions={"loot": NormalizedRegion(0.25, 0.25, 0.5, 0.5)},
        poll_interval_seconds=2.0,
        on_event=lambda ev: captured.append(ev.loot.item_name) if ev.loot is not None else None,
    )
    worker.start()
    try:
        deadline = time.monotonic() + 3.0
        while len(captured) < 4 and time.monotonic() < deadline:
            time.sleep(0.03)
        assert captured == ["XM25", "Criss Victor", "12 Gauge Shells", "9mm Rifle Ammo"]
    finally:
        worker.stop()


def test_mastercrafted_and_godcrafted_parse_cleanly_with_tier_multipliers() -> None:
    from df_tracker.core.models import CatalogItem, CatalogMatch, LootKind, LootReading
    from df_tracker.core.ocr_parser import (
        is_mastercrafted_loot,
        mastercraft_scrap_multiplier,
        parse_loot_popup,
    )
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog

    # Weapon tiers: 1-12 -> 2.0x, 13-23 -> 2.5x, 24 -> 3.0x
    assert mastercraft_scrap_multiplier("0/0/7 MASTERCRAFTED AA-12", "weapon_shotgun") == 2.0
    assert mastercraft_scrap_multiplier("4/4/4 MASTERCRAFTED AA-12", "weapon_shotgun") == 2.0
    assert mastercraft_scrap_multiplier("5/4/4 MASTERCRAFTED AA-12", "weapon_shotgun") == 2.5
    assert mastercraft_scrap_multiplier("7/8/8 MASTERCRAFTED AA-12", "weapon_shotgun") == 2.5
    assert mastercraft_scrap_multiplier("8/8/8 MASTERCRAFTED AA-12", "weapon_shotgun") == 3.0
    assert mastercraft_scrap_multiplier("GODCRAFTED AA-12", "weapon_shotgun") == 3.0
    assert mastercraft_scrap_multiplier("MASTERCRAFTED AA-12", "weapon_shotgun") == 2.0

    # Armour tiers: 1-24 -> 2.0x, 25-47 -> 2.5x, 48 -> 3.0x
    assert mastercraft_scrap_multiplier("12/12 MASTERCRAFTED EXTERMINATOR REACTIVE", "armour") == 2.0
    assert mastercraft_scrap_multiplier("12/13 MASTERCRAFTED EXTERMINATOR REACTIVE", "armour") == 2.5
    assert mastercraft_scrap_multiplier("23/24 MASTERCRAFTED EXTERMINATOR REACTIVE", "armour") == 2.5
    assert mastercraft_scrap_multiplier("24/24 GODCRAFTED EXTERMINATOR REACTIVE", "armour") == 3.0
    assert mastercraft_scrap_multiplier("24/24 EXTERMINATOR REACTIVE", "armour") == 3.0

    # Backpack tiers: +1 -> 2.0x, +2 -> 2.5x, +3 -> 3.0x
    assert mastercraft_scrap_multiplier("+1 MASTERCRAFTED LARGE BACKPACK", "backpack") == 2.0
    assert mastercraft_scrap_multiplier("+2 MASTERCRAFTED LARGE BACKPACK", "backpack") == 2.5
    assert mastercraft_scrap_multiplier("+3 GODCRAFTED LARGE BACKPACK", "backpack") == 3.0
    r_bp = parse_loot_popup("+2 MASTERCRAFTED LARGE BACKPACK")
    assert r_bp is not None
    assert r_bp.item_name == "LARGE BACKPACK"

    # Non-MC items and unrelated fractions stay 1.0x
    assert mastercraft_scrap_multiplier("AA-12", "weapon_shotgun") == 1.0
    assert mastercraft_scrap_multiplier("1/2 BANDAGE", "medical") == 1.0
    assert mastercraft_scrap_multiplier("1/2 ITEM", "") == 1.0
    assert is_mastercrafted_loot("1/2 BANDAGE") is False

    raw_mc = (
        "ITEM FOUND\n0/0/7 MASTERCRAFTED AA-12\nIAAZ\n"
        "Will You taKe It?\nYES [E]\n[1] ON\n28 INVENTORY SLOTS FREE"
    )
    r_mc = parse_loot_popup(raw_mc)
    assert r_mc is not None
    assert r_mc.item_name == "AA-12"
    assert r_mc.quantity == 1
    assert is_mastercrafted_loot(raw_mc) is True

    raw_gc = "(GREY) 24/24 GODCRAFTED EXTERMINATOR REACTIVE"
    r_gc = parse_loot_popup(raw_gc)
    assert r_gc is not None
    assert r_gc.item_name == "EXTERMINATOR REACTIVE"
    assert is_mastercrafted_loot(raw_gc) is True

    catalog = ItemCatalog()
    base_aa12 = catalog.get_item("AA-12")
    assert base_aa12 is not None and base_aa12.scrap_value > 0
    engine = ValuationEngine(catalog=catalog)
    entry = engine.add_loot_reading(r_mc)
    assert entry.item_name == "AA-12"
    assert entry.scrap_value == base_aa12.scrap_value * 2

    r_mc_mid = parse_loot_popup("ITEM FOUND\n5/4/4 MASTERCRAFTED AA-12\nYES [E]")
    assert r_mc_mid is not None
    entry_mid = engine.add_loot_reading(r_mc_mid)
    assert entry_mid.scrap_value == int(round(base_aa12.scrap_value * 2.5))

    r_mc_gc = parse_loot_popup("ITEM FOUND\n8/8/8 MASTERCRAFTED AA-12\nYES [E]")
    assert r_mc_gc is not None
    entry_gc = engine.add_loot_reading(r_mc_gc)
    assert entry_gc.scrap_value == base_aa12.scrap_value * 3

    # Verify odd base scrap rounds cleanly with 2.5x multiplier.
    class _OddCatalog:
        def match(self, raw_text: str):
            item = CatalogItem(
                name="Test Blade",
                normalized_name="test blade",
                category="weapon_melee",
                scrap_value=101,
            )
            return CatalogMatch(item=item, match_type="exact", confidence=1.0)

        def get_item(self, name: str):
            return CatalogItem(
                name="Test Blade",
                normalized_name="test blade",
                category="weapon_melee",
                scrap_value=101,
            )

        def learn_alias(self, raw_text: str, canonical_name: str, timestamp=None) -> str:
            return canonical_name

    odd_engine = ValuationEngine(catalog=_OddCatalog())
    odd_entry = odd_engine.add_loot_reading(
        LootReading(
            kind=LootKind.ITEM,
            item_name="Test Blade",
            quantity=1,
            cash_amount=0,
            raw_text="6/6/1 MASTERCRAFTED Test Blade",
        )
    )
    assert odd_entry.scrap_value == int(round(101 * 2.5))


def test_perf_monitor_tracks_latencies_and_spikes() -> None:
    from df_tracker.core.perf_monitor import PerfMonitor

    pm = PerfMonitor(ui_spike_ms=50.0, ocr_spike_ms=800.0)
    assert pm.record_ui_ms(2.5) is False
    assert pm.record_ocr_ms(120.0) is False
    assert pm.snapshot().spike_count == 0

    assert pm.record_ui_ms(65.0) is True
    assert pm.record_ocr_ms(950.0) is True
    snap = pm.snapshot()
    assert snap.spike_count == 2
    assert snap.max_ui_ms == 65.0
    assert snap.max_ocr_ms == 950.0
    text = pm.format_compact()
    assert "Spikes: 2" in text
    assert "OCR: 950ms" in text


def test_parse_loot_popup_rejects_spaceless_will_you_take_them() -> None:
    from df_tracker.core.ocr_parser import parse_loot_popup

    assert parse_loot_popup("ITEM FOUND\nWILL YOUTAKETHEM?\nYES [E]\nNO [T]") is None


def test_overlay_idle_feedback_restores_previous_verdict() -> None:
    from df_tracker.core.models import ValuatedLootItem, ValuationAction
    from df_tracker.ui.overlay import MiniHudOverlay

    _ensure_qapp()
    overlay = MiniHudOverlay()
    try:
        entry = ValuatedLootItem(
            timestamp=100.0,
            item_name="AA-12",
            quantity=1,
            scrap_value=20_000,
            market_value=50_000,
            best_value=50_000,
            best_action=ValuationAction.SELL,
        )
        overlay.set_current_loot(entry, min_take_value=10_000)
        original_verdict = overlay._loot_verdict_label.text()
        assert "TAKE" in original_verdict

        overlay.set_loot_feedback("scanning", "Scanning loot...")
        assert overlay._loot_verdict_label.text() == "Scanning loot..."

        overlay.set_loot_feedback("idle", "")
        assert overlay._loot_verdict_label.text() == original_verdict
    finally:
        overlay.close()


def test_read_outpost_sidebar_uses_native_scale_on_large_crop() -> None:
    from PIL import Image
    from df_tracker.capture.ocr_engine import OcrResult, RapidOcrEngine

    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _img: ([], None)),
        enable_preprocessing=True,
    )
    captured_sizes: list[tuple[int, int]] = []

    def _fake_run(prepared, joiner="\n"):
        captured_sizes.append(prepared.size)
        return OcrResult(text="Level 179\nXP 100/200", confidence=0.95, lines=())

    engine._run_ocr_on_prepared = _fake_run
    img = Image.new("RGB", (410, 415), (20, 20, 20))
    engine.read_outpost_sidebar(img)
    assert captured_sizes == [(240, 243)]


def test_loot_queue_emits_idle_on_unparsed_auto_crop_and_verdict_when_paused(
    tmp_path: Path,
) -> None:
    from PIL import Image
    from df_tracker.app import DFTrackerApp
    from df_tracker.capture.ocr_engine import CaptureEvent, CaptureWorker, OcrResult
    from df_tracker.core.models import LootKind, LootReading

    statuses: list[tuple[str, str]] = []

    class _EmptyOcr:
        def read_loot(self, _img):
            return None, OcrResult(text="noise text", confidence=0.1, lines=())

    ctrl = CaptureWorker(
        ocr_engine=_EmptyOcr(),
        on_loot_status=lambda s, m: statuses.append((s, m)),
    )
    img = Image.new("RGB", (300, 260), (10, 10, 10))
    ctrl._enqueue_loot_crop(10.0, img, manual_trigger=False, require_anchor=True)
    ctrl._loot_queue.put_nowait(None)
    ctrl._process_loot_queue()
    assert statuses == [("scanning", "Scanning loot..."), ("idle", "")]

    _ensure_qapp()
    app = DFTrackerApp(db_path=tmp_path / "paused.db", enable_network=False)
    try:
        app.start_new_session()
        app.session_engine.pause(timestamp=100.0)
        assert app.session_engine.is_paused is True
        before_entries = len(app.valuation_engine.entries_view)
        app.handle_capture_event(
            CaptureEvent(
                timestamp=101.0,
                loot=LootReading(
                    kind=LootKind.ITEM,
                    item_name="AA-12",
                    quantity=1,
                    cash_amount=0,
                    raw_text="ITEM FOUND\nAA-12",
                ),
                source="loot_async",
            )
        )
        assert len(app.valuation_engine.entries_view) == before_entries
        assert "Scanning" not in app.overlay._loot_verdict_label.text()
    finally:
        app.shutdown()


def test_looks_like_loot_modal_accepts_tight_crop_with_colored_item_text() -> None:
    import numpy as np
    from df_tracker.capture.ocr_engine import _looks_like_loot_modal

    gray = np.full((98, 398), 22, dtype=np.uint8)
    gray[10:25, 130:260] = 235
    gray[62:76, 120:270] = 155
    assert _looks_like_loot_modal(gray) is True


def test_read_loot_uses_native_scale_on_tight_crop_and_short_circuits_searching() -> None:
    from PIL import Image
    from df_tracker.capture.ocr_engine import OcrResult, RapidOcrEngine

    calls: list[tuple[int, int]] = []
    engine = RapidOcrEngine(
        engine_factory=lambda: (lambda _img: ([], None)),
        enable_preprocessing=True,
    )

    def _fake_run(prepared, joiner="\n"):
        calls.append(prepared.size)
        return OcrResult(text="SEARCHING...", confidence=0.95, lines=())

    engine._run_ocr_on_prepared = _fake_run
    reading, res = engine.read_loot(Image.new("RGB", (398, 98), (20, 20, 20)))
    assert reading is None
    assert res.text == "SEARCHING..."
    assert calls == [(414, 114)]


def test_to_hud_text_mask_ignores_background_changes() -> None:
    from PIL import Image, ImageDraw
    from df_tracker.capture.ocr_engine import frame_diff_score, to_hud_text_mask

    img1 = Image.new("RGB", (120, 32), (10, 10, 10))
    ImageDraw.Draw(img1).rectangle([20, 8, 80, 22], fill=(240, 240, 240))
    img2 = Image.new("RGB", (120, 32), (95, 70, 50))
    ImageDraw.Draw(img2).rectangle([20, 8, 80, 22], fill=(240, 240, 240))
    assert frame_diff_score(to_hud_text_mask(img1), to_hud_text_mask(img2)) == 0.0


def test_watch_loot_loop_retriggers_when_searching_morphs_to_item_found() -> None:
    import threading
    import time
    from PIL import Image, ImageDraw
    from df_tracker.capture.ocr_engine import CaptureWorker
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.capture.win32_window import WindowRect

    searching = Image.new("RGB", (398, 98), (20, 20, 20))
    ImageDraw.Draw(searching).rectangle([120, 8, 280, 24], fill=(240, 240, 240))
    ImageDraw.Draw(searching).rectangle([150, 62, 240, 76], fill=(160, 160, 160))

    found = Image.new("RGB", (398, 98), (20, 20, 20))
    ImageDraw.Draw(found).rectangle([120, 8, 280, 24], fill=(240, 240, 240))
    ImageDraw.Draw(found).rectangle([60, 56, 338, 82], fill=(235, 235, 235))

    now_val = [10.0]
    current_img = [searching]
    enqueued: list[float] = []

    class _FakeGrabber:
        def grab_region(self, _rect, _reg):
            return current_img[0]

    worker = CaptureWorker(
        grabber=_FakeGrabber(),
        ocr_engine=object(),
        regions={"loot": NormalizedRegion(0.4, 0.35, 0.2, 0.09)},
        clock=lambda: now_val[0],
    )
    worker._last_window_rect = WindowRect(0, 0, 1920, 1080)
    worker._window_is_foreground = True
    worker._enqueue_loot_crop = lambda ts, _crop, **_kw: enqueued.append(ts)

    t = threading.Thread(target=worker._watch_loot_loop, daemon=True)
    t.start()
    worker._loot_watch_wake.set()
    time.sleep(0.05)
    assert len(enqueued) == 1

    now_val[0] = 10.6
    current_img[0] = found
    worker._loot_watch_wake.set()
    time.sleep(0.08)
    worker._stop_event.set()
    worker._loot_watch_wake.set()
    t.join(timeout=1.0)
    assert len(enqueued) == 2


def test_df_items_includes_all_clothing_categories_with_scrap_values() -> None:
    import json
    from pathlib import Path

    data = json.loads(Path("df_tracker/data/df_items.json").read_text(encoding="utf-8"))
    items = data["items"] if isinstance(data, dict) else data
    assert len(items) == data["item_count"]

    by_cat: dict[str, list[dict]] = {}
    for entry in items:
        by_cat.setdefault(entry.get("category", ""), []).append(entry)

    assert len(by_cat.get("clothing_basic", [])) >= 30
    assert len(by_cat.get("clothing_coat", [])) >= 30
    assert len(by_cat.get("clothing_headwear", [])) >= 120
    assert all(e["scrap_value"] > 0 for e in by_cat["clothing_basic"])
    assert all(e["scrap_value"] > 0 for e in by_cat["clothing_coat"])
    assert all(not e.get("dismantle_yields") for e in by_cat["clothing_basic"])
    assert all(not e.get("dismantle_yields") for e in by_cat["clothing_coat"])

    names = {e["name"] for e in items}
    for expected in ("Shirt", "Jacket", "Fur Coat", "Bandana"):
        assert expected in names


def test_snapshot_builder_polls_all_clothing_categories_on_low_volatility_tier() -> None:
    import json
    from pathlib import Path
    from scripts.build_price_snapshot import (
        ALWAYS_POLL_CATEGORIES,
        LOW_VOLATILITY_INTERVAL_SECONDS,
        _build_catalog_lookup,
        _category_refresh_interval,
    )

    data = json.loads(Path("df_tracker/data/df_items.json").read_text(encoding="utf-8"))
    items = data["items"] if isinstance(data, dict) else data
    _, categories = _build_catalog_lookup(items)

    for cat in ("clothing_basic", "clothing_coat", "clothing_headwear"):
        assert cat in ALWAYS_POLL_CATEGORIES
        assert cat in categories
        assert _category_refresh_interval(cat) == LOW_VOLATILITY_INTERVAL_SECONDS


def test_item_catalog_matches_clothing_color_prefixes_only_for_clothing() -> None:
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog()
    for raw, expected in (
        ("Jacket", "Jacket"),
        ("Shirt", "Shirt"),
        ("Bandana", "Bandana"),
        ("Black Jacket", "Jacket"),
        ("Dark Green Fur Coat", "Fur Coat"),
        ("BLACKJACKET", "Jacket"),
        ("REDSHIRT", "Shirt"),
    ):
        match = catalog.match(raw)
        assert match is not None, raw
        assert match.item.name == expected
        assert match.match_type == "exact"
        assert match.confidence == 1.0

    non_clothing = catalog.match("Black Medkit")
    assert non_clothing is None or non_clothing.item.name != "Medkit"


def test_clothing_valuation_and_loot_verdict_threshold() -> None:
    from df_tracker.core.models import LootKind, LootReading
    from df_tracker.core.valuation import ValuationEngine, evaluate_loot_verdict
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog()
    prices: dict[str, int] = {"Fur Coat": 25000}
    engine = ValuationEngine(catalog=catalog, price_lookup=lambda name: prices.get(name))

    jacket_entry = engine.valuate_reading(
        LootReading(kind=LootKind.ITEM, item_name="Black Jacket", quantity=1),
        timestamp=100.0,
    )
    assert jacket_entry.item_name == "Jacket"
    assert jacket_entry.scrap_value == 275
    label, state = evaluate_loot_verdict(
        jacket_entry.best_value, jacket_entry.best_action, min_take_value=10_000
    )
    assert state == "skip"
    assert label == "SKIP (< $10K)"

    coat_entry = engine.valuate_reading(
        LootReading(kind=LootKind.ITEM, item_name="Dark Green Fur Coat", quantity=1),
        timestamp=101.0,
    )
    assert coat_entry.item_name == "Fur Coat"
    assert coat_entry.best_value == 25000
    label, state = evaluate_loot_verdict(
        coat_entry.best_value, coat_entry.best_action, min_take_value=10_000
    )
    assert state == "take"
    assert "TAKE (SELL" in label

    scrap_engine = ValuationEngine(catalog=catalog, price_lookup=lambda _name: None)
    scrap_entry = scrap_engine.valuate_reading(
        LootReading(kind=LootKind.ITEM, item_name="Bandana", quantity=1),
        timestamp=102.0,
    )
    label, state = evaluate_loot_verdict(
        scrap_entry.best_value, scrap_entry.best_action, min_take_value=5_000
    )
    assert state == "take"
    assert "TAKE (SCRAP" in label


def test_refresh_market_browser_uses_exact_lookup_without_fuzzy_match(monkeypatch) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.core.models import PriceCacheRecord

    _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        tracker.db.upsert_price_cache(
            PriceCacheRecord(
                item_name="9mm Rifle Bullets",
                trade_zone="Outpost Zone",
                market_price=12,
                min_price=12,
                avg_price=18,
                sample_count=10,
                updated_at=1000.0,
            )
        )
        tracker.db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Unknown Seasonal Event Item 2026",
                trade_zone="Outpost Zone",
                market_price=50000,
                min_price=50000,
                avg_price=60000,
                sample_count=2,
                updated_at=1000.0,
            )
        )

        match_calls: list[str] = []
        orig_match = tracker.catalog.match

        def _spy_match(raw_text: str):
            match_calls.append(raw_text)
            return orig_match(raw_text)

        monkeypatch.setattr(tracker.catalog, "match", _spy_match)
        tracker._refresh_market_browser()
        assert match_calls == []
        assert tracker.catalog.get_item("9mm Rifle Bullets") is not None
    finally:
        tracker.shutdown()


def test_preprocess_loot_crop_preserves_blue_mastercrafted_text() -> None:
    import numpy as np
    from PIL import Image, ImageDraw
    from df_tracker.capture.screen_grabber import preprocess_loot_crop
    from df_tracker.core.models import LootKind, LootReading, ValuationAction
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.item_catalog import ItemCatalog

    img = Image.new("RGB", (200, 60), (18, 18, 18))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 20, 140, 40), fill=(25, 120, 240))
    prepped = preprocess_loot_crop(img, scale=1, pad=8)
    arr = np.asarray(prepped, dtype=np.uint8)
    assert int(arr[30, 80, 0]) >= 230
    assert int(arr[0, 0, 0]) == 0

    cat = ItemCatalog()
    val = ValuationEngine(catalog=cat)
    entry = val.add_loot_reading(
        LootReading(
            kind=LootKind.ITEM,
            item_name="IMMOLATORAD",
            quantity=1,
            cash_amount=0,
            raw_text="ITEMFOUND\n6/0/8MASTERCRAFTEDIMMOLATORAD",
        ),
        timestamp=1_798_818_047.0,
    )
    assert entry.item_name == "Immolator AD"
    assert entry.best_action == ValuationAction.SCRAP
    assert entry.scrap_value == 144_125


def test_manual_loot_trigger_emits_unknown_item_when_ocr_text_unparsed(
    tmp_path: Path,
) -> None:
    from PIL import Image
    from df_tracker.capture.ocr_engine import CaptureEvent, CaptureWorker, OcrResult

    events: list[CaptureEvent] = []

    class _PartialOcr:
        def read_loot(self, _img):
            return None, OcrResult(text="ITEM FOUND", confidence=0.9, lines=())

    ctrl = CaptureWorker(
        ocr_engine=_PartialOcr(),
        on_event=events.append,
        save_crop_thumbnails=True,
        crop_dir=tmp_path / "crops",
    )
    img = Image.new("RGB", (300, 260), (10, 10, 10))
    ctrl._enqueue_loot_crop(10.0, img, manual_trigger=True, require_anchor=False)
    ctrl._loot_queue.put_nowait(None)
    ctrl._process_loot_queue()
    assert len(events) == 1
    assert events[0].loot is not None
    assert events[0].loot.item_name == "Unknown Item"
    assert events[0].loot.raw_text == "ITEM FOUND"
    assert events[0].loot_crop_path != ""


def test_history_refresh_avoids_quadratic_resize_and_stays_fast() -> None:
    import os
    import time
    from PySide6.QtWidgets import QApplication, QHeaderView
    from df_tracker.core.models import LootEventRecord, LootKind, SessionRecord
    from df_tracker.ui.dashboard import DashboardWindow

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    dash = DashboardWindow()
    dash.show()

    sessions_header = dash.history_table.horizontalHeader()
    for col in range(dash.history_table.columnCount()):
        assert sessions_header.sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents

    loot_header = dash.history_loot_table.horizontalHeader()
    for col in range(dash.history_loot_table.columnCount()):
        assert loot_header.sectionResizeMode(col) != QHeaderView.ResizeMode.ResizeToContents

    sessions = [
        SessionRecord(
            id=i + 1,
            started_at=1_798_000_000.0 + i * 600.0,
            ended_at=1_798_000_300.0 + i * 600.0,
            active_seconds=300.0,
            tag="Grind" if i % 2 == 0 else "Loot",
            start_level=100,
            end_level=101,
            net_xp=50_000 + i * 100,
            session_xp_per_hour=600_000.0,
            cash_gained=10_000 + i,
            loot_scrap_total=25_000,
            loot_market_total=40_000,
            deaths=0,
        )
        for i in range(200)
    ]
    loot_events = [
        LootEventRecord(
            id=i + 1,
            session_id=1,
            timestamp=1_798_000_000.0 + i,
            kind=LootKind.ITEM.value,
            item_name=f"Test Item {i}",
            quantity=1,
            scrap_value=1_000 + i,
            market_value=2_000 + i,
            best_action="SELL",
        )
        for i in range(200)
    ]

    t0 = time.perf_counter()
    dash.update_history_sessions(sessions, available_tags=["Grind", "Loot"])
    dash.update_history_detail(sessions[0], [], loot_events)
    app.processEvents()
    elapsed = time.perf_counter() - t0

    assert dash.history_table.rowCount() == 200
    assert dash.history_loot_table.rowCount() == 200
    assert elapsed < 1.0
    dash.close()
