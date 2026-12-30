from __future__ import annotations

from pathlib import Path
from PIL import Image
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_dashboard_has_six_tabs_and_updates_live_loot_timers_history_calibrate_and_settings(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from df_tracker.core.models import (
        LootEventRecord,
        SampleRecord,
        SessionRecord,
        SessionSnapshot,
        SessionValuationSummary,
        TimerRecord,
        TimerState,
        ValuatedLootItem,
        ValuationAction,
    )
    from df_tracker.ui.dashboard import DASHBOARD_TAB_NAMES, DashboardWindow, LootCorrectionDialog
    from df_tracker.ui.themes import THEME_ORDER

    crop_file = tmp_path / "loot_crop.jpg"
    Image.new("RGB", (180, 40), (20, 14, 12)).save(crop_file, format="JPEG")

    dash = DashboardWindow()
    try:
        dash.resize(1120, 760)
        assert dash.tabs.count() == 7
        tab_titles = [dash.tabs.tabText(i) for i in range(dash.tabs.count())]
        assert tuple(tab_titles) == DASHBOARD_TAB_NAMES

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
            rolling_xp_per_hour=1_850_000.0,
            base_xp_per_hour=1_133_333.0,
            rolling_base_xp_per_hour=1_233_333.0,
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
            item_count=2,
            cash_drop_count=0,
            unknown_count=0,
        )
        dash.update_live_snapshot(snapshot, valuation=valuation)
        assert "1.70M" in dash.kpi_value_labels["xp_per_hour"].text()
        assert "1.85M" in dash.kpi_value_labels["rolling_xp_per_hour"].text()
        assert "1.13M" in dash.kpi_value_labels["base_xp_per_hour"].text()
        assert "53m" in dash.kpi_value_labels["eta"].text()
        assert "$88.0K" in dash.kpi_value_labels["total_money_per_hour"].text()
        assert "12,000" in dash.kpi_value_labels["cash_gained"].text()
        assert "15,000" in dash.kpi_value_labels["scrap_total"].text()
        assert "30,000" in dash.kpi_value_labels["market_total"].text()
        assert "850,000" in dash.kpi_value_labels["net_xp"].text()
        assert "1" in dash.kpi_value_labels["deaths"].text()

        loot_entries = [
            ValuatedLootItem(
                timestamp=1010.0,
                item_name="5.56mm Rifle Ammo",
                raw_ocr_text="You found 40 x 5.56mm Rifle Ammo",
                parsed_item_text="5.56mm Rifle Ammo",
                quantity=40,
                scrap_unit_value=40,
                scrap_value=1_600,
                market_unit_price=120,
                market_value=4_800,
                best_value=4_800,
                best_action=ValuationAction.SELL,
                crop_path=str(crop_file),
            ),
            ValuatedLootItem(
                timestamp=1020.0,
                item_name="Kevlar Vest",
                raw_ocr_text="You found Kevlar Vest",
                parsed_item_text="Kevlar Vest",
                quantity=1,
                scrap_unit_value=4_000,
                scrap_value=4_000,
                market_unit_price=2_500,
                market_value=2_500,
                best_value=4_000,
                best_action=ValuationAction.SCRAP,
                crop_path="",
            ),
        ]
        dash.set_catalog_item_names(["5.56mm Rifle Ammo", "Kevlar Vest", "Medkit"])
        dash.update_loot_entries(loot_entries, valuation)
        assert dash.loot_table.rowCount() == 2
        assert dash.loot_table.item(0, 2).text() == "5.56mm Rifle Ammo"
        assert "SELL" in dash.loot_table.cellWidget(0, 6).text()
        assert "SCRAP" in dash.loot_table.cellWidget(1, 6).text()

        dialog = LootCorrectionDialog(
            loot_entries[0],
            catalog_names=["5.56mm Rifle Ammo", "Kevlar Vest", "Medkit"],
            parent=dash,
        )
        assert dialog.remember_alias_checkbox.isChecked() is True
        dialog.item_combo.setCurrentText("Medkit")
        dialog.quantity_spin.setValue(3)
        assert dialog.selected_item_name() == "Medkit"
        assert dialog.selected_quantity() == 3
        dialog.close()
        dialog.deleteLater()

        timer_rec = TimerRecord(
            id=1,
            name="1h Exp Boost",
            category="boost",
            duration_seconds=3600.0,
            started_at=1000.0,
            expires_at=4600.0,
        )
        dash.update_timers(
            [TimerState(timer=timer_rec, remaining_seconds=1200.0, is_expired=False)]
        )
        assert dash.timers_table.rowCount() == 1
        assert "1h Exp Boost" in dash.timers_table.item(0, 0).text()

        saved_session = SessionRecord(
            id=7,
            started_at=1000.0,
            ended_at=2800.0,
            active_seconds=1800.0,
            tag="SEZ Grind",
            start_level=179,
            end_level=179,
            xp_gained=900_000,
            net_xp=850_000,
            deaths=1,
            session_xp_per_hour=1_700_000.0,
            cash_gained=12_000,
            loot_scrap_total=15_000,
            loot_market_total=30_000,
        )
        dash.update_history_sessions([saved_session], available_tags=["SEZ Grind"])
        assert dash.history_table.rowCount() == 1
        assert dash.selected_history_session_id() == 7

        dash.update_history_detail(
            saved_session,
            [
                SampleRecord(
                    session_id=7,
                    timestamp=1600.0,
                    active_seconds=600.0,
                    session_xp_per_hour=1_500_000.0,
                    session_cash_per_hour=20_000.0,
                )
            ],
            [
                LootEventRecord(
                    id=1,
                    session_id=7,
                    timestamp=1610.0,
                    item_name="Medkit",
                    quantity=2,
                    scrap_value=800,
                    market_value=5_000,
                    best_action="SELL",
                )
            ],
        )
        assert len(dash.history_chart.points) == 1
        assert dash.history_loot_table.rowCount() == 1

        dash.append_ocr_debug("XP: Lv. 179: 5,117K / 7,000K (73%)")
        assert "Lv. 179" in dash.ocr_debug_log.toPlainText()
        assert dash.ocr_debug_log.isVisible() is False
        dash.toggle_ocr_log_button.click()
        assert dash.ocr_debug_log.isHidden() is False

        theme_signals: list[str] = []
        overlay_op_signals: list[float] = []
        dash_op_signals: list[float] = []
        scale_signals: list[float] = []
        dash.theme_selected.connect(theme_signals.append)
        dash.overlay_opacity_changed.connect(overlay_op_signals.append)
        dash.dashboard_opacity_changed.connect(dash_op_signals.append)
        dash.overlay_scale_changed.connect(scale_signals.append)

        for idx, theme_id in enumerate(THEME_ORDER):
            dash.theme_combo.setCurrentIndex(idx)
            dash.set_theme(theme_id)
            assert not dash.grab().isNull()

        dash.overlay_opacity_slider.setValue(55)
        dash.dashboard_opacity_slider.setValue(80)
        dash.overlay_scale_slider.setValue(125)
        assert overlay_op_signals[-1] == pytest.approx(0.55)
        assert dash_op_signals[-1] == pytest.approx(0.80)
        assert scale_signals[-1] == pytest.approx(1.25)

        minimized_events: list[bool] = []
        dash.minimized_to_tray.connect(lambda: minimized_events.append(True))
        dash.show()
        dash.close()
        assert minimized_events == [True]
        assert dash.isVisible() is False
    finally:
        dash.set_force_quit(True)
        dash.close()
        dash.deleteLater()
        qapp.processEvents()


def test_app_settings_live_update_persist_to_sqlite_and_restore_on_relaunch(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.ui.themes import THEME_ORDER

    db_path = tmp_path / "settings_test.db"
    app1 = DFTrackerApp(db_path=db_path, enable_network=False, auto_start_worker=False)
    try:
        for idx, theme_id in enumerate(THEME_ORDER):
            app1.dashboard.theme_combo.setCurrentIndex(idx)
            assert app1.dashboard.theme_id == theme_id
            assert app1.overlay.theme_id == theme_id

        app1.dashboard.theme_combo.setCurrentIndex(1)
        app1.dashboard.overlay_opacity_slider.setValue(45)
        app1.dashboard.dashboard_opacity_slider.setValue(78)
        app1.dashboard.overlay_scale_slider.setValue(130)
        app1.dashboard.overlay_row_checkboxes["eta"].setChecked(False)
        app1.dashboard.overlay_row_checkboxes["base_xp_rate"].setChecked(False)
        app1.dashboard.auto_hide_checkbox.setChecked(True)
        zone_idx = app1.dashboard.trade_zone_combo.findData("Camp Valcrest")
        assert zone_idx >= 0
        app1.dashboard.trade_zone_combo.setCurrentIndex(zone_idx)
        app1.dashboard.live_market_checkbox.setChecked(False)
        app1.dashboard.poll_interval_spinbox.setValue(1.75)
        app1.dashboard.loot_key_input.setText("E")
        app1.dashboard.loot_key_input.editingFinished.emit()
        app1.dashboard.hotkey_inputs["toggle_overlay"].setText("Ctrl+Shift+O")
        app1.dashboard.apply_hotkeys_button.click()

        assert app1.overlay.theme_id == "modern_obsidian"
        assert app1.overlay.overlay_opacity == pytest.approx(0.45)
        assert app1.dashboard.dashboard_opacity == pytest.approx(0.78)
        assert app1.overlay.overlay_scale == pytest.approx(1.30)
        assert app1.overlay.is_row_visible("eta") is False
        assert app1.overlay.is_row_visible("base_xp_rate") is False
    finally:
        app1.shutdown()
        qapp.processEvents()

    app2 = DFTrackerApp(db_path=db_path, enable_network=False, auto_start_worker=False)
    try:
        assert app2.dashboard.theme_id == "modern_obsidian"
        assert app2.overlay.theme_id == "modern_obsidian"
        assert app2.overlay.overlay_opacity == pytest.approx(0.45)
        assert app2.dashboard.dashboard_opacity == pytest.approx(0.78)
        assert app2.overlay.overlay_scale == pytest.approx(1.30)
        assert app2.overlay.is_row_visible("eta") is False
        assert app2.overlay.is_row_visible("base_xp_rate") is False
        assert app2.dashboard.auto_hide_checkbox.isChecked() is True
        assert app2.dashboard.trade_zone_combo.currentData() == "Camp Valcrest"
        assert app2.dashboard.live_market_checkbox.isChecked() is False
        assert app2.dashboard.poll_interval_spinbox.value() == pytest.approx(1.75)
        assert app2.dashboard.loot_key_input.text() == "E"
        assert app2.dashboard.hotkey_inputs["toggle_overlay"].text() == "Ctrl+Shift+O"
    finally:
        app2.shutdown()
        qapp.processEvents()


def test_app_capture_ticks_loot_correction_alias_learning_timers_history_csv_and_hotkeys(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    import csv

    from df_tracker.capture.ocr_engine import CaptureEvent
    from df_tracker.core.models import CashReading, LootKind, LootReading, TimerPreset, XpReading
    from df_tracker.data.database import LOOT_CSV_HEADERS, SESSION_CSV_HEADERS
    from df_tracker.app import DFTrackerApp

    now = [1_700_000_000.0]
    chimes: list[tuple[int, int]] = []
    db_path = tmp_path / "integration.db"

    app = DFTrackerApp(
        db_path=db_path,
        enable_network=False,
        auto_start_worker=False,
        clock=lambda: now[0],
        beep_fn=lambda f, d: chimes.append((f, d)),
        async_audio=False,
    )
    try:
        app.dashboard.run_tag_input.setText("SEZ Grind")
        app.dashboard.boost_spinbox.setValue(1.5)

        for step in range(4):
            now[0] += 30.0
            loot = (
                LootReading(
                    kind=LootKind.ITEM,
                    item_name="5.56mm Rifle Ammo",
                    quantity=40,
                    raw_text="ITEM FOUND\n5.56mm Rifle Ammo (40)",
                )
                if step == 1
                else None
            )
            app.handle_capture_event(
                CaptureEvent(
                    timestamp=now[0],
                    xp=XpReading(
                        level=207,
                        current_xp=13_057_000 + step * 15_000,
                        target_xp=15_000_000,
                        percent=round(((13_057_000 + step * 15_000) / 15_000_000) * 100.0, 2),
                        precision_step=1_000,
                        raw_text=f"LVL 207: {(13_057_000 + step * 15_000) // 1000:,}K / 15,000K",
                    ),
                    cash=CashReading(
                        amount=10_000 + step * 1_000,
                        raw_text=f"CASH: ${10_000 + step * 1_000:,}",
                    ),
                    loot=loot,
                    source="test",
                )
            )

        assert app.session_engine.snapshot(now[0]).xp_gained > 0
        assert len(app.dashboard.live_chart.points) >= 4
        assert app.dashboard.loot_table.rowCount() >= 1

        now[0] += 10.0
        misread_event = CaptureEvent(
            timestamp=now[0],
            loot=LootReading(
                kind=LootKind.ITEM,
                item_name="Medk1t",
                quantity=2,
                raw_text="You found 2 x Medk1t",
            ),
            source="test",
        )
        app.handle_capture_event(misread_event)
        misread_idx = len(app.valuation_engine.entries) - 1
        scrap_before = app.valuation_engine.summary().scrap_total

        app.apply_loot_correction(
            misread_idx,
            "Medkit",
            quantity=3,
            learn_alias=True,
        )
        corrected_entry = app.valuation_engine.entries[misread_idx]
        assert corrected_entry.item_name == "Medkit"
        assert corrected_entry.quantity == 3
        assert corrected_entry.corrected is True
        assert app.valuation_engine.summary().scrap_total > scrap_before
        assert app.db.get_ocr_alias("medk1t") is not None
        assert app.db.get_ocr_alias("medk1t").canonical_name == "Medkit"

        app.dashboard.preset_buttons[TimerPreset.BOSS_CYCLE.value].click()
        app.dashboard.custom_timer_name_input.setText("Test Drug")
        app.dashboard.custom_timer_minutes_spin.setValue(6)
        app.dashboard.custom_timer_seconds_spin.setValue(0)
        app.dashboard.add_custom_timer_button.click()

        assert app.dashboard.timers_table.rowCount() == 2
        assert "Test Drug" in app.overlay.kpi_texts()["timer"]

        now[0] += 65.0
        app.tick_timers()
        assert len(chimes) >= 1

        chimes_before_mute = len(chimes)
        app.dashboard.mute_audio_checkbox.setChecked(True)
        now[0] += 250.0
        app.tick_timers()
        assert len(chimes) == chimes_before_mute

        saved = app.save_current_session()
        assert saved is not None and saved.id is not None
        assert app.dashboard.history_table.rowCount() >= 1
        assert app.dashboard.selected_history_session_id() == saved.id

        sessions_csv = tmp_path / "sessions.csv"
        loot_csv = tmp_path / "loot.csv"
        app.export_sessions_to_csv(sessions_csv)
        app.export_session_loot_to_csv(saved.id, loot_csv)

        with sessions_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
            assert len(rows) >= 1
            assert set(SESSION_CSV_HEADERS).issubset(rows[0].keys())

        with loot_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            loot_rows = list(csv.DictReader(handle))
            assert len(loot_rows) >= 1
            assert set(LOOT_CSV_HEADERS).issubset(loot_rows[0].keys())

        app.overlay.show()
        app.handle_hotkey_action("toggle_overlay")
        assert app.overlay.isVisible() is False
        app.handle_hotkey_action("toggle_overlay")
        assert app.overlay.isVisible() is True

        app.handle_hotkey_action("toggle_pause")
        assert app.session_engine.snapshot(now[0]).is_paused is True
        app.handle_hotkey_action("toggle_pause")
        assert app.session_engine.snapshot(now[0]).is_paused is False

        was_locked = app.overlay.is_locked
        app.handle_hotkey_action("toggle_lock")
        assert app.overlay.is_locked is (not was_locked)
    finally:
        app.shutdown()
        qapp.processEvents()

    reloaded = DFTrackerApp(
        db_path=db_path,
        enable_network=False,
        auto_start_worker=False,
        clock=lambda: now[0],
    )
    try:
        assert len(reloaded.timer_manager.get_active_states(now=now[0])) >= 1
        assert reloaded.dashboard.history_table.rowCount() >= 1
    finally:
        reloaded.shutdown()
        qapp.processEvents()


def test_run_py_smoke_test_exits_zero_with_summary() -> None:
    import os
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parent.parent
    run_script = repo_root / "run.py"
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"

    proc = subprocess.run(
        [sys.executable, str(run_script), "--smoke-test"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "SMOKE TEST PASSED" in proc.stdout
    assert "tabs=7" in proc.stdout
    assert "themes=4" in proc.stdout


def test_app_calibrate_borderless_helper_and_tray_actions_wire_cleanly(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.capture.win32_window import (
        WS_CAPTION,
        WS_THICKFRAME,
        Win32WindowHelper,
        WindowRect,
    )

    class FakeWin32Backend:
        def __init__(self) -> None:
            self.style = WS_CAPTION | WS_THICKFRAME
            self.ex_style = 0
            self.rect = WindowRect(100, 100, 1380, 820)
            self.monitor = WindowRect(0, 0, 1920, 1080)

        def enum_windows(self) -> list[int]:
            return [4242]

        def is_window(self, hwnd: int) -> bool:
            return hwnd == 4242

        def is_window_visible(self, hwnd: int) -> bool:
            return hwnd == 4242

        def get_window_text(self, hwnd: int) -> str:
            return "Dead Frontier" if hwnd == 4242 else ""

        def get_window_pid(self, hwnd: int) -> int:
            return 9001 if hwnd == 4242 else 0

        def get_process_name(self, pid: int) -> str:
            return "DeadFrontier.exe" if pid == 9001 else ""

        def get_client_rect_screen(self, hwnd: int) -> WindowRect | None:
            return self.rect if hwnd == 4242 else None

        def get_window_rect(self, hwnd: int) -> WindowRect | None:
            return self.rect if hwnd == 4242 else None

        def get_foreground_window(self) -> int:
            return 4242

        def get_window_long(self, hwnd: int, index: int) -> int:
            return self.style if index == -16 else self.ex_style

        def set_window_long(self, hwnd: int, index: int, value: int) -> int:
            if index == -16:
                self.style = value
            else:
                self.ex_style = value
            return value

        def set_window_pos(
            self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
        ) -> bool:
            if width > 0 and height > 0:
                self.rect = WindowRect(x, y, x + width, y + height)
            return True

        def get_monitor_rect_for_window(self, hwnd: int) -> WindowRect | None:
            return self.monitor

        def is_key_down(self, vk_code: int) -> bool:
            return False

    helper = Win32WindowHelper(backend=FakeWin32Backend())
    app = DFTrackerApp(
        db_path=tmp_path / "borderless.db",
        enable_network=False,
        auto_start_worker=False,
        window_helper=helper,
    )
    try:
        app.dashboard.detect_window_button.click()
        assert "Dead Frontier" in app.dashboard.window_status_label.text()

        app.dashboard.borderless_button.click()
        assert helper.is_borderless(4242) is True
        assert "[BORDERLESS]" in app.dashboard.window_status_label.text()

        app.dashboard.restore_borderless_button.click()
        assert helper.is_borderless(4242) is False
        assert "[BORDERLESS]" not in app.dashboard.window_status_label.text()

        app.dashboard.show()
        app.tray.dashboard_action.trigger()
        assert app.dashboard.isVisible() is False
        app.tray.dashboard_action.trigger()
        assert app.dashboard.isVisible() is True
    finally:
        app.shutdown()
        qapp.processEvents()


def test_app_snapshot_status_and_hotkey_actions_and_timer_lifecycle(
    qapp: QApplication, tmp_path: Path
) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.core.models import PriceCacheRecord

    app = DFTrackerApp(
        db_path=tmp_path / "lifecycle.db",
        enable_network=False,
        auto_start_worker=False,
    )
    try:
        app._refresh_snapshot_status()
        assert "0 items" in app.dashboard.snapshot_status_label.text()

        app.db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AA-12",
                trade_zone="Outpost Zone",
                market_price=72000,
                min_price=72000,
                avg_price=75000,
                sample_count=4,
                updated_at=1_700_000_000.0,
            )
        )
        app._refresh_snapshot_status()
        assert "1 items" in app.dashboard.snapshot_status_label.text()

        app.handle_hotkey_action("toggle_pause")
        assert app.session_engine.is_paused is True
        app.handle_hotkey_action("toggle_pause")
        assert app.session_engine.is_paused is False

        initial_locked = app.overlay.is_locked
        app.handle_hotkey_action("toggle_lock")
        assert app.overlay.is_locked is (not initial_locked)
        app.handle_hotkey_action("toggle_lock")
        assert app.overlay.is_locked is initial_locked

        app.handle_hotkey_action("minimize_overlay")
        app.handle_hotkey_action("minimize_overlay")

        app.valuation_engine.add_raw_loot("ITEM FOUND\nBandages\nYES [E]")
        assert len(app.valuation_engine.entries_view) == 1
        app.handle_hotkey_action("loot_pass")
        assert app.valuation_engine.entries_view[0].corrected is True
        app.handle_hotkey_action("loot_fail")
        assert len(app.valuation_engine.entries_view) == 0

        app.start_new_session()
        app.set_trade_zone("Camp Valcrest")
        assert "0 items" in app.dashboard.snapshot_status_label.text()
        app.audio_player.set_muted(True)
        assert app.audio_player.is_muted is True
        app.set_theme("modern_obsidian")
        app.set_overlay_opacity(0.75)
        assert app.overlay.overlay_opacity == pytest.approx(0.75)

        app.log_lag_spike()
        assert len(app.perf_monitor.spikes()) == 1
        assert app.dashboard.perf_spike_table.rowCount() == 1
        assert app.dashboard.perf_spike_table.item(0, 6).text() in {
            "Not DF Companion",
            "App Spike",
        }
        assert not app.dashboard.perf_timeline_chart.grab().isNull()

        app._record_ocr_timing(950.0)
        ocr_spikes = [s for s in app.perf_monitor.spikes() if s.kind == "OCR"]
        assert len(ocr_spikes) == 1
        import sys
        if sys.platform == "win32":
            assert ocr_spikes[0].memory_mb > 5.0

        with app.tracer.start_span("ocr.read_loot", category="ocr"):
            pass
        app._refresh_flame_chart()
        assert "ocr.read_loot" in app.dashboard.perf_bottleneck_label.text()
        trace_file = app.export_performance_trace(tmp_path / "trace.json")
        assert trace_file.exists()
        assert "traceEvents" in trace_file.read_text(encoding="utf-8")
    finally:
        app.shutdown()
        qapp.processEvents()


def test_inventory_open_pauses_same_session_while_outpost_starts_new_session(
    qapp: QApplication, tmp_path: Path
) -> None:
    from df_tracker.app import DFTrackerApp, INNER_CITY_ABSENCE_STOP_SECONDS
    from df_tracker.capture.ocr_engine import CaptureEvent
    from df_tracker.core.models import HudSource, OutpostSidebarReading, XpReading

    now = [1_000.0]
    app = DFTrackerApp(
        db_path=tmp_path / "transition.db",
        enable_network=False,
        auto_start_worker=False,
        clock=lambda: now[0],
    )
    try:
        xp1 = XpReading(
            level=100, current_xp=500_000, target_xp=1_000_000, percent=50.0, precision_step=1, source=HudSource.INNER_CITY
        )
        xp2 = XpReading(
            level=100, current_xp=520_000, target_xp=1_000_000, percent=52.0, precision_step=1, source=HudSource.INNER_CITY
        )
        app.handle_capture_event(CaptureEvent(timestamp=1_000.0, xp=xp1, source="capture"))
        now[0] = 1_005.0
        app.handle_capture_event(CaptureEvent(timestamp=1_005.0, xp=xp2, source="capture"))
        assert app.session_engine.snapshot(1_005.0).xp_gained == 20_000

        sid_before = app._active_session_id
        app.handle_capture_event(CaptureEvent(timestamp=1_010.0, source="capture"))
        app.handle_capture_event(
            CaptureEvent(timestamp=1_010.0 + INNER_CITY_ABSENCE_STOP_SECONDS + 1.0, source="capture")
        )
        assert app.session_engine.is_paused is True
        assert app._paused_for_inventory is True
        assert app._confirmed_outpost is False

        xp3 = XpReading(
            level=100, current_xp=530_000, target_xp=1_000_000, percent=53.0, precision_step=1, source=HudSource.INNER_CITY
        )
        now[0] = 1_010.0 + INNER_CITY_ABSENCE_STOP_SECONDS + 5.0
        app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp3, source="capture"))
        assert app._active_session_id == sid_before
        assert app.session_engine.is_paused is False
        assert app.session_engine.snapshot(now[0]).xp_gained == 30_000

        outpost = OutpostSidebarReading(
            level=100, current_xp=530_000, target_xp=1_000_000, percent=53.0, cash=5000
        )
        now[0] += 5.0
        app.handle_capture_event(CaptureEvent(timestamp=now[0], outpost=outpost, source="capture"))
        assert app._confirmed_outpost is True
        assert app.session_engine.is_paused is True

        now[0] += 5.0
        app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=xp3, source="capture"))
        assert app._active_session_id != sid_before
        assert app.session_engine.snapshot(now[0]).xp_gained == 0
    finally:
        app.shutdown()
        qapp.processEvents()


def test_app_loot_discard_decision_excludes_value_and_updates_verdict(
    qapp: QApplication, tmp_path: Path
) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.capture.ocr_engine import CaptureEvent
    from df_tracker.core.models import LootKind, LootReading

    app = DFTrackerApp(
        db_path=tmp_path / "discard.db",
        enable_network=False,
        auto_start_worker=False,
    )
    try:
        app.set_min_loot_take_value(10_000)
        app.handle_capture_event(
            CaptureEvent(
                timestamp=100.0,
                loot=LootReading(kind=LootKind.ITEM, item_name="AA-12", quantity=1, raw_text="AA-12"),
                source="loot_async",
            )
        )
        assert app.valuation_engine.summary().best_loot_total == 48_450
        assert "TAKE" in app.overlay._loot_verdict_label.text()

        app.handle_capture_event(
            CaptureEvent(timestamp=101.0, loot_decision="discarded", source="loot_decision")
        )
        assert len(app.valuation_engine.entries_view) == 1
        assert app.valuation_engine.entries_view[0].discarded is True
        assert app.valuation_engine.summary().best_loot_total == 0
        assert "DISCARDED" in app.overlay._loot_verdict_label.text()
    finally:
        app.shutdown()
        qapp.processEvents()


def test_app_persists_and_reloads_slow_traces_across_restart(
    qapp: QApplication, tmp_path: Path
) -> None:
    from df_tracker.app import DFTrackerApp

    db_path = tmp_path / "restart.db"
    app1 = DFTrackerApp(db_path=db_path, enable_network=False, auto_start_worker=False)
    try:
        with app1.tracer.start_span("ocr.slow_crop", category="ocr"):
            pass
    finally:
        app1.shutdown()

    trace_file = tmp_path / "last_slow_traces.json"
    assert trace_file.exists()

    app2 = DFTrackerApp(db_path=db_path, enable_network=False, auto_start_worker=False)
    try:
        loaded = app2.tracer.recent_spans()
        assert any(s.name == "ocr.slow_crop" for s in loaded)
        assert "ocr.slow_crop" in app2.dashboard.perf_bottleneck_label.text()
    finally:
        app2.shutdown()
        qapp.processEvents()



