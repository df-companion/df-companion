from __future__ import annotations

import pytest


class FakeClock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_timer_manager_supports_all_one_click_presets_and_dynamic_boss_cycle():
    from df_tracker.core.models import TimerPreset
    from df_tracker.core.timers import TimerManager, seconds_until_next_boss_cycle

    base_hour = 1_700_002_800.0
    assert base_hour % 3600.0 == 0.0

    clock = FakeClock(base_hour + 900.0)
    manager = TimerManager(clock=clock)

    t1h = manager.start_preset(TimerPreset.BOOST_1H)
    t2h = manager.start_preset(TimerPreset.BOOST_2H)
    t3h = manager.start_preset(TimerPreset.BOOST_3H)
    tdrug = manager.start_preset(TimerPreset.DRUG_BUFF)
    toa = manager.start_preset(TimerPreset.OUTPOST_ATTACK)
    tboss = manager.start_preset(TimerPreset.BOSS_CYCLE)

    assert t1h.duration_seconds == 3_600.0
    assert t2h.duration_seconds == 7_200.0
    assert t3h.duration_seconds == 10_800.0
    assert tdrug.duration_seconds == 1_800.0
    assert toa.duration_seconds == 900.0
    assert tboss.duration_seconds == 2_700.0
    assert tboss.expires_at == base_hour + 3_600.0

    assert seconds_until_next_boss_cycle(base_hour) == 3_600.0
    assert seconds_until_next_boss_cycle(base_hour + 3_555.0) == 45.0

    next_up = manager.next_expiring()
    assert next_up is not None
    assert next_up.timer.id == toa.id
    assert next_up.remaining_seconds == 900.0


def test_timer_manager_custom_timers_and_validation():
    from df_tracker.core.timers import TimerManager

    clock = FakeClock(10_000.0)
    manager = TimerManager(clock=clock)

    custom = manager.add_custom_timer("Secronom Bunker Run", 1_200.0)
    assert custom.id is not None
    assert custom.name == "Secronom Bunker Run"
    assert custom.category == "custom"
    assert custom.duration_seconds == 1_200.0
    assert custom.expires_at == 11_200.0

    with pytest.raises(ValueError):
        manager.add_custom_timer("", 600.0)
    with pytest.raises(ValueError):
        manager.add_custom_timer("Invalid", 0.0)
    with pytest.raises(ValueError):
        manager.add_custom_timer("Negative", -30.0)

    assert manager.remove_timer(custom.id) is True
    assert manager.get_active_states() == []


def test_timer_manager_emits_300s_60s_and_0s_alerts_at_most_once_per_timer():
    from df_tracker.core.models import TimerPreset
    from df_tracker.core.timers import TimerManager

    clock = FakeClock(20_000.0)
    manager = TimerManager(clock=clock)
    timer = manager.start_preset(TimerPreset.OUTPOST_ATTACK)

    assert manager.tick() == []

    clock.advance(599.0)
    assert manager.tick() == []

    clock.advance(1.0)
    alerts_5m = manager.tick()
    assert len(alerts_5m) == 1
    assert alerts_5m[0].timer_id == timer.id
    assert alerts_5m[0].threshold_seconds == 300
    assert alerts_5m[0].label == "5m"

    clock.advance(10.0)
    assert manager.tick() == []

    clock.advance(230.0)
    alerts_1m = manager.tick()
    assert len(alerts_1m) == 1
    assert alerts_1m[0].threshold_seconds == 60
    assert alerts_1m[0].label == "1m"

    clock.advance(20.0)
    assert manager.tick() == []

    clock.advance(40.0)
    alerts_exp = manager.tick()
    assert len(alerts_exp) == 1
    assert alerts_exp[0].threshold_seconds == 0
    assert alerts_exp[0].label == "expired"

    clock.advance(10.0)
    assert manager.tick() == []
    assert manager.get_active_states() == []


def test_timer_manager_short_timer_does_not_emit_already_passed_thresholds():
    from df_tracker.core.timers import TimerManager

    clock = FakeClock(30_000.0)
    manager = TimerManager(clock=clock)
    manager.add_custom_timer("Short Buff", 45.0)

    assert manager.tick() == []

    clock.advance(45.0)
    alerts = manager.tick()
    assert [a.threshold_seconds for a in alerts] == [0]


def test_timer_manager_persists_state_and_alert_flags_across_sqlite_restarts(tmp_path):
    from df_tracker.core.models import TimerPreset
    from df_tracker.core.timers import TimerManager
    from df_tracker.data.database import Database

    db_path = tmp_path / "timers.db"
    clock = FakeClock(50_000.0)

    with Database(db_path) as db:
        manager = TimerManager(db=db, clock=clock)
        boost = manager.start_preset(TimerPreset.BOOST_1H)
        assert boost.id is not None

        clock.advance(3_305.0)
        alerts_before_restart = manager.tick()
        assert [a.threshold_seconds for a in alerts_before_restart] == [300]

    clock.advance(95.0)
    with Database(db_path) as db_reloaded:
        reloaded = TimerManager(db=db_reloaded, clock=clock)
        states = reloaded.get_active_states()
        assert len(states) == 1
        assert states[0].timer.id == boost.id
        assert states[0].remaining_seconds == 200.0

        assert reloaded.tick() == []

        clock.advance(145.0)
        alerts_1m = reloaded.tick()
        assert [a.threshold_seconds for a in alerts_1m] == [60]

    clock.advance(60.0)
    with Database(db_path) as db_final:
        final_manager = TimerManager(db=db_final, clock=clock)
        alerts_expired = final_manager.tick()
        assert [a.threshold_seconds for a in alerts_expired] == [0]
        assert final_manager.tick() == []
        assert final_manager.get_active_states() == []


def test_timer_manager_reset_timer_and_empty_next_expiring():
    from df_tracker.core.models import TimerPreset
    from df_tracker.core.timers import TimerManager

    clock = FakeClock(1_700_002_800.0 + 300.0)
    mgr = TimerManager(clock=clock)
    assert mgr.next_expiring() is None
    assert mgr.reset_timer(999) is None
    assert mgr.reload() == []

    custom = mgr.add_custom_timer("Buff", 600.0)
    assert custom.id is not None
    clock.advance(500.0)
    reset_custom = mgr.reset_timer(custom.id)
    assert reset_custom is not None
    assert reset_custom.expires_at == clock() + 600.0

    boss = mgr.start_preset(TimerPreset.BOSS_CYCLE)
    assert boss.id is not None
    clock.advance(100.0)
    reset_boss = mgr.reset_timer(boss.id)
    assert reset_boss is not None
    assert reset_boss.expires_at == 1_700_002_800.0 + 3_600.0


def test_perf_monitor_tracks_ocr_ui_spikes_and_formats_compact(monkeypatch):
    import df_tracker.core.perf_monitor as pm

    wall = [100.0]
    cpu = [10.0]
    monkeypatch.setattr(pm.time, "perf_counter", lambda: wall[0])
    monkeypatch.setattr(pm.time, "process_time", lambda: cpu[0])

    monitor = pm.PerfMonitor(window_size=10, ui_spike_ms=50.0, ocr_spike_ms=800.0)
    assert monitor.record_ocr_ms(200.0) is False
    assert monitor.record_ocr_ms(950.0) is True
    assert monitor.record_ui_ms(10.0) is False
    assert monitor.record_ui_ms(75.0) is True

    wall[0] = 102.0
    cpu[0] = 10.5
    snap = monitor.snapshot()
    assert snap.last_ocr_ms == 950.0
    assert snap.max_ocr_ms == 950.0
    assert snap.last_ui_ms == 75.0
    assert snap.max_ui_ms == 75.0
    assert snap.spike_count == 2
    assert snap.cpu_percent > 0.0
    compact = monitor.format_compact()
    assert "App CPU:" in compact
    assert "Spikes: 2" in compact

    calm = pm.PerfMonitor(window_size=10, ui_spike_ms=50.0, ocr_spike_ms=800.0)
    calm.record_ocr_ms(120.0, elapsed_seconds=10.0, memory_mb=95.0)
    calm.record_ui_ms(4.0, elapsed_seconds=10.0, memory_mb=95.0)
    sample = calm.sample_tick(12.0, memory_mb=96.0)
    assert sample.is_app_spike is False
    assert sample.verdict == pm.VERDICT_NOT_APP
    lag_event = calm.mark_external_lag(15.0, memory_mb=97.0)
    assert lag_event.verdict == pm.VERDICT_NOT_APP
    assert "RAM 97 MB" in lag_event.detail
    assert len(calm.history()) == 1
    assert len(calm.spikes()) == 1
    calm.clear_history()
    assert calm.history() == []
    assert calm.spikes() == []
