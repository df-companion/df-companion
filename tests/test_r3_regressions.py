from __future__ import annotations

import math
from pathlib import Path
import sys

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from df_tracker.capture.screen_grabber import to_diff_gray
from df_tracker.core.crash_guard import install_crash_handlers
from df_tracker.core.models import (
    OutpostSidebarReading,
    SampleRecord,
    SessionRecord,
    TimerRecord,
    ValuatedLootItem,
    ValuationAction,
)
from df_tracker.core.ocr_parser import (
    parse_cash,
    parse_inner_city_xp,
    parse_loot_popup,
    parse_outpost_sidebar,
)
from df_tracker.core.timers import seconds_until_next_boss_cycle
from df_tracker.core.valuation import money_per_hour_history
from df_tracker.data.database import Database, export_sessions_csv
from df_tracker.data.item_catalog import ItemCatalog, _extract_numeric_signature
from df_tracker.data.price_fetcher import BackgroundPriceFetcher
from df_tracker.ui.overlay import (
    MiniHudOverlay,
    format_countdown,
    format_duration_hms,
    format_eta_compact,
)


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_database_finite_float_sanitizes_samples_and_timers(tmp_path: Path) -> None:
    db = Database(tmp_path / "r3.sqlite")
    try:
        sess = db.create_session(SessionRecord(started_at=100.0))
        assert sess.id is not None
        sample = db.add_sample(
            SampleRecord(
                session_id=sess.id,
                timestamp=math.nan,
                active_seconds=math.nan,
                session_xp_per_hour=math.inf,
                rolling_xp_per_hour=-math.inf,
            )
        )
        assert sample.id is not None
        loaded_sample = db.get_sample(sample.id)
        assert loaded_sample is not None
        assert math.isfinite(loaded_sample.timestamp)
        assert math.isfinite(loaded_sample.active_seconds)
        assert math.isfinite(loaded_sample.session_xp_per_hour)
        assert math.isfinite(loaded_sample.rolling_xp_per_hour)

        saved = db.save_sample_and_session(
            SampleRecord(
                session_id=sess.id,
                timestamp=101.0,
                active_seconds=1.0,
                session_xp_per_hour=math.nan,
            ),
            sess,
        )
        assert saved.id is not None

        timer = db.create_timer(
            TimerRecord(
                name="Buff",
                category="buff",
                duration_seconds=math.nan,
                started_at=math.inf,
                expires_at=math.nan,
            )
        )
        assert timer.id is not None
        loaded_timer = db.get_timer(timer.id)
        assert loaded_timer is not None
        assert math.isfinite(loaded_timer.duration_seconds)
        assert math.isfinite(loaded_timer.started_at)
        assert math.isfinite(loaded_timer.expires_at)
        assert db.update_timer(timer) is True
    finally:
        db.close()


def test_crash_guard_out_of_order_uninstall_skips_uninstalled_hook(tmp_path: Path) -> None:
    calls: list[str] = []
    orig_hook = sys.excepthook

    def sentinel(*_args: object) -> None:
        calls.append("orig")

    sys.excepthook = sentinel
    ha = install_crash_handlers(
        tmp_path / "a",
        on_error=lambda _msg: calls.append("A"),
        enable_faulthandler=False,
    )
    hb = install_crash_handlers(
        tmp_path / "b",
        on_error=lambda _msg: calls.append("B"),
        enable_faulthandler=False,
    )
    try:
        ha.uninstall()
        try:
            raise RuntimeError("check")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        assert calls == ["B", "orig"]
    finally:
        hb.uninstall()
        sys.excepthook = orig_hook


def test_seconds_until_next_boss_cycle_non_finite_returns_finite() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        rem = seconds_until_next_boss_cycle(bad)
        assert math.isfinite(rem)
        assert 0.0 < rem <= 3600.0


def test_money_per_hour_and_csv_avoid_overflow_on_tiny_active_seconds(tmp_path: Path) -> None:
    rates = money_per_hour_history(
        [SampleRecord(session_id=1, timestamp=0.0, active_seconds=1e-308, cash_gained=10)],
        [],
    )
    assert all(math.isfinite(r) for r in rates)
    out = tmp_path / "tiny.csv"
    export_sessions_csv(
        out,
        [
            SessionRecord(
                started_at=0.0,
                active_seconds=1e-308,
                cash_gained=100,
                loot_scrap_total=50,
                loot_market_total=50,
            )
        ],
    )
    content = out.read_text(encoding="utf-8-sig")
    assert "inf" not in content.lower()


def test_to_diff_gray_handles_zero_channel_and_nan_float_rgb() -> None:
    zero_ch = to_diff_gray(np.zeros((4, 4, 0), dtype=np.uint8))
    assert zero_ch.shape == (4, 4)
    nan_rgb = to_diff_gray(np.full((2, 2, 3), np.nan, dtype=np.float32))
    assert nan_rgb.shape == (2, 2)
    assert int(nan_rgb.max()) == 0


def test_ocr_parsers_reject_5000_digit_strings_without_value_error() -> None:
    big = "9" * 5000
    assert parse_cash(f"Cash: ${big}") is None
    assert parse_cash(f"${big}") is None
    assert parse_outpost_sidebar(f"Level {big}") is None
    assert parse_inner_city_xp(f"Lv {big} 1K / 1K (100%)") is None
    assert parse_inner_city_xp(f"Lv 10 {big} / {big} (100%)") is None
    assert parse_loot_popup(f"ITEM FOUND\n${big}") is None
    assert parse_loot_popup(f"ITEM FOUND\n{big}x Ammo") is not None


def test_outpost_sidebar_to_xp_reading_rejects_zero_target() -> None:
    reading = OutpostSidebarReading(
        level=50, current_xp=0, target_xp=0, percent=None, cash=100
    )
    assert reading.to_xp_reading() is None


def test_extract_numeric_signature_preserves_caliber_and_model_digits() -> None:
    assert _extract_numeric_signature("10gaugeshells") == ("10",)
    assert _extract_numeric_signature("20gaugeshells") == ("20",)
    assert _extract_numeric_signature("aa12") == ("12",)
    assert _extract_numeric_signature("bm14savage") == ("14",)
    assert _extract_numeric_signature("christmasst0cking2024") == ("2024",)


def test_item_catalog_reload_aliases_swaps_atomically() -> None:
    cat = ItemCatalog(items=[])
    cat.reload_aliases()
    assert cat.match("medkit") is None


def test_overlay_non_finite_formatters_and_feedback_state_reset(qapp: QApplication) -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert format_duration_hms(bad) == "00:00:00"
        assert format_eta_compact(bad) == "--"
        assert format_countdown(bad) == "00:00"

    ov = MiniHudOverlay()
    try:
        ov.set_loot_feedback("captured", "Scanned!")
        first_style = ov._last_loot_label.styleSheet()
        assert first_style != ""
        entry = ValuatedLootItem(
            timestamp=1.0,
            item_name="Bandages",
            raw_ocr_text="Bandages",
            parsed_item_text="Bandages",
            kind="item",
            quantity=1,
            cash_value=0,
            scrap_unit_value=100,
            scrap_value=100,
            market_unit_price=200,
            market_value=200,
            best_value=200,
            best_action=ValuationAction.SELL,
            match_type="exact",
            confidence=1.0,
        )
        ov.set_current_loot(entry)
        assert ov._last_loot_label.styleSheet() == ""
        ov.set_loot_feedback("captured", "Scanned again!")
        assert ov._last_loot_label.styleSheet() == first_style
    finally:
        ov.close()


def test_price_fetcher_ignores_request_after_stop(tmp_path: Path) -> None:
    fetcher = BackgroundPriceFetcher(
        str(tmp_path / "pf.sqlite"),
        on_price=lambda: None,
    )
    fetcher.stop()
    fetcher.request("Bandages", "Outpost Zone")
    assert fetcher._thread is None
