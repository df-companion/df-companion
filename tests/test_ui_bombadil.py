from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import random
from typing import Any

from hypothesis import HealthCheck, given, settings, strategies as st
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QFontMetrics, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QHeaderView,
    QLabel,
    QSlider,
    QSpinBox,
    QWidget,
)

from df_tracker.app import DFTrackerApp
from df_tracker.capture.ocr_engine import CaptureEvent
from df_tracker.core.models import (
    CashReading,
    HudSource,
    LootKind,
    LootReading,
    OutpostSidebarReading,
    TimerPreset,
    XpReading,
)
from df_tracker.ui.charts import format_rate_compact
from df_tracker.ui.overlay import format_duration_hms
from df_tracker.ui.themes import THEME_ORDER


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


@dataclass(frozen=True)
class UiStateSnapshot:
    tab_index: int
    theme_id: str
    overlay_opacity: float
    dashboard_opacity: float
    overlay_scale: float
    overlay_locked: bool
    overlay_minimized: bool
    overlay_visible: bool
    is_paused: bool
    outpost_mode: bool
    net_xp: int
    deaths: int
    best_combined_total: int
    overlay_width: int
    overlay_height: int
    history_rows: int


def _extract_state(app: DFTrackerApp, now: float) -> UiStateSnapshot:
    snap = app.session_engine.snapshot(now)
    combined = app._combined_valuation(snap)
    geom = app.overlay.geometry()
    return UiStateSnapshot(
        tab_index=app.dashboard.tabs.currentIndex(),
        theme_id=app.dashboard.theme_id,
        overlay_opacity=app.overlay.overlay_opacity,
        dashboard_opacity=app.dashboard.dashboard_opacity,
        overlay_scale=app.overlay.overlay_scale,
        overlay_locked=app.overlay.is_locked,
        overlay_minimized=app.overlay.is_minimized,
        overlay_visible=app.overlay.isVisible(),
        is_paused=snap.is_paused,
        outpost_mode=bool(app.dashboard.outpost_mode_checkbox.isChecked()),
        net_xp=snap.net_xp,
        deaths=snap.deaths,
        best_combined_total=combined.best_combined_total,
        overlay_width=geom.width(),
        overlay_height=geom.height(),
        history_rows=app.dashboard.history_table.rowCount(),
    )


def _check_header_resize_modes(app: DFTrackerApp) -> None:
    for table_name in ("history_table", "history_loot_table"):
        table = getattr(app.dashboard, table_name)
        header = table.horizontalHeader()
        for col in range(table.columnCount()):
            mode = header.sectionResizeMode(col)
            assert mode != QHeaderView.ResizeMode.ResizeToContents, (
                f"{table_name} column {col} uses ResizeToContents"
            )


def _check_overlay_geometry(app: DFTrackerApp) -> None:
    geom = app.overlay.geometry()
    for val in (geom.x(), geom.y(), geom.width(), geom.height()):
        assert math.isfinite(val), f"Non-finite overlay geometry value: {val}"
    assert geom.width() > 0, f"Invalid overlay width: {geom.width()}"
    assert geom.height() > 0, f"Invalid overlay height: {geom.height()}"


def _find_missing_overlay_glyphs(app: DFTrackerApp) -> list[tuple[str, str, int]]:
    missing: list[tuple[str, str, int]] = []
    for label in app.overlay.findChildren(QLabel):
        if label is app.overlay._status_dot:
            continue
        if not label.isVisibleTo(app.overlay):
            continue
        text = label.text()
        if not text:
            continue
        metrics = QFontMetrics(label.font())
        for ch in text:
            if ch.isspace():
                continue
            if not metrics.inFont(ch):
                missing.append((label.objectName() or label.text()[:20], ch, ord(ch)))
    return missing


def _check_totals_consistency(app: DFTrackerApp, now: float) -> None:
    snap = app.session_engine.snapshot(now)
    combined = app._combined_valuation(snap)
    dash = app.dashboard
    ov = app.overlay

    assert dash.tabs.count() == 8
    assert f"{combined.cash_total:,}" in dash.kpi_value_labels["cash_gained"].text()
    assert f"{combined.scrap_total:,}" in dash.kpi_value_labels["scrap_total"].text()
    assert f"{combined.market_sell_total:,}" in dash.kpi_value_labels["market_total"].text()
    assert f"{snap.net_xp:,}" in dash.kpi_value_labels["net_xp"].text()
    assert f"{snap.deaths}D" in dash.kpi_value_labels["deaths"].text()

    ov_texts = ov.kpi_texts()
    expected_xp_rate = f"{format_rate_compact(snap.session_xp_per_hour)} /hr"
    assert ov_texts["xp_rate"] == expected_xp_rate

    expected_money_hr = (
        combined.best_combined_total * 3600.0 / snap.active_seconds
        if snap.active_seconds > 0.0
        else 0.0
    )
    expected_money_text = f"{format_rate_compact(expected_money_hr, prefix='$')} /hr"
    assert ov_texts["money_rate"] == expected_money_text

    net_prefix = "+" if snap.net_xp >= 0 else ""
    expected_session = (
        f"{format_duration_hms(snap.active_seconds)} | "
        f"{net_prefix}{format_rate_compact(snap.net_xp)} XP | "
        f"{snap.deaths}D"
    )
    assert ov_texts["session"] == expected_session


def _check_invariants(
    app: DFTrackerApp,
    now: float,
    *,
    check_glyphs: bool = True,
) -> UiStateSnapshot:
    state = _extract_state(app, now)
    _check_header_resize_modes(app)
    _check_overlay_geometry(app)
    _check_totals_consistency(app, now)
    if check_glyphs:
        missing = _find_missing_overlay_glyphs(app)
        assert not missing, f"Missing Bebas Neue glyphs in MiniHudOverlay: {missing}"
    return state


def _widget_value(widget: QWidget) -> Any:
    if isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
        return widget.value()
    if isinstance(widget, QComboBox):
        return widget.currentIndex()
    return None


def _send_unfocused_wheel(widget: QWidget, delta_y: int = -120) -> QWheelEvent:
    widget.clearFocus()
    event = QWheelEvent(
        QPointF(5.0, 5.0),
        QPointF(5.0, 5.0),
        QPointF(0.0, 0.0).toPoint(),
        QPointF(0.0, float(delta_y)).toPoint(),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)
    return event


def _run_action(
    app: DFTrackerApp,
    qapp: QApplication,
    action: str,
    rng: random.Random,
    clock: list[float],
    xp_state: dict[str, int],
) -> None:
    dash = app.dashboard
    ov = app.overlay

    if action == "switch_tab":
        dash.tabs.setCurrentIndex(rng.randrange(dash.tabs.count()))
    elif action == "switch_theme":
        dash.theme_combo.setCurrentIndex(rng.randrange(len(THEME_ORDER)))
    elif action == "adjust_opacity":
        dash.overlay_opacity_slider.setValue(rng.randint(25, 100))
        dash.dashboard_opacity_slider.setValue(rng.randint(60, 100))
        dash.overlay_scale_slider.setValue(rng.randint(75, 150))
    elif action == "toggle_pause":
        app.toggle_pause()
    elif action == "reset_session":
        app.reset_current_session()
        xp_state["level"] = 100
        xp_state["xp"] = 500_000
        xp_state["cash"] = 10_000
    elif action == "toggle_overlay_lock":
        app.handle_hotkey_action("toggle_lock")
    elif action == "toggle_overlay_minimize":
        app.handle_hotkey_action("minimize_overlay")
    elif action == "toggle_overlay_visibility":
        app.handle_hotkey_action("toggle_overlay")
    elif action == "ingest_xp_cash":
        clock[0] += rng.uniform(5.0, 45.0)
        xp_state["xp"] += rng.randint(5_000, 120_000)
        if xp_state["xp"] >= 1_000_000:
            xp_state["xp"] -= 1_000_000
            xp_state["level"] += 1
        xp_state["cash"] += rng.randint(0, 5_000)
        app.handle_capture_event(
            CaptureEvent(
                timestamp=clock[0],
                xp=XpReading(
                    level=xp_state["level"],
                    current_xp=xp_state["xp"],
                    target_xp=1_000_000,
                    percent=round(xp_state["xp"] / 10_000.0, 2),
                    precision_step=1_000,
                    raw_text=f"LVL {xp_state['level']}: {xp_state['xp']:,} / 1,000,000",
                    source=HudSource.INNER_CITY,
                ),
                cash=CashReading(
                    amount=xp_state["cash"],
                    raw_text=f"CASH: ${xp_state['cash']:,}",
                ),
                source="capture",
            )
        )
    elif action == "ingest_loot":
        clock[0] += rng.uniform(1.0, 10.0)
        item_name = rng.choice(
            ["5.56mm Rifle Ammo", "Medkit", "Bandages", "Kevlar Vest", "AA-12"]
        )
        qty = rng.randint(1, 40)
        app.handle_capture_event(
            CaptureEvent(
                timestamp=clock[0],
                loot=LootReading(
                    kind=LootKind.ITEM,
                    item_name=item_name,
                    quantity=qty,
                    raw_text=f"You found {qty} x {item_name}",
                ),
                source="loot_async",
            )
        )
    elif action == "ingest_timer":
        if rng.random() < 0.5:
            app.start_preset_timer(rng.choice([p.value for p in TimerPreset]))
        else:
            name = rng.choice(["Short", "Speed Boost", "Drug Buff"])
            app.add_custom_timer(name, float(rng.randint(30, 600)))
        clock[0] += rng.uniform(0.0, 20.0)
        app.tick_timers()
        app._refresh_live_views()
    elif action == "ingest_error":
        app.record_error(f"Synthetic OCR error #{rng.randint(1, 999)}")
        dash.append_ocr_debug(f"[ERROR] synthetic error {rng.randint(1, 999)}")
    elif action == "ingest_outpost_sidebar":
        clock[0] += rng.uniform(1.0, 5.0)
        app.handle_capture_event(
            CaptureEvent(
                timestamp=clock[0],
                outpost=OutpostSidebarReading(
                    level=xp_state["level"],
                    current_xp=xp_state["xp"],
                    target_xp=1_000_000,
                    percent=round(xp_state["xp"] / 10_000.0, 2),
                    cash=xp_state["cash"],
                ),
                source="capture",
            )
        )
    elif action == "toggle_outpost_mode":
        dash.outpost_mode_checkbox.setChecked(
            not dash.outpost_mode_checkbox.isChecked()
        )
    elif action == "history_refresh_or_clear":
        if rng.random() < 0.5:
            app.save_current_session()
            app.refresh_history()
        else:
            sessions = app.db.list_sessions()
            if sessions:
                app.delete_saved_session(sessions[0].id)
            app.refresh_history()
    elif action == "wheel_guard_probe":
        candidates = [
            dash.boost_spinbox,
            dash.custom_timer_minutes_spin,
            dash.custom_timer_seconds_spin,
            dash.custom_timer_category_combo,
            dash.theme_combo,
            dash.trade_zone_combo,
            dash.overlay_opacity_slider,
            dash.dashboard_opacity_slider,
            dash.overlay_scale_slider,
            dash.min_loot_take_spin,
            dash.poll_interval_spinbox,
            dash.live_window_spinbox,
            dash.rolling_window_spinbox,
            dash.market_category_combo,
        ]
        target = rng.choice(candidates)
        before = _widget_value(target)
        ev = _send_unfocused_wheel(target)
        after = _widget_value(target)
        assert not ev.isAccepted(), (
            f"Unfocused wheel accepted by {target.__class__.__name__}"
        )
        assert after == before, (
            f"Unfocused wheel changed {target.__class__.__name__} "
            f"from {before!r} to {after!r}"
        )

    assert ov.width() > 0 and ov.height() > 0
    qapp.processEvents()


ACTION_SPACE: tuple[str, ...] = (
    "switch_tab",
    "switch_theme",
    "adjust_opacity",
    "toggle_pause",
    "reset_session",
    "toggle_overlay_lock",
    "toggle_overlay_minimize",
    "toggle_overlay_visibility",
    "ingest_xp_cash",
    "ingest_loot",
    "ingest_timer",
    "ingest_error",
    "ingest_outpost_sidebar",
    "toggle_outpost_mode",
    "history_refresh_or_clear",
    "wheel_guard_probe",
)


def _new_app(tmp_path: Path, name: str, clock: list[float]) -> DFTrackerApp:
    app = DFTrackerApp(
        db_path=tmp_path / f"{name}.db",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        clock=lambda: clock[0],
        beep_fn=lambda _f, _d: None,
        async_audio=False,
    )
    app.dashboard.show()
    app.overlay.show()
    return app


@pytest.mark.parametrize("seed", [101, 202, 303])
def test_bombadil_seeded_explorer_preserves_ui_invariants(
    qapp: QApplication,
    tmp_path: Path,
    seed: int,
) -> None:
    rng = random.Random(seed)
    clock = [1_700_000_000.0]
    xp_state = {"level": 100, "xp": 500_000, "cash": 10_000}
    app = _new_app(tmp_path, f"bombadil_seed_{seed}", clock)
    try:
        qapp.processEvents()
        _check_invariants(app, clock[0])
        for _step in range(40):
            action = rng.choice(ACTION_SPACE)
            _run_action(app, qapp, action, rng, clock, xp_state)
            _check_invariants(app, clock[0])
    finally:
        app.shutdown()
        qapp.processEvents()


@settings(
    max_examples=5,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    actions=st.lists(st.sampled_from(ACTION_SPACE), min_size=12, max_size=20),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_bombadil_hypothesis_action_sequences_preserve_invariants(
    qapp: QApplication,
    tmp_path: Path,
    actions: list[str],
    seed: int,
) -> None:
    rng = random.Random(seed)
    clock = [1_700_000_000.0]
    xp_state = {"level": 100, "xp": 500_000, "cash": 10_000}
    app = _new_app(tmp_path, f"bombadil_hyp_{seed}_{len(actions)}", clock)
    try:
        qapp.processEvents()
        _check_invariants(app, clock[0])
        for action in actions:
            _run_action(app, qapp, action, rng, clock, xp_state)
            _check_invariants(app, clock[0])
    finally:
        app.shutdown()
        qapp.processEvents()


def test_history_tag_filter_combobox_blocks_unfocused_wheel(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    clock = [1_700_000_000.0]
    app = _new_app(tmp_path, "wheel_guard_history", clock)
    try:
        combo = app.dashboard.history_tag_filter
        combo.addItem("SEZ Grind", "SEZ Grind")
        combo.addItem("Boss Hunt", "Boss Hunt")
        combo.setCurrentIndex(0)
        app.dashboard.tabs.setCurrentIndex(4)
        qapp.processEvents()

        before = combo.currentIndex()
        ev = _send_unfocused_wheel(combo, delta_y=-120)
        after = combo.currentIndex()
        assert not ev.isAccepted() and after == before, (
            f"Unfocused wheel changed/accepted history_tag_filter: "
            f"accepted={ev.isAccepted()}, index={before}->{after}"
        )
    finally:
        app.shutdown()
        qapp.processEvents()


def test_overlay_long_timer_name_truncation_uses_bebas_neue_glyphs(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    clock = [1_700_000_000.0]
    app = _new_app(tmp_path, "glyph_long_timer", clock)
    try:
        app.add_custom_timer("Extremely Long Timer Name Exceeding Limit", 300.0)
        app.tick_timers()
        qapp.processEvents()

        missing = _find_missing_overlay_glyphs(app)
        assert not missing, f"Missing Bebas Neue glyphs in MiniHudOverlay: {missing}"
    finally:
        app.shutdown()
        qapp.processEvents()
