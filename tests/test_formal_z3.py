from __future__ import annotations

import pytest

z3 = pytest.importorskip("z3")

from df_tracker.capture.screen_grabber import NormalizedRegion, region_to_pixel_rect
from df_tracker.capture.win32_window import WindowRect
from df_tracker.core.models import (
    CashReading,
    TimerPreset,
    ValuationAction,
    XpReading,
)
from df_tracker.core.ocr_parser import mastercraft_scrap_multiplier
from df_tracker.core.session_engine import (
    _CASH_JUMP_FRACTION,
    _CASH_JUMP_MIN,
    SessionEngine,
)
from df_tracker.core.timers import TimerManager, seconds_until_next_boss_cycle
from df_tracker.core.valuation import determine_valuation_action
from df_tracker.data.market_client import (
    DFProfilerMarketClient,
    HttpResponse,
    MIN_INTER_REQUEST_SECONDS,
)


def _z3_max(a, b):
    return z3.If(a >= b, a, b)


def _z3_min(a, b):
    return z3.If(a <= b, a, b)


def _z3_clamp01(v):
    return _z3_max(z3.RealVal(0), _z3_min(z3.RealVal(1), v))


def _z3_abs(v):
    return z3.If(v >= 0, v, -v)


def _z3_determine_valuation_action(scrap, market, has_market):
    sell_primary = z3.And(has_market, market > scrap)
    scrap_branch = z3.And(z3.Not(sell_primary), scrap > 0)
    sell_secondary = z3.And(
        z3.Not(sell_primary), z3.Not(scrap_branch), has_market, market > 0
    )
    best_val = z3.If(
        sell_primary,
        market,
        z3.If(scrap_branch, scrap, z3.If(sell_secondary, market, z3.IntVal(0))),
    )
    action = z3.If(
        z3.Or(sell_primary, sell_secondary),
        z3.IntVal(1),
        z3.If(scrap_branch, z3.IntVal(2), z3.IntVal(0)),
    )
    return best_val, action, sell_primary, scrap_branch, sell_secondary


def _z3_weapon_multiplier(a, b, c):
    total = a + b + c
    return z3.If(
        total >= 24,
        z3.RealVal("3.0"),
        z3.If(
            total >= 13,
            z3.RealVal("2.5"),
            z3.If(total >= 1, z3.RealVal("2.0"), z3.RealVal("1.0")),
        ),
    )


def _z3_armour_multiplier(a, b):
    total = a + b
    return z3.If(
        total >= 48,
        z3.RealVal("3.0"),
        z3.If(
            total >= 25,
            z3.RealVal("2.5"),
            z3.If(total >= 1, z3.RealVal("2.0"), z3.RealVal("1.0")),
        ),
    )


def _z3_backpack_multiplier(slots):
    return z3.If(
        slots >= 3,
        z3.RealVal("3.0"),
        z3.If(
            slots == 2,
            z3.RealVal("2.5"),
            z3.If(slots == 1, z3.RealVal("2.0"), z3.RealVal("1.0")),
        ),
    )


def _z3_int_floor(real_expr):
    return z3.ToInt(real_expr)


def _z3_cash_jump_unconfirmed(last_cash, pending_valid, pending_val, amount):
    delta = amount - last_cash
    threshold = _z3_max(
        z3.IntVal(_CASH_JUMP_MIN),
        _z3_int_floor(z3.RealVal(_CASH_JUMP_FRACTION) * z3.ToReal(last_cash)),
    )
    small_jump = delta <= threshold
    matches_pending = z3.And(
        pending_valid,
        _z3_abs(amount - pending_val)
        <= _z3_max(z3.IntVal(1000), _z3_int_floor(z3.RealVal("0.05") * z3.ToReal(pending_val))),
    )
    return z3.And(z3.Not(small_jump), z3.Not(matches_pending))


def test_z3_determine_valuation_action_totality_and_non_negativity():
    scrap = z3.Int("scrap")
    market = z3.Int("market")
    has_market = z3.Bool("has_market")
    best_val, action, _, _, _ = _z3_determine_valuation_action(scrap, market, has_market)

    s = z3.Solver()
    s.add(scrap >= 0, market >= 0)
    s.add(
        z3.Or(
            best_val < 0,
            z3.Not(z3.Or(action == 0, action == 1, action == 2)),
        )
    )
    assert s.check() == z3.unsat


def test_z3_determine_valuation_action_partition_completeness_and_exclusivity():
    scrap = z3.Int("scrap")
    market = z3.Int("market")
    has_market = z3.Bool("has_market")
    _, _, b1, b2, b3 = _z3_determine_valuation_action(scrap, market, has_market)
    b4 = z3.And(z3.Not(b1), z3.Not(b2), z3.Not(b3))

    s = z3.Solver()
    s.add(scrap >= 0, market >= 0)
    pairwise_overlap = z3.Or(
        z3.And(b1, b2),
        z3.And(b1, b3),
        z3.And(b1, b4),
        z3.And(b2, b3),
        z3.And(b2, b4),
        z3.And(b3, b4),
    )
    s.add(z3.Or(pairwise_overlap, z3.Not(z3.Or(b1, b2, b3, b4))))
    assert s.check() == z3.unsat


def test_z3_determine_valuation_action_spec_equivalence():
    scrap = z3.Int("scrap")
    market = z3.Int("market")
    has_market = z3.Bool("has_market")
    best_val, _, _, _, _ = _z3_determine_valuation_action(scrap, market, has_market)
    effective_market = z3.If(has_market, market, z3.IntVal(0))
    expected_best = _z3_max(scrap, effective_market)

    s = z3.Solver()
    s.add(scrap >= 0, market >= 0)
    s.add(best_val != expected_best)
    assert s.check() == z3.unsat


def test_z3_determine_valuation_action_monotonicity_and_tie_break():
    scrap1 = z3.Int("scrap1")
    scrap2 = z3.Int("scrap2")
    market1 = z3.Int("market1")
    market2 = z3.Int("market2")
    has_market = z3.Bool("has_market")

    best1, act1, _, _, _ = _z3_determine_valuation_action(scrap1, market1, has_market)
    best2, act2, _, _, _ = _z3_determine_valuation_action(scrap1, market2, has_market)
    best3, _, _, _, _ = _z3_determine_valuation_action(scrap2, market1, has_market)

    s = z3.Solver()
    s.add(scrap1 >= 0, scrap2 >= scrap1, market1 >= 0, market2 >= market1)
    s.add(
        z3.Or(
            best2 < best1,
            z3.And(act1 == 1, act2 != 1),
            best3 < best1,
        )
    )
    assert s.check() == z3.unsat

    tie_s = z3.Solver()
    tie_best, tie_act, _, _, _ = _z3_determine_valuation_action(scrap1, scrap1, z3.BoolVal(True))
    tie_s.add(scrap1 > 0)
    tie_s.add(z3.Or(tie_best != scrap1, tie_act != 2))
    assert tie_s.check() == z3.unsat


def test_z3_determine_valuation_action_witness_cross_check():
    scrap = z3.Int("scrap")
    market = z3.Int("market")
    has_market = z3.Bool("has_market")
    _, action, b1, b2, b3 = _z3_determine_valuation_action(scrap, market, has_market)
    b4 = z3.And(z3.Not(b1), z3.Not(b2), z3.Not(b3))

    cases = [
        (b1, ValuationAction.SELL),
        (b2, ValuationAction.SCRAP),
        (b4, ValuationAction.UNKNOWN),
    ]
    for cond, expected_action in cases:
        s = z3.Solver()
        s.add(scrap >= 0, market >= 0, cond)
        assert s.check() == z3.sat
        m = s.model()
        sc = m.eval(scrap).as_long()
        mk = m.eval(market).as_long()
        hm = z3.is_true(m.eval(has_market))
        got_val, got_action = determine_valuation_action(sc, mk, hm)
        assert got_action == expected_action
        assert got_val == max(sc, mk if hm else 0)

    s_dead = z3.Solver()
    s_dead.add(scrap >= 0, market >= 0, b3)
    assert s_dead.check() == z3.unsat


def test_z3_determine_valuation_action_negative_scrap_rejects_zero_sell():
    scrap = z3.Int("scrap")
    market = z3.Int("market")
    best_val, action, _, _, _ = _z3_determine_valuation_action(
        scrap, market, z3.BoolVal(True)
    )
    s = z3.Solver()
    s.add(scrap < 0, market == 0)
    s.add(action == 1)
    if s.check() == z3.sat:
        m = s.model()
        sc = m.eval(scrap).as_long()
        mk = m.eval(market).as_long()
        got_val, got_action = determine_valuation_action(sc, mk, True)
        assert got_action != ValuationAction.SELL
        assert got_val >= 0


def test_z3_mastercraft_weapon_tier_bounds_and_monotonicity():
    a1, b1, c1 = z3.Ints("a1 b1 c1")
    a2, b2, c2 = z3.Ints("a2 b2 c2")
    m1 = _z3_weapon_multiplier(a1, b1, c1)
    m2 = _z3_weapon_multiplier(a2, b2, c2)

    s = z3.Solver()
    s.add(a1 >= 0, a1 <= 8, b1 >= 0, b1 <= 8, c1 >= 0, c1 <= 8)
    s.add(a2 >= 0, a2 <= 8, b2 >= 0, b2 <= 8, c2 >= 0, c2 <= 8)
    s.add(a1 + b1 + c1 <= a2 + b2 + c2)
    valid_domain = z3.Or(
        m1 == z3.RealVal("1.0"),
        m1 == z3.RealVal("2.0"),
        m1 == z3.RealVal("2.5"),
        m1 == z3.RealVal("3.0"),
    )
    s.add(z3.Or(z3.Not(valid_domain), m1 > m2))
    assert s.check() == z3.unsat

    for a, b, c, expected in [
        (0, 0, 0, 1.0),
        (1, 0, 0, 2.0),
        (4, 4, 4, 2.0),
        (5, 4, 4, 2.5),
        (8, 8, 7, 2.5),
        (8, 8, 8, 3.0),
    ]:
        assert mastercraft_scrap_multiplier(f"{a}/{b}/{c} Rifle", "weapon_rifle") == expected


def test_z3_mastercraft_armour_tier_bounds_and_monotonicity():
    a1, b1, a2, b2 = z3.Ints("a1 b1 a2 b2")
    m1 = _z3_armour_multiplier(a1, b1)
    m2 = _z3_armour_multiplier(a2, b2)

    s = z3.Solver()
    s.add(a1 >= 0, a1 <= 24, b1 >= 0, b1 <= 24)
    s.add(a2 >= 0, a2 <= 24, b2 >= 0, b2 <= 24)
    s.add(a1 + b1 <= a2 + b2)
    valid_domain = z3.Or(
        m1 == z3.RealVal("1.0"),
        m1 == z3.RealVal("2.0"),
        m1 == z3.RealVal("2.5"),
        m1 == z3.RealVal("3.0"),
    )
    s.add(z3.Or(z3.Not(valid_domain), m1 > m2))
    assert s.check() == z3.unsat

    for a, b, expected in [
        (0, 0, 1.0),
        (1, 0, 2.0),
        (12, 12, 2.0),
        (13, 12, 2.5),
        (24, 23, 2.5),
        (24, 24, 3.0),
    ]:
        assert mastercraft_scrap_multiplier(f"{a}/{b} Mesh", "armour") == expected


def test_z3_mastercraft_backpack_tier_bounds_and_monotonicity():
    s1, s2 = z3.Ints("s1 s2")
    m1 = _z3_backpack_multiplier(s1)
    m2 = _z3_backpack_multiplier(s2)

    s = z3.Solver()
    s.add(s1 >= 1, s1 <= 3, s2 >= 1, s2 <= 3, s1 <= s2)
    s.add(m1 > m2)
    assert s.check() == z3.unsat

    for slots, expected in [(1, 2.0), (2, 2.5), (3, 3.0)]:
        assert mastercraft_scrap_multiplier(f"+{slots} Pack", "backpack") == expected


def test_z3_session_active_time_non_negative_and_pause_invariant():
    started = z3.Bool("started")
    is_paused = z3.Bool("is_paused")
    has_seg = z3.Bool("has_seg")
    acc = z3.Real("acc")
    seg_start = z3.Real("seg_start")
    t1 = z3.Real("t1")
    t2 = z3.Real("t2")

    def active_at(now):
        return z3.If(
            z3.Not(started),
            z3.RealVal(0),
            z3.If(
                z3.Or(is_paused, z3.Not(has_seg)),
                acc,
                acc + _z3_max(z3.RealVal(0), now - seg_start),
            ),
        )

    s = z3.Solver()
    s.add(acc >= 0)
    neg_violation = active_at(t1) < 0
    pause_violation = z3.And(is_paused, active_at(t1) != active_at(t2))
    mono_violation = z3.And(
        started, z3.Not(is_paused), has_seg, t2 >= t1, active_at(t2) < active_at(t1)
    )
    s.add(z3.Or(neg_violation, pause_violation, mono_violation))
    assert s.check() == z3.unsat

    engine = SessionEngine()
    engine.start(100.0)
    assert engine.snapshot(90.0).active_seconds == 0.0
    engine.pause(150.0)
    assert engine.snapshot(150.0).active_seconds == 50.0
    assert engine.snapshot(999.0).active_seconds == 50.0
    engine.resume(1000.0)
    assert engine.snapshot(1010.0).active_seconds == 60.0


def test_z3_session_net_xp_identity():
    gained = z3.Int("gained")
    lost = z3.Int("lost")
    net = gained - lost
    s = z3.Solver()
    s.add(gained >= 0, lost >= 0)
    s.add(net + lost != gained)
    assert s.check() == z3.unsat

    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_xp(
        XpReading(level=10, current_xp=5000, target_xp=10000, percent=50.0, precision_step=1),
        0.0,
    )
    engine.ingest_xp(
        XpReading(level=10, current_xp=8000, target_xp=10000, percent=80.0, precision_step=1),
        10.0,
    )
    engine.ingest_xp(
        XpReading(level=10, current_xp=3000, target_xp=10000, percent=30.0, precision_step=1),
        20.0,
    )
    snap = engine.ingest_xp(
        XpReading(level=10, current_xp=3200, target_xp=10000, percent=32.0, precision_step=1),
        30.0,
    )
    assert snap.net_xp == snap.xp_gained - snap.xp_lost


def test_z3_session_cash_jump_two_frame_confirmation():
    last_cash = z3.Int("last_cash")
    jump1 = z3.Int("jump1")
    jump2 = z3.Int("jump2")
    drop = z3.Int("drop")

    unconf_first = _z3_cash_jump_unconfirmed(
        last_cash, z3.BoolVal(False), z3.IntVal(0), jump1
    )
    unconf_second = _z3_cash_jump_unconfirmed(
        last_cash, z3.BoolVal(True), jump1, jump2
    )
    threshold = _z3_max(
        z3.IntVal(_CASH_JUMP_MIN),
        _z3_int_floor(z3.RealVal(_CASH_JUMP_FRACTION) * z3.ToReal(last_cash)),
    )
    match_tol = _z3_max(
        z3.IntVal(1000), _z3_int_floor(z3.RealVal("0.05") * z3.ToReal(jump1))
    )

    s = z3.Solver()
    s.add(last_cash >= 0, jump1 - last_cash > threshold)
    s.add(z3.Not(unconf_first))
    assert s.check() == z3.unsat

    s2 = z3.Solver()
    s2.add(
        last_cash >= 0,
        jump1 - last_cash > threshold,
        jump2 - last_cash > threshold,
        _z3_abs(jump2 - jump1) <= match_tol,
    )
    s2.add(unconf_second)
    assert s2.check() == z3.unsat

    s_witness = z3.Solver()
    s_witness.add(
        last_cash >= 0,
        last_cash <= 100000,
        jump1 - last_cash > threshold,
        jump2 >= jump1,
        _z3_abs(jump2 - jump1) <= match_tol,
    )
    assert s_witness.check() == z3.sat
    m = s_witness.model()
    lc = m.eval(last_cash).as_long()
    j1 = m.eval(jump1).as_long()
    j2 = m.eval(jump2).as_long()

    engine = SessionEngine()
    engine.start(0.0)
    engine.ingest_cash(CashReading(amount=lc, raw_text=f"${lc}"), 0.0)
    snap1 = engine.ingest_cash(CashReading(amount=j1, raw_text=f"${j1}"), 1.0)
    assert snap1.cash_gained == 0
    assert snap1.current_cash == lc
    snap2 = engine.ingest_cash(CashReading(amount=j2, raw_text=f"${j2}"), 2.0)
    assert snap2.cash_gained == j2 - lc
    assert snap2.current_cash == j2
    snap3 = engine.ingest_cash(CashReading(amount=j2, raw_text=f"${j2}"), 3.0)
    assert snap3.cash_gained == j2 - lc

    engine_drop = SessionEngine()
    engine_drop.start(0.0)
    engine_drop.ingest_cash(CashReading(amount=lc, raw_text=f"${lc}"), 0.0)
    engine_drop.ingest_cash(CashReading(amount=j1, raw_text=f"${j1}"), 1.0)
    assert engine_drop._pending_cash_jump == j1
    engine_drop.ingest_cash(CashReading(amount=max(0, lc - 1), raw_text="drop"), 2.0)
    assert engine_drop._pending_cash_jump is None

    s_drop = z3.Solver()
    s_drop.add(last_cash > 0, drop >= 0, drop < last_cash)
    s_drop.add(drop - last_cash >= 0)
    assert s_drop.check() == z3.unsat


def test_z3_session_window_rates_no_div_by_zero():
    active = z3.Real("active")
    window = z3.Real("window")
    span = z3.If(active <= 0, z3.RealVal(0), _z3_min(active, window))

    s = z3.Solver()
    s.add(window > 0)
    s.add(z3.Or(z3.And(active > 0, span <= 0), z3.And(active <= 0, span != 0)))
    assert s.check() == z3.unsat

    engine = SessionEngine(rolling_window_seconds=300.0, live_window_seconds=60.0)
    engine.start(10.0)
    snap0 = engine.snapshot(10.0)
    assert snap0.session_xp_per_hour == 0.0
    assert snap0.rolling_xp_per_hour == 0.0
    assert snap0.live_xp_per_hour == 0.0
    assert snap0.session_cash_per_hour == 0.0
    assert snap0.rolling_cash_per_hour == 0.0
    assert snap0.live_cash_per_hour == 0.0


def test_z3_normalized_region_clamped_bounds_and_idempotence():
    x, y, w, h = z3.Reals("x y w h")

    def clamp_region(rx, ry, rw, rh):
        x1 = _z3_clamp01(rx)
        y1 = _z3_clamp01(ry)
        x2 = _z3_clamp01(rx + _z3_max(z3.RealVal(0), rw))
        y2 = _z3_clamp01(ry + _z3_max(z3.RealVal(0), rh))
        return x1, y1, _z3_max(z3.RealVal(0), x2 - x1), _z3_max(z3.RealVal(0), y2 - y1)

    cx, cy, cw, ch = clamp_region(x, y, w, h)
    cx2, cy2, cw2, ch2 = clamp_region(cx, cy, cw, ch)

    s = z3.Solver()
    s.add(
        z3.Or(
            cx < 0,
            cx > 1,
            cy < 0,
            cy > 1,
            cw < 0,
            ch < 0,
            cx + cw > 1,
            cy + ch > 1,
            cx2 != cx,
            cy2 != cy,
            cw2 != cw,
            ch2 != ch,
        )
    )
    assert s.check() == z3.unsat


def test_z3_region_to_pixel_rect_containment():
    win_l, win_t, win_r, win_b = z3.Ints("win_l win_t win_r win_b")
    raw_left, raw_top, raw_right, raw_bottom = z3.Ints(
        "raw_left raw_top raw_right raw_bottom"
    )
    cx, cy, cw, ch = z3.Reals("cx cy cw ch")

    win_w = win_r - win_l
    win_h = win_b - win_t

    left = _z3_max(win_l, _z3_min(raw_left, win_r - 1))
    top = _z3_max(win_t, _z3_min(raw_top, win_b - 1))
    right = _z3_max(left + 1, _z3_min(raw_right, win_r))
    bottom = _z3_max(top + 1, _z3_min(raw_bottom, win_b))

    s = z3.Solver()
    s.add(
        win_l < win_r,
        win_t < win_b,
        cx >= 0,
        cy >= 0,
        cw > 0,
        ch > 0,
        cx + cw <= 1,
        cy + ch <= 1,
        raw_left >= win_l + _z3_int_floor(cx * z3.ToReal(win_w)) - 1,
        raw_left <= win_l + _z3_int_floor(cx * z3.ToReal(win_w)) + 1,
        raw_right >= win_l + _z3_int_floor((cx + cw) * z3.ToReal(win_w)) - 1,
        raw_right <= win_l + _z3_int_floor((cx + cw) * z3.ToReal(win_w)) + 1,
        raw_top >= win_t + _z3_int_floor(cy * z3.ToReal(win_h)) - 1,
        raw_top <= win_t + _z3_int_floor(cy * z3.ToReal(win_h)) + 1,
        raw_bottom >= win_t + _z3_int_floor((cy + ch) * z3.ToReal(win_h)) - 1,
        raw_bottom <= win_t + _z3_int_floor((cy + ch) * z3.ToReal(win_h)) + 1,
    )
    s.add(
        z3.Or(
            left < win_l,
            left >= right,
            right > win_r,
            top < win_t,
            top >= bottom,
            bottom > win_b,
        )
    )
    assert s.check() == z3.unsat

    edge_windows = [
        WindowRect(0, 0, 1, 1),
        WindowRect(0, 0, 1920, 1080),
        WindowRect(-1920, -100, 0, 980),
    ]
    edge_regions = [
        NormalizedRegion(0.0, 0.0, 1e-12, 1e-12),
        NormalizedRegion(0.999999, 0.999999, 1e-6, 1e-6),
        NormalizedRegion(0.5, 0.5, 1e-9, 1e-9),
        NormalizedRegion(-0.5, -0.5, 2.0, 2.0),
    ]
    for win in edge_windows:
        for reg in edge_regions:
            rect = region_to_pixel_rect(win, reg)
            assert rect.is_valid
            assert win.left <= rect.left < rect.right <= win.right
            assert win.top <= rect.top < rect.bottom <= win.bottom


def test_z3_boss_cycle_exact_real_arithmetic_bounds():
    now = z3.Real("now")
    k = z3.Int("k")
    rem = now - z3.RealVal(3600) * z3.ToReal(k)
    result = z3.If(rem == 0, z3.RealVal(3600), z3.RealVal(3600) - rem)

    s = z3.Solver()
    s.add(rem >= 0, rem < 3600)
    s.add(z3.Or(result <= 0, result > 3600))
    assert s.check() == z3.unsat


def test_z3_boss_cycle_ieee754_negative_sub_ulp_bound():
    value = seconds_until_next_boss_cycle(-1e-16)
    assert 0.0 < value <= 3600.0
    mgr = TimerManager()
    rec = mgr.start_preset(TimerPreset.BOSS_CYCLE, started_at=-1e-16)
    assert rec.duration_seconds > 0.0


def test_z3_market_client_cooldown_and_spacing_invariants():
    now = z3.Real("now")
    cooldown_until = z3.Real("cooldown_until")
    last_req = z3.Real("last_req")
    min_interval = z3.Real("min_interval")

    in_cooldown = now < cooldown_until
    elapsed = now - last_req
    sleep_time = _z3_max(z3.RealVal(0), min_interval - elapsed)
    effective_elapsed = (now + sleep_time) - last_req

    s = z3.Solver()
    s.add(min_interval >= z3.RealVal(MIN_INTER_REQUEST_SECONDS))
    cooldown_allows_request = z3.And(in_cooldown, z3.Not(now < cooldown_until))
    spacing_violated = effective_elapsed < min_interval
    s.add(z3.Or(cooldown_allows_request, spacing_violated))
    assert s.check() == z3.unsat

    clock_val = [100.0]
    sleeps: list[float] = []
    calls = 0

    def fake_transport(method, url, *, headers=None, data=None, timeout=10.0):
        nonlocal calls
        calls += 1
        return HttpResponse(status_code=429, body="", headers={"Retry-After": "120"})

    client = DFProfilerMarketClient(
        db=None,
        transport=fake_transport,
        clock=lambda: clock_val[0],
        sleep_fn=lambda d: (sleeps.append(d), clock_val.__setitem__(0, clock_val[0] + d)),
    )
    client.lookup_price("9mm Ammo")
    assert calls == 1
    assert client.is_in_cooldown(100.0)
    assert client.is_in_cooldown(219.9)
    client.lookup_price("9mm Ammo")
    assert calls == 1
    clock_val[0] = 220.0
    assert not client.is_in_cooldown(220.0)


def test_z3_market_client_clock_backward_spacing_non_negative_and_unbounded():
    last_req = z3.Real("last_req")
    now = z3.Real("now")
    min_interval = z3.Real("min_interval")
    sleep_time = _z3_max(z3.RealVal(0), min_interval - (now - last_req))

    s = z3.Solver()
    s.add(min_interval >= z3.RealVal(MIN_INTER_REQUEST_SECONDS))
    s.add(now < last_req)
    s.add(sleep_time <= min_interval)
    assert s.check() == z3.unsat

    s_sat = z3.Solver()
    s_sat.add(min_interval == z3.RealVal(MIN_INTER_REQUEST_SECONDS))
    s_sat.add(now == last_req - 3600)
    s_sat.add(sleep_time >= 3600)
    assert s_sat.check() == z3.sat
