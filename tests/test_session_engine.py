import csv
import pytest

from df_tracker.core.models import (
    CashReading,
    HudSource,
    LootEventRecord,
    OutpostSidebarReading,
    XpReading,
)
from df_tracker.core.session_engine import SessionEngine
from df_tracker.data.database import Database


def _xp(level: int, current: int, target: int, step: int = 1_000) -> XpReading:
    pct = round((current / target) * 100.0, 2)
    return XpReading(
        level=level,
        current_xp=current,
        target_xp=target,
        percent=pct,
        precision_step=step,
        source=HudSource.INNER_CITY,
    )


def test_session_engine_tracks_active_duration_rates_boost_and_level_up_eta():
    engine = SessionEngine(boost_multiplier=1.5)
    engine.start(timestamp=1_000.0)
    engine.ingest_xp(_xp(179, 5_000_000, 7_000_000), timestamp=1_000.0)
    engine.ingest_xp(_xp(179, 5_150_000, 7_000_000), timestamp=1_300.0)

    engine.pause(timestamp=1_300.0)
    engine.ingest_xp(_xp(179, 5_200_000, 7_000_000), timestamp=1_600.0)
    engine.resume(timestamp=1_900.0)
    engine.ingest_xp(_xp(179, 5_300_000, 7_000_000), timestamp=2_200.0)

    snap = engine.snapshot(timestamp=2_200.0)

    assert snap.active_seconds == pytest.approx(600.0)
    assert snap.is_paused is False
    assert snap.level == 179
    assert snap.current_xp == 5_300_000
    assert snap.target_xp == 7_000_000
    assert snap.xp_gained == 300_000
    assert snap.xp_lost == 0
    assert snap.net_xp == 300_000
    assert snap.boost_multiplier == pytest.approx(1.5)
    assert snap.session_xp_per_hour == pytest.approx(1_800_000.0)
    assert snap.base_xp_per_hour == pytest.approx(1_200_000.0)
    assert snap.level_up_eta_seconds == pytest.approx(3_400.0)


def test_session_engine_rolling_five_minute_xp_rate_across_pause():
    engine = SessionEngine(boost_multiplier=2.0)
    engine.start(timestamp=0.0)
    engine.ingest_xp(_xp(100, 1_000_000, 5_000_000), timestamp=0.0)
    engine.ingest_xp(_xp(100, 1_100_000, 5_000_000), timestamp=300.0)

    engine.pause(timestamp=300.0)
    engine.resume(timestamp=900.0)

    engine.ingest_xp(_xp(100, 1_200_000, 5_000_000), timestamp=1_050.0)
    engine.ingest_xp(_xp(100, 1_350_000, 5_000_000), timestamp=1_200.0)

    snap = engine.snapshot(timestamp=1_200.0)

    assert snap.active_seconds == pytest.approx(600.0)
    assert snap.xp_gained == 350_000
    assert snap.session_xp_per_hour == pytest.approx(2_100_000.0)
    assert snap.rolling_xp_per_hour == pytest.approx(3_000_000.0)
    assert snap.base_xp_per_hour == pytest.approx(1_050_000.0)
    assert snap.rolling_base_xp_per_hour == pytest.approx(1_500_000.0)


def test_session_engine_level_up_rollover_and_level_glitch_rejection():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_xp(_xp(179, 6_800_000, 7_000_000), timestamp=0.0)

    engine.ingest_xp(_xp(178, 6_900_000, 6_900_000), timestamp=30.0)
    engine.ingest_xp(_xp(779, 100_000, 7_000_000), timestamp=45.0)

    engine.ingest_xp(_xp(180, 150_000, 7_500_000), timestamp=180.0)
    snap = engine.snapshot(timestamp=180.0)

    assert snap.level == 180
    assert snap.current_xp == 150_000
    assert snap.target_xp == 7_500_000
    assert snap.xp_gained == 350_000
    assert snap.xp_lost == 0
    assert snap.net_xp == 350_000
    assert snap.deaths == 0
    assert snap.level_ups == 1
    assert snap.session_xp_per_hour == pytest.approx(7_000_000.0)


def test_session_engine_ignores_single_frame_xp_drop_and_inconsistent_glitches():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_xp(_xp(179, 5_000_000, 7_000_000), timestamp=0.0)
    engine.ingest_xp(_xp(179, 5_100_000, 7_000_000), timestamp=60.0)

    engine.ingest_xp(_xp(179, 4_200_000, 7_000_000), timestamp=62.0)
    mid = engine.snapshot(timestamp=62.0)
    assert mid.xp_lost == 0
    assert mid.deaths == 0
    assert mid.current_xp == 5_100_000

    engine.ingest_xp(_xp(179, 5_120_000, 7_000_000), timestamp=64.0)
    recovered = engine.snapshot(timestamp=64.0)
    assert recovered.xp_gained == 120_000
    assert recovered.xp_lost == 0
    assert recovered.deaths == 0

    engine.ingest_xp(_xp(179, 1_000_000, 7_000_000), timestamp=66.0)
    engine.ingest_xp(_xp(179, 3_600_000, 7_000_000), timestamp=68.0)
    inconsistent = engine.snapshot(timestamp=68.0)
    assert inconsistent.xp_lost == 0
    assert inconsistent.deaths == 0
    assert inconsistent.current_xp == 5_120_000


def test_session_engine_commits_confirmed_two_frame_xp_death_penalty():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_xp(_xp(179, 5_000_000, 7_000_000), timestamp=0.0)
    engine.ingest_xp(_xp(179, 5_200_000, 7_000_000), timestamp=180.0)

    engine.ingest_xp(_xp(179, 4_800_000, 7_000_000), timestamp=182.0)
    assert engine.snapshot(timestamp=182.0).xp_lost == 0

    engine.ingest_xp(_xp(179, 4_800_000, 7_000_000), timestamp=184.0)
    after_death = engine.snapshot(timestamp=184.0)
    assert after_death.xp_gained == 200_000
    assert after_death.xp_lost == 400_000
    assert after_death.net_xp == -200_000
    assert after_death.deaths == 1
    assert after_death.current_xp == 4_800_000
    assert after_death.level_up_eta_seconds is None

    engine.ingest_xp(_xp(179, 5_300_000, 7_000_000), timestamp=360.0)
    final = engine.snapshot(timestamp=360.0)
    assert final.xp_gained == 700_000
    assert final.xp_lost == 400_000
    assert final.net_xp == 300_000
    assert final.deaths == 1
    assert final.session_xp_per_hour == pytest.approx(3_000_000.0)
    assert final.level_up_eta_seconds == pytest.approx(2_040.0)


def test_session_engine_cash_gains_glitch_filtering_and_confirmed_banking_drop():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_cash(CashReading(amount=10_000), timestamp=0.0)
    engine.ingest_cash(CashReading(amount=11_000), timestamp=150.0)
    engine.ingest_cash(CashReading(amount=12_500), timestamp=300.0)

    engine.ingest_cash(CashReading(amount=1_250), timestamp=310.0)
    glitch_mid = engine.snapshot(timestamp=310.0)
    assert glitch_mid.current_cash == 12_500
    assert glitch_mid.cash_gained == 2_500

    engine.ingest_cash(CashReading(amount=13_000), timestamp=320.0)
    after_glitch = engine.snapshot(timestamp=320.0)
    assert after_glitch.current_cash == 13_000
    assert after_glitch.cash_gained == 3_000

    engine.ingest_cash(CashReading(amount=2_000), timestamp=330.0)
    engine.ingest_cash(CashReading(amount=8_000), timestamp=332.0)
    inconsistent_drop = engine.snapshot(timestamp=332.0)
    assert inconsistent_drop.current_cash == 13_000
    assert inconsistent_drop.cash_gained == 3_000

    engine.ingest_cash(CashReading(amount=0), timestamp=340.0)
    assert engine.snapshot(timestamp=340.0).current_cash == 13_000
    engine.ingest_cash(CashReading(amount=0), timestamp=342.0)
    after_bank = engine.snapshot(timestamp=342.0)
    assert after_bank.current_cash == 0
    assert after_bank.cash_gained == 3_000

    engine.ingest_cash(CashReading(amount=4_500), timestamp=600.0)
    final = engine.snapshot(timestamp=600.0)
    assert final.current_cash == 4_500
    assert final.cash_gained == 7_500
    assert final.session_cash_per_hour == pytest.approx(45_000.0)
    assert final.rolling_cash_per_hour == pytest.approx(60_000.0)


def test_session_engine_ingests_outpost_sidebar_and_loot_totals():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_outpost_sidebar(
        OutpostSidebarReading(
            level=179,
            current_xp=5_000_000,
            target_xp=7_000_000,
            percent=71.43,
            cash=1_000,
            exp_boost_percent=50,
            boost_multiplier=1.5,
            outpost_under_attack=False,
        ),
        timestamp=0.0,
    )
    engine.ingest_outpost_sidebar(
        OutpostSidebarReading(
            level=179,
            current_xp=5_300_000,
            target_xp=7_000_000,
            percent=75.71,
            cash=2_500,
            exp_boost_percent=50,
            boost_multiplier=1.5,
            outpost_under_attack=True,
        ),
        timestamp=360.0,
    )
    engine.record_loot(scrap_value=12_000, market_value=28_500)

    snap = engine.snapshot(timestamp=360.0)
    assert snap.xp_gained == 300_000
    assert snap.boost_multiplier == pytest.approx(1.5)
    assert snap.session_xp_per_hour == pytest.approx(3_000_000.0)
    assert snap.base_xp_per_hour == pytest.approx(2_000_000.0)
    assert snap.cash_gained == 1_500
    assert snap.session_cash_per_hour == pytest.approx(15_000.0)
    assert snap.loot_scrap_total == 12_000
    assert snap.loot_market_total == 28_500


def test_end_to_end_session_demo_persists_reloads_and_exports_csv(tmp_path):
    engine = SessionEngine(boost_multiplier=1.5)
    engine.start(timestamp=10_000.0)
    engine.ingest_xp(_xp(179, 6_500_000, 7_000_000), timestamp=10_000.0)
    engine.ingest_cash(CashReading(amount=10_000), timestamp=10_000.0)

    engine.ingest_xp(_xp(179, 6_700_000, 7_000_000), timestamp=10_120.0)
    engine.ingest_cash(CashReading(amount=12_000), timestamp=10_120.0)

    engine.ingest_xp(_xp(179, 5_100_000, 7_000_000), timestamp=10_122.0)
    engine.ingest_cash(CashReading(amount=1_200), timestamp=10_122.0)

    engine.ingest_xp(_xp(179, 6_800_000, 7_000_000), timestamp=10_180.0)
    engine.ingest_cash(CashReading(amount=14_000), timestamp=10_180.0)

    engine.ingest_xp(_xp(179, 6_400_000, 7_000_000), timestamp=10_240.0)
    engine.ingest_xp(_xp(179, 6_400_000, 7_000_000), timestamp=10_242.0)

    engine.ingest_cash(CashReading(amount=0), timestamp=10_250.0)
    engine.ingest_cash(CashReading(amount=0), timestamp=10_252.0)

    engine.ingest_xp(_xp(180, 300_000, 7_500_000), timestamp=10_600.0)
    engine.ingest_cash(CashReading(amount=5_000), timestamp=10_600.0)
    engine.record_loot(scrap_value=14_000, market_value=36_000, timestamp=10_600.0)

    snap = engine.snapshot(timestamp=10_600.0)
    assert snap.active_seconds == pytest.approx(600.0)
    assert snap.level == 180
    assert snap.xp_gained == 1_200_000
    assert snap.xp_lost == 400_000
    assert snap.net_xp == 800_000
    assert snap.deaths == 1
    assert snap.level_ups == 1
    assert snap.session_xp_per_hour == pytest.approx(4_800_000.0)
    assert snap.base_xp_per_hour == pytest.approx(3_200_000.0)
    assert snap.rolling_xp_per_hour == pytest.approx(10_800_000.0)
    assert snap.cash_gained == 9_000
    assert snap.session_cash_per_hour == pytest.approx(54_000.0)
    assert snap.rolling_cash_per_hour == pytest.approx(60_000.0)
    assert snap.level_up_eta_seconds == pytest.approx(5_400.0)

    db_path = tmp_path / "demo.db"
    sessions_csv = tmp_path / "sessions.csv"
    loot_csv = tmp_path / "loot.csv"

    with Database(db_path) as db:
        saved = db.create_session(
            engine.to_session_record(
                ended_at=10_600.0, tag="Demo Grind", notes="Full sequence"
            )
        )
        assert saved.id is not None
        db.add_sample(engine.to_sample_record(session_id=saved.id, timestamp=10_600.0))
        db.add_loot_event(
            LootEventRecord(
                session_id=saved.id,
                timestamp=10_600.0,
                raw_ocr_text="Found: AA-12",
                item_name="AA-12",
                kind="item",
                quantity=1,
                scrap_value=14_000,
                market_value=36_000,
                best_action="SELL",
            )
        )

    with Database(db_path) as db_reloaded:
        reloaded = db_reloaded.get_session(saved.id)
        assert reloaded == saved
        assert reloaded.start_level == 179
        assert reloaded.end_level == 180
        assert len(db_reloaded.list_samples(saved.id)) == 1
        assert len(db_reloaded.list_loot_events(saved.id)) == 1
        db_reloaded.export_sessions_csv(sessions_csv)
        db_reloaded.export_loot_log_csv(saved.id, loot_csv)

    assert sessions_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    assert loot_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    with sessions_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        exported_sessions = list(csv.DictReader(handle))
    assert len(exported_sessions) == 1
    assert int(exported_sessions[0]["net_xp"]) == 800_000
    assert int(exported_sessions[0]["cash_gained"]) == 9_000
    assert int(exported_sessions[0]["loot_scrap_total"]) == 14_000
    assert int(exported_sessions[0]["loot_market_total"]) == 36_000


def test_session_engine_auto_starts_validates_boost_and_handles_post_death_gain():
    with pytest.raises(ValueError):
        SessionEngine(boost_multiplier=0.0)

    engine = SessionEngine()
    with pytest.raises(ValueError):
        engine.set_boost_multiplier(-1.0)

    engine.ingest_xp(_xp(50, 100_000, 250_000, step=1), timestamp=500.0)
    engine.pause(timestamp=560.0)
    engine.pause(timestamp=590.0)
    assert engine.snapshot(timestamp=600.0).active_seconds == pytest.approx(60.0)
    assert engine.snapshot(timestamp=600.0).is_paused is True

    engine.resume(timestamp=650.0)
    engine.resume(timestamp=660.0)
    engine.ingest_xp(_xp(50, 120_000, 250_000, step=1), timestamp=710.0)

    engine.ingest_xp(_xp(50, 90_000, 250_000, step=1), timestamp=712.0)
    engine.ingest_xp(_xp(50, 92_000, 250_000, step=1), timestamp=714.0)
    snap = engine.snapshot(timestamp=714.0)
    assert snap.xp_gained == 22_000
    assert snap.xp_lost == 30_000
    assert snap.net_xp == -8_000
    assert snap.deaths == 1
    assert snap.current_xp == 92_000

    engine.start(timestamp=2_000.0)
    fresh = engine.snapshot(timestamp=2_000.0)
    assert fresh.active_seconds == pytest.approx(0.0)
    assert fresh.xp_gained == 0
    assert fresh.xp_lost == 0
    assert fresh.deaths == 0
    assert fresh.level is None








@pytest.mark.parametrize("spike", [100_000, 110_000, 70_000])
def test_single_frame_upward_cash_spike_does_not_inflate_cash_gained(spike: int):
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    for second, amount in enumerate((10_000, spike, 10_000, 10_400), start=1):
        engine.ingest_cash(CashReading(amount=amount), timestamp=float(second))

    snap = engine.snapshot(timestamp=5.0)
    assert (snap.current_cash, snap.cash_gained) == (10_400, 400)


def test_large_cash_gain_is_credited_in_full_once_a_second_frame_agrees():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    for second, amount in enumerate((10_000, 100_000, 100_750), start=1):
        engine.ingest_cash(CashReading(amount=amount), timestamp=float(second))

    snap = engine.snapshot(timestamp=4.0)
    assert (snap.current_cash, snap.cash_gained) == (100_750, 90_750)


def test_two_disagreeing_cash_spikes_are_both_rejected():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    for second, amount in enumerate((10_000, 100_000, 710_000, 10_000), start=1):
        engine.ingest_cash(CashReading(amount=amount), timestamp=float(second))

    snap = engine.snapshot(timestamp=5.0)
    assert (snap.current_cash, snap.cash_gained) == (10_000, 0)


def test_drop_and_spike_confirmations_do_not_carry_over_between_directions():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    for second, amount in enumerate((50_000, 500_000, 1_000, 500_000, 50_000), start=1):
        engine.ingest_cash(CashReading(amount=amount), timestamp=float(second))

    snap = engine.snapshot(timestamp=6.0)
    assert (snap.current_cash, snap.cash_gained) == (50_000, 0)


def _sidebar(percent: int) -> OutpostSidebarReading:
    return OutpostSidebarReading(
        level=179,
        current_xp=5_000_000,
        target_xp=7_000_000,
        percent=71.43,
        cash=1_000,
        exp_boost_percent=percent,
        boost_multiplier=1.0 + percent / 100.0,
    )


def test_sidebar_without_boost_line_preserves_manual_multiplier():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.set_boost_multiplier(2.0)
    for second in range(1, 20):
        engine.ingest_outpost_sidebar(_sidebar(0), timestamp=float(second))
    assert engine.snapshot(timestamp=20.0).boost_multiplier == pytest.approx(2.0)


def test_detected_boost_survives_a_missed_line_then_reverts_to_manual_when_it_ends():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.set_boost_multiplier(2.0)
    engine.ingest_outpost_sidebar(_sidebar(50), timestamp=1.0)
    assert engine.snapshot(timestamp=1.0).boost_multiplier == pytest.approx(1.5)

    engine.ingest_outpost_sidebar(_sidebar(0), timestamp=2.0)
    assert engine.snapshot(timestamp=2.0).boost_multiplier == pytest.approx(1.5)

    for second in range(3, 9):
        engine.ingest_outpost_sidebar(_sidebar(0), timestamp=float(second))
    assert engine.snapshot(timestamp=9.0).boost_multiplier == pytest.approx(2.0)


def test_banked_xp_counts_toward_rates_and_levelling_up_does_not_double_count_it():
    engine = SessionEngine()
    engine.start(timestamp=0.0)
    engine.ingest_xp(_xp(184, 6_900_000, 7_000_000), timestamp=0.0)
    engine.ingest_xp(_xp(184, 21_500_000, 7_000_000), timestamp=60.0)
    banked = engine.snapshot(timestamp=60.0)
    assert banked.xp_gained == 14_600_000
    assert banked.level_up_eta_seconds == 0.0

    engine.ingest_xp(_xp(185, 14_500_000, 7_100_000), timestamp=120.0)
    after = engine.snapshot(timestamp=120.0)
    assert (after.level, after.level_ups, after.xp_gained) == (185, 1, 14_600_000)


def test_session_engine_validation_and_negative_cash_and_window_resizing():
    with pytest.raises(ValueError):
        SessionEngine(rolling_window_seconds=0.0)
    with pytest.raises(ValueError):
        SessionEngine(live_window_seconds=-5.0)

    engine = SessionEngine(rolling_window_seconds=120.0, live_window_seconds=30.0)
    assert engine.boost_multiplier == 1.0
    assert engine.live_window_seconds == 30.0
    assert engine.rolling_window_seconds == 120.0
    with pytest.raises(ValueError):
        engine.set_live_window_seconds(0.0)
    with pytest.raises(ValueError):
        engine.set_rolling_window_seconds(0.0)

    engine.start(timestamp=0.0)
    engine.ingest_cash(-500, timestamp=1.0)
    assert engine.snapshot(timestamp=1.0).current_cash is None

    engine.ingest_cash(1_000, timestamp=10.0)
    engine.ingest_cash(1_500, timestamp=20.0)
    engine.set_live_window_seconds(15.0)
    engine.set_rolling_window_seconds(60.0)
    assert engine._window_totals(0.0, 60.0) == (0, 0, 0.0)
    assert engine._window_totals(39.0, 20.0)[1] == 500
    assert engine._window_totals(40.0, 20.0)[1] == 0
    assert engine._window_totals(10.0, 20.0)[1] == 500

    engine.pause(timestamp=25.0)
    engine.observe_boost(2.0)
    assert engine.boost_multiplier == 1.0
    engine.ingest_cash(2_000, timestamp=30.0)
    assert engine.snapshot(timestamp=30.0).cash_gained == 500
