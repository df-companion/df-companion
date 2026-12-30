from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Callable, Iterator

import pytest
from PySide6.QtGui import QFontInfo
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QGroupBox,
    QLabel,
    QPushButton,
    QWidget,
)

from df_tracker.app import DFTrackerApp
from df_tracker.capture.ocr_engine import CaptureEvent, CaptureWorker
from df_tracker.capture.win32_window import (
    KeyReleasePoller,
    WindowInfo,
    WindowRect,
    virtual_key_code,
)
from df_tracker.core.models import (
    CashReading,
    ExpBoostReading,
    HudSource,
    LootEventRecord,
    LootKind,
    LootReading,
    SessionRecord,
    XpReading,
)
from df_tracker.core.session_engine import SessionEngine
from df_tracker.data.market_client import HttpResponse
from df_tracker.ui.hotkeys import (
    DEFAULT_HOTKEYS,
    MOD_ALT,
    MOD_CONTROL,
    MOD_WIN,
    parse_hotkey_string,
)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


class _KeyBackend:
    def __init__(self) -> None:
        self.down = False

    def is_key_down(self, vk_code: int) -> bool:
        return self.down


class _NoGameWindow:
    def __init__(self) -> None:
        self.backend = _KeyBackend()

    def find_game_window(self) -> None:
        return None

    def is_borderless(self, hwnd: int) -> bool:
        return False

    def create_key_poller(
        self, key: str = "F", require_foreground: bool = False
    ) -> KeyReleasePoller:
        return KeyReleasePoller(
            backend=self.backend, key=key, require_foreground=require_foreground
        )


class _Market:
    def __init__(self, latency: float = 0.0) -> None:
        self.latency = latency
        self.price = 500
        self.requests: list[tuple[float, str, str, int]] = []

    def __call__(self, method: str, url: str, **kwargs) -> HttpResponse:
        data = kwargs["data"]
        self.requests.append(
            (time.monotonic(), data["term"], data["location"], threading.get_ident())
        )
        time.sleep(self.latency)
        body = {
            "tradelist_maxresults": 1,
            "tradelist_0_itemname": data["term"],
            "tradelist_0_price": self.price,
            "tradelist_0_quantity": 1,
        }
        return HttpResponse(200, json.dumps(body))


AppFactory = Callable[..., DFTrackerApp]


@pytest.fixture
def make_app(qapp: QApplication, tmp_path: Path) -> Iterator[AppFactory]:
    created: list[DFTrackerApp] = []

    def _make(**overrides) -> DFTrackerApp:
        options = {
            "db_path": tmp_path / "live.db",
            "crop_dir": tmp_path / "crops",
            "auto_start_worker": False,
            "enable_tray": False,
            "window_helper": _NoGameWindow(),
            "beep_fn": lambda freq, dur: None,
            "async_audio": False,
            "market_transport": _Market(),
        }
        options.update(overrides)
        app = DFTrackerApp(**options)
        created.append(app)
        return app

    yield _make
    for app in created:
        app.shutdown()


def _wait_until(qapp: QApplication, done: Callable[[], bool], timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if done():
            return True
        time.sleep(0.01)
    return False


def _loot(name: str, timestamp: float | None = None) -> CaptureEvent:
    return CaptureEvent(
        timestamp=time.time() if timestamp is None else timestamp,
        loot=LootReading(
            kind=LootKind.ITEM, item_name=name, quantity=1, raw_text=f"You found {name}"
        ),
    )


def _xp(level: int, current: int, target: int = 7_000_000, step: int = 1_000) -> XpReading:
    return XpReading(
        level=level,
        current_xp=current,
        target_xp=target,
        percent=round(current / target * 100.0, 2),
        precision_step=step,
        source=HudSource.INNER_CITY,
    )


def test_loot_is_logged_without_waiting_for_market_and_price_arrives_later(
    qapp: QApplication, make_app: AppFactory
) -> None:
    market = _Market(latency=0.6)
    app = make_app(market_transport=market)

    started = time.monotonic()
    app.handle_capture_event(_loot("Medkit"))
    assert time.monotonic() - started < 0.4
    assert app.valuation_engine.entries[0].market_unit_price is None

    assert _wait_until(
        qapp, lambda: app.valuation_engine.entries[0].market_unit_price == 500
    )
    assert market.requests[0][3] != threading.get_ident()


def test_refresh_prices_button_fetches_new_prices(
    qapp: QApplication, make_app: AppFactory
) -> None:
    market = _Market()
    app = make_app(market_transport=market)
    app.handle_capture_event(_loot("Medkit"))
    assert _wait_until(
        qapp, lambda: app.valuation_engine.entries[0].market_unit_price == 500
    )

    market.price = 900
    app.dashboard.refresh_market_prices_requested.emit()

    assert _wait_until(
        qapp, lambda: app.valuation_engine.entries[0].market_unit_price == 900
    )


def test_changing_trade_zone_keeps_minimum_request_spacing(
    qapp: QApplication, make_app: AppFactory
) -> None:
    market = _Market()
    app = make_app(market_transport=market)
    app.handle_capture_event(_loot("Medkit"))
    assert _wait_until(qapp, lambda: len(market.requests) == 1)

    app.set_trade_zone("North Zone")
    assert _wait_until(qapp, lambda: len(market.requests) == 2)

    assert market.requests[1][2] == "2"
    assert market.requests[1][0] - market.requests[0][0] >= 1.45


def test_disabled_live_lookup_sends_no_requests(
    qapp: QApplication, make_app: AppFactory
) -> None:
    market = _Market()
    app = make_app(market_transport=market)
    app.set_live_market_lookup(False)
    app.handle_capture_event(_loot("Medkit"))
    app.refresh_market_prices()
    assert not _wait_until(qapp, lambda: bool(market.requests), timeout=0.3)


def test_run_survives_quitting_without_pressing_save(make_app: AppFactory) -> None:
    now = [time.time()]
    app = make_app(clock=lambda: now[0])
    app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=_xp(179, 1_000_000)))
    now[0] += 600.0
    app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=_xp(179, 2_000_000)))
    app.shutdown()

    relaunched = make_app(clock=lambda: now[0])
    saved = [s for s in relaunched.db.list_sessions() if s.xp_gained == 1_000_000]
    assert len(saved) == 1
    assert saved[0].active_seconds == pytest.approx(600.0, abs=1.0)
    assert saved[0].ended_at == pytest.approx(now[0])


def test_starting_a_new_run_saves_the_previous_one(make_app: AppFactory) -> None:
    now = [time.time()]
    app = make_app(clock=lambda: now[0])
    app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=_xp(179, 1_000_000)))
    now[0] += 60.0
    app.handle_capture_event(CaptureEvent(timestamp=now[0], xp=_xp(179, 1_250_000)))
    app.start_new_session()
    assert 250_000 in [s.xp_gained for s in app.db.list_sessions()]


def test_launching_and_quitting_without_data_leaves_no_empty_history_rows(
    make_app: AppFactory,
) -> None:
    make_app().shutdown()
    app = make_app()
    assert len(app.db.list_sessions()) == 1


def test_loot_is_ignored_while_paused(make_app: AppFactory) -> None:
    app = make_app()
    app.toggle_pause()
    app.handle_capture_event(_loot("Medkit"))
    assert app.valuation_engine.entries == []


def test_new_run_from_paused_clears_paused_status(make_app: AppFactory) -> None:
    app = make_app(enable_network=False)
    app.toggle_pause()
    app.start_new_session()
    assert app.overlay.status_state in {"tracking", "waiting"} or "waiting" in app.overlay.status_label.text().lower()
    assert app.dashboard.pause_run_button.text() == "Pause"


def test_invalid_loot_key_is_rejected_and_never_saved(make_app: AppFactory) -> None:
    app = make_app()
    app.set_loot_search_key("FOO")
    assert app.db.get_setting("loot_search_key", "F") == "F"
    assert app.dashboard.loot_key_input.text() == "F"


def test_app_starts_when_saved_loot_key_is_invalid(make_app: AppFactory) -> None:
    app = make_app()
    app.db.set_setting("loot_search_key", "FOO")
    app.shutdown()
    assert make_app().dashboard.loot_key_input.text() == "F"


def test_turning_off_auto_hide_brings_overlay_back(make_app: AppFactory) -> None:
    app = make_app()
    app.overlay.show()
    app.set_auto_hide_unfocused(True)
    app._on_second_tick()
    assert not app.overlay.isVisible()
    app.set_auto_hide_unfocused(False)
    assert app.overlay.isVisible()


def test_single_frame_level_misread_does_not_credit_a_level_up() -> None:
    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_xp(_xp(178, 5_000_000), 1.0)
    engine.ingest_xp(_xp(179, 5_001_000), 2.0)
    engine.ingest_xp(_xp(178, 5_002_000), 3.0)
    snap = engine.snapshot(4.0)
    assert (snap.level, snap.level_ups, snap.xp_gained) == (178, 0, 2_000)


def test_tracking_recovers_when_first_level_reading_was_wrong() -> None:
    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_xp(_xp(17, 5_000_000), 1.0)
    for second in range(2, 6):
        engine.ingest_xp(_xp(179, 5_000_000 + second * 1_000), float(second))
    snap = engine.snapshot(6.0)
    assert (snap.level, snap.level_ups, snap.xp_gained) == (179, 0, 2_000)
    assert engine.to_session_record(ended_at=6.0).start_level == 179


def test_level_up_seen_after_a_gap_is_credited_once_confirmed() -> None:
    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_xp(_xp(178, 100_000, 7_000_000), 1.0)
    engine.ingest_xp(_xp(179, 200_000, 7_200_000), 2.0)
    engine.ingest_xp(_xp(179, 201_000, 7_200_000), 3.0)
    snap = engine.snapshot(4.0)
    assert (snap.level, snap.level_ups, snap.xp_gained) == (179, 1, 7_101_000)


def test_rounded_hud_after_exact_sidebar_is_not_counted_as_a_death() -> None:
    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_xp(_xp(179, 5_117_625, step=1), 1.0)
    engine.ingest_xp(_xp(179, 5_117_000), 2.0)
    engine.ingest_xp(_xp(179, 5_117_000), 3.0)
    snap = engine.snapshot(4.0)
    assert (snap.deaths, snap.xp_lost) == (0, 0)


def test_quick_loot_key_tap_between_polls_wakes_capture() -> None:
    helper = _NoGameWindow()
    polls: list[float] = []
    original = helper.find_game_window

    def _find() -> None:
        polls.append(time.monotonic())
        return original()

    helper.find_game_window = _find
    worker = CaptureWorker(
        window_helper=helper,
        grabber=object(),
        ocr_engine=object(),
        poll_interval_seconds=5.0,
        loot_key=virtual_key_code("F"),
    )
    worker.start()
    try:
        time.sleep(0.3)
        assert len(polls) == 1
        helper.backend.down = True
        time.sleep(0.12)
        helper.backend.down = False
        time.sleep(0.4)
        assert len(polls) == 2
    finally:
        worker.stop()


def test_inner_city_boost_syncs_multiplier_and_dashboard_then_returns_to_manual(
    make_app: AppFactory,
) -> None:
    app = make_app()
    app.dashboard.boost_spinbox.setValue(2.0)
    detected = ExpBoostReading(exp_boost_percent=312, boost_multiplier=4.12)
    app.handle_capture_event(
        CaptureEvent(
            timestamp=time.time(),
            exp_boost=detected,
            raw_texts={"boost": "+312% EXP BOOST"},
        )
    )
    assert app.session_engine.snapshot().boost_multiplier == pytest.approx(4.12)
    assert app.dashboard.boost_spinbox.value() == pytest.approx(4.12)

    for _ in range(20):
        app.handle_capture_event(CaptureEvent(timestamp=time.time()))
    assert app.dashboard.boost_spinbox.value() == pytest.approx(4.12)

    for _ in range(5):
        app.handle_capture_event(
            CaptureEvent(timestamp=time.time(), raw_texts={"boost": ""})
        )
    assert app.session_engine.snapshot().boost_multiplier == pytest.approx(2.0)
    assert app.dashboard.boost_spinbox.value() == pytest.approx(2.0)


def test_history_chart_money_rate_matches_live_chart_including_loot(
    make_app: AppFactory,
) -> None:
    from df_tracker.core.models import CashReading, XpReading

    now = [time.time()]
    app = make_app(enable_network=False, clock=lambda: now[0])
    for index in range(12):
        now[0] += 20.0
        app.handle_capture_event(
            CaptureEvent(
                timestamp=now[0],
                xp=XpReading(
                    level=207,
                    current_xp=13_057_000 + index * 10_000,
                    target_xp=15_000_000,
                    percent=round(((13_057_000 + index * 10_000) / 15_000_000) * 100.0, 2),
                    precision_step=1_000,
                ),
                cash=CashReading(amount=10_000 + index * 500),
                loot=(
                    LootReading(
                        kind=LootKind.ITEM,
                        item_name="5.56mm Rifle Ammo",
                        quantity=20,
                        raw_text="ITEM FOUND\n5.56mm Rifle Ammo (20)",
                    )
                    if index % 3 == 1
                    else None
                ),
                source="test",
            )
        )
    app.save_current_session()

    live = {p.timestamp: p.cash_per_hour for p in app.dashboard.live_chart.points}
    history = app.dashboard.history_chart.points
    assert len(history) >= 12
    assert app.valuation_engine.summary().best_loot_total > 0
    for point in history:
        assert point.cash_per_hour == pytest.approx(live[point.timestamp])


def test_history_loot_table_gives_item_names_the_widest_column(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app(enable_network=False)
    for name in ("5.56mm Rifle Ammo", "9mm Handgun Ammo", "12 Gauge Shells"):
        app.handle_capture_event(_loot(name))
    app.save_current_session()
    app.dashboard.resize(1120, 760)
    app.dashboard.tabs.setCurrentIndex(4)
    app.dashboard.show()
    qapp.processEvents()

    table = app.dashboard.history_loot_table
    assert table.columnWidth(0) > max(table.columnWidth(col) for col in range(1, 5))
    assert table.item(0, 0).toolTip() == table.item(0, 0).text()


class _GameWindow(_NoGameWindow):
    def __init__(self, rect: WindowRect) -> None:
        super().__init__()
        self.rect: WindowRect | None = rect

    def find_game_window(self) -> WindowInfo | None:
        if self.rect is None:
            return None
        return WindowInfo(
            hwnd=1,
            title="Dead Frontier",
            process_name="DeadFrontier.exe",
            pid=1,
            client_rect=self.rect,
            window_rect=self.rect,
            is_foreground=True,
            is_visible=True,
        )


def test_overlay_defaults_to_bottom_right_corner_of_the_game(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app(window_helper=_GameWindow(WindowRect(20, 10, 780, 700)))
    app.show_windows()
    qapp.processEvents()
    box = app.overlay.frameGeometry()
    assert 0 < 780 / app.overlay.devicePixelRatio() - (box.x() + box.width()) <= 24
    assert 0 < 700 / app.overlay.devicePixelRatio() - (box.y() + box.height()) <= 24

    app.set_overlay_scale(1.5)
    qapp.processEvents()
    box = app.overlay.frameGeometry()
    assert 0 < 780 / app.overlay.devicePixelRatio() - (box.x() + box.width()) <= 24


def test_overlay_moves_to_the_game_when_it_starts_later(
    qapp: QApplication, make_app: AppFactory
) -> None:
    helper = _GameWindow(WindowRect(0, 0, 600, 600))
    rect, helper.rect = helper.rect, None
    app = make_app(window_helper=helper)
    app.show_windows()
    helper.rect = rect
    app._on_capture_status("Tracking")
    qapp.processEvents()
    box = app.overlay.frameGeometry()
    assert 0 < 600 / app.overlay.devicePixelRatio() - (box.x() + box.width()) <= 24


def test_dragged_overlay_position_is_kept_unless_it_is_off_screen(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app()
    app.overlay.position_changed.emit(40, 50)
    app.shutdown()
    kept = make_app()
    kept.show_windows()
    kept._on_capture_status("Tracking")
    assert (kept.overlay.x(), kept.overlay.y()) == (40, 50)
    kept.db.set_setting("overlay_pos", [9000, 9000])
    kept.shutdown()
    rescued = make_app()
    rescued.show_windows()
    qapp.processEvents()
    assert QApplication.primaryScreen().geometry().contains(rescued.overlay.frameGeometry())


def test_overlay_minimizes_to_a_small_bar_and_remembers_it(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app()
    app.show_windows()
    qapp.processEvents()
    full_height = app.overlay.height()

    app.handle_hotkey_action("minimize_overlay")
    qapp.processEvents()
    assert app.overlay.is_minimized
    assert app.overlay.height() < full_height / 3
    assert "/HR" in app.overlay.kpi_texts()["minimized"].upper()
    app.shutdown()

    relaunched = make_app()
    relaunched.show_windows()
    qapp.processEvents()
    assert relaunched.overlay.is_minimized
    relaunched.tray.minimize_action.trigger()
    qapp.processEvents()
    assert not relaunched.overlay.is_minimized
    assert relaunched.overlay.height() == full_height


def test_overlay_minimize_button_toggles_when_unlocked(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app()
    app.set_overlay_locked(False)
    app.show_windows()
    app.overlay.minimize_button.click()
    assert app.overlay.is_minimized
    app.overlay.minimize_button.click()
    assert not app.overlay.is_minimized


def test_overlay_uses_the_bundled_game_font(make_app: AppFactory) -> None:
    app = make_app()
    app.show_windows()
    for label in (app.overlay._title_label, app.overlay._xp_value_label):
        label.ensurePolished()
        assert QFontInfo(label.font()).family() == "Bebas Neue"


def test_every_overlay_label_uses_the_game_font_and_all_text_fits(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app()
    app.show_windows()
    for label in app.overlay.findChildren(QLabel):
        label.ensurePolished()
        assert QFontInfo(label.font()).family() == "Bebas Neue", label.text()

    app.set_theme("clean_light")
    app.handle_capture_event(CaptureEvent(timestamp=time.time(), cash=CashReading(1_000)))
    app.session_engine._xp_gained = 136_530_000
    app.add_custom_timer("A very long custom timer name that goes on", 5_000.0)
    app.overlay.set_status("waiting", "Waiting for Dead Frontier")
    app._refresh_live_views()
    for minimized in (False, True):
        app.overlay.set_minimized(minimized)
        qapp.processEvents()
        for label in app.overlay.findChildren(QLabel):
            if label.isVisible() and label.text():
                assert label.width() >= label.sizeHint().width(), label.text()
        header = [w for w in app.overlay._lock_badge.parent().findChildren(QWidget) if w.isVisible()]
        for index, first in enumerate(header):
            for second in header[index + 1 :]:
                assert not first.geometry().intersects(second.geometry())


@pytest.mark.parametrize("shown", [True, False])
def test_unlocking_a_minimized_overlay_keeps_its_bar_readable(
    qapp: QApplication, make_app: AppFactory, shown: bool
) -> None:
    app = make_app()
    if shown:
        app.show_windows()
    app.overlay.grab()
    app.toggle_overlay_minimized()
    app.set_overlay_locked(False)
    app.overlay.grab()
    qapp.processEvents()
    header = [
        w
        for w in app.overlay._lock_badge.parent().findChildren(QWidget)
        if not w.isHidden()
    ]
    assert app.overlay.minimize_button in header
    assert app.overlay.height() < 80
    for index, first in enumerate(header):
        for second in header[index + 1 :]:
            assert not first.geometry().intersects(second.geometry())


def test_default_hotkeys_never_block_ordinary_typing(make_app: AppFactory) -> None:
    app = make_app()
    app.db.set_setting("hotkeys", {**DEFAULT_HOTKEYS, "manual_loot": "Shift+F"})
    app.shutdown()
    upgraded = make_app()
    for combo in (*DEFAULT_HOTKEYS.values(), *upgraded.hotkeys.bindings.values()):
        modifiers, _ = parse_hotkey_string(combo)
        assert modifiers & (MOD_ALT | MOD_CONTROL | MOD_WIN), combo


def test_custom_hotkeys_survive_an_upgrade(make_app: AppFactory) -> None:
    app = make_app()
    app.db.set_setting("hotkeys", {"manual_loot": "Ctrl+G"})
    app.shutdown()
    assert make_app().hotkeys.bindings["manual_loot"] == "Ctrl+G"


def test_dashboard_headings_show_their_ampersands(make_app: AppFactory) -> None:
    dashboard = make_app().dashboard
    texts = [box.title() for box in dashboard.findChildren(QGroupBox)]
    texts += [button.text() for button in dashboard.findChildren(QAbstractButton)]
    with_ampersand = [text for text in texts if "&" in text]
    assert with_ampersand
    for text in with_ampersand:
        assert "&" not in text.replace("&&", ""), text


def test_timer_control_buttons_fit_their_cells(
    qapp: QApplication, make_app: AppFactory
) -> None:
    app = make_app()
    app.start_preset_timer("boss_cycle")
    app.dashboard.resize(1120, 760)
    app.dashboard.show()
    app.dashboard.tabs.setCurrentIndex(3)
    app._refresh_live_views()
    qapp.processEvents()
    buttons = app.dashboard.timers_table.cellWidget(0, 4).findChildren(QPushButton)
    assert len(buttons) == 2
    for button in buttons:
        assert button.width() >= button.sizeHint().width(), button.text()
        assert button.height() >= button.sizeHint().height(), button.text()


def test_history_shows_full_columns_and_cash_pickup_amounts(
    qapp: QApplication, make_app: AppFactory
) -> None:
    dashboard = make_app().dashboard
    session = SessionRecord(
        id=1,
        started_at=1_700_000_000.0,
        start_level=179,
        end_level=180,
        net_xp=1_234_567_890,
        cash_gained=98_765_432,
        loot_scrap_total=123_456_789,
        loot_market_total=987_654_321,
    )
    dashboard.update_history_sessions([session])
    dashboard.update_history_detail(
        session,
        [],
        [
            LootEventRecord(
                session_id=1, timestamp=1.0, item_name="Cash", kind="cash", cash_value=512_345
            ),
            LootEventRecord(session_id=1, timestamp=2.0, item_name="Kevlar Vest", scrap_value=900),
        ],
    )
    dashboard.resize(1120, 760)
    dashboard.show()
    dashboard.tabs.setCurrentIndex(4)
    qapp.processEvents()
    table = dashboard.history_table
    for column in range(table.columnCount()):
        text = table.item(0, column).text()
        text_width = table.fontMetrics().horizontalAdvance(text)
        assert table.columnWidth(column) >= text_width + 20, text
        assert table.columnWidth(column) >= table.horizontalHeader().sectionSizeHint(column)

    loot = dashboard.history_loot_table
    rows = [[loot.item(row, column).text() for column in (2, 3)] for row in range(2)]
    assert rows == [["$512,345", "—"], ["$900", "$0"]]
