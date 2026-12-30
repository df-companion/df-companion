from __future__ import annotations

import re
import string

from hypothesis import given, settings, strategies as st
import numpy as np

from df_tracker.capture.screen_grabber import (
    NormalizedRegion,
    frame_diff_score,
    region_to_pixel_rect,
)
from df_tracker.capture.win32_window import WindowRect
from df_tracker.core.models import (
    CatalogItem,
    LootKind,
    LootReading,
    SampleRecord,
    ValuationAction,
    XpReading,
    HudSource,
    LootEventRecord,
)
from df_tracker.core.ocr_parser import (
    mastercraft_scrap_multiplier,
    parse_cash,
    parse_exp_boost,
    parse_inner_city_xp,
    parse_loot_popup,
    parse_outpost_sidebar,
)
from df_tracker.core.session_engine import SessionEngine
from df_tracker.core.timers import TimerManager, seconds_until_next_boss_cycle
from df_tracker.core.valuation import (
    ValuationEngine,
    determine_valuation_action,
    money_per_hour_history,
)
from df_tracker.data.item_catalog import ItemCatalog, _levenshtein_distance
from df_tracker.data.market_client import parse_dfprofiler_batch_prices
from df_tracker.data.price_snapshot import zone_to_slug
from scripts.build_price_snapshot import (
    HIGH_VOLATILITY_CATEGORIES,
    _prioritize_categories,
)

PROP_SETTINGS = settings(max_examples=75, deadline=None)


def _fmt_comma(value: int) -> str:
    return f"{value:,}"


@PROP_SETTINGS
@given(st.text(max_size=120))
def test_ocr_parsers_never_raise_on_arbitrary_text(text: str) -> None:
    parse_cash(text)
    parse_inner_city_xp(text)
    parse_loot_popup(text)
    parse_exp_boost(text)
    parse_outpost_sidebar(text)
    mult = mastercraft_scrap_multiplier(text)
    assert mult in {1.0, 2.0, 2.5, 3.0}


@PROP_SETTINGS
@given(
    amount=st.integers(min_value=0, max_value=999_999_999),
    style=st.sampled_from(["dollar", "cash_dollar", "money_colon", "dot_grouped", "misread_5"]),
)
def test_parse_cash_round_trips_non_negative_formats(amount: int, style: str) -> None:
    if style == "dollar":
        raw = f"${amount:,}"
    elif style == "cash_dollar":
        raw = f"Cash: ${amount:,}"
    elif style == "money_colon":
        raw = f"Money: ${amount}"
    elif style == "dot_grouped":
        raw = "Cash: $" + f"{amount:,}".replace(",", ".")
    else:
        raw = f"Cash: 5{amount:,}"
    parsed = parse_cash(raw)
    assert parsed is not None
    assert parsed.amount == amount


@PROP_SETTINGS
@given(
    amount=st.integers(min_value=1, max_value=999_999_999),
    prefix=st.sampled_from(["-$", "Cash: -$", "Cash: -", "Money: -"]),
)
def test_parse_cash_rejects_negative_amounts(amount: int, prefix: str) -> None:
    assert parse_cash(f"{prefix}{amount:,}") is None


@PROP_SETTINGS
@given(
    level=st.integers(min_value=1, max_value=415),
    target_k=st.integers(min_value=10, max_value=50_000),
    ratio=st.floats(min_value=0.0, max_value=3.5, allow_nan=False, allow_infinity=False),
    use_pipe=st.booleans(),
)
def test_parse_inner_city_xp_round_trips_k_format(
    level: int, target_k: int, ratio: float, use_pipe: bool
) -> None:
    current_k = int(round(target_k * ratio))
    pct = int(round((current_k / target_k) * 100.0))
    sep = "|" if use_pipe else "/"
    raw = f"LVL {level}: {current_k:,}K {sep} {target_k:,}K ({pct}%)"
    reading = parse_inner_city_xp(raw)
    assert reading is not None
    assert reading.level == level
    assert reading.current_xp == current_k * 1_000
    assert reading.target_xp == target_k * 1_000


@PROP_SETTINGS
@given(
    level=st.integers(min_value=1, max_value=415),
    target_k=st.integers(min_value=100, max_value=50_000),
    offset=st.integers(min_value=5, max_value=50),
)
def test_parse_inner_city_xp_rejects_divergent_percent(
    level: int, target_k: int, offset: int
) -> None:
    current_k = target_k // 2
    bad_pct = 50 + offset
    raw = f"LVL {level}: {current_k:,}K / {target_k:,}K ({bad_pct}%)"
    assert parse_inner_city_xp(raw) is None


@PROP_SETTINGS
@given(amount=st.integers(min_value=1, max_value=5_000_000))
def test_parse_loot_popup_round_trips_cash(amount: int) -> None:
    reading = parse_loot_popup(f"ITEM FOUND\n${amount:,}\nWill you take it?\nYES [E]")
    assert reading is not None
    assert reading.kind == LootKind.CASH
    assert reading.cash_amount == amount


@PROP_SETTINGS
@given(
    item=st.sampled_from(["Bandages", "Whiskey", "Iron Pipe", "Penicillin", "Hotdogs"]),
    qty=st.integers(min_value=1, max_value=999),
    fmt=st.sampled_from(["lead_x", "trail_x", "paren"]),
    color=st.sampled_from(["", "(Black) ", "[Red] "]),
)
def test_parse_loot_popup_round_trips_item_and_quantity(
    item: str, qty: int, fmt: str, color: str
) -> None:
    base = f"{color}{item}"
    if fmt == "lead_x":
        body = f"{qty}x {base}"
    elif fmt == "trail_x":
        body = f"{base} x{qty}"
    else:
        body = f"{base} ({qty})"
    reading = parse_loot_popup(f"ITEM FOUND\n{body}\nYES [E]")
    assert reading is not None
    assert reading.kind == LootKind.ITEM
    assert reading.quantity == qty
    assert reading.item_name is not None
    assert item.lower() in reading.item_name.lower()


@PROP_SETTINGS
@given(
    a=st.integers(min_value=0, max_value=8),
    b=st.integers(min_value=0, max_value=8),
    c=st.integers(min_value=0, max_value=8),
)
def test_mastercraft_weapon_multiplier_tiers(a: int, b: int, c: int) -> None:
    total = a + b + c
    if total == 0:
        expected = 1.0
    elif total <= 12:
        expected = 2.0
    elif total <= 23:
        expected = 2.5
    else:
        expected = 3.0
    assert mastercraft_scrap_multiplier(f"{a}/{b}/{c} AA-12", category="weapon_shotgun") == expected


@PROP_SETTINGS
@given(
    a=st.integers(min_value=0, max_value=24),
    b=st.integers(min_value=0, max_value=24),
)
def test_mastercraft_armour_multiplier_tiers(a: int, b: int) -> None:
    total = a + b
    if total == 0:
        expected = 1.0
    elif total <= 24:
        expected = 2.0
    elif total <= 47:
        expected = 2.5
    else:
        expected = 3.0
    assert mastercraft_scrap_multiplier(f"{a}/{b} Mesh", category="armour") == expected


@PROP_SETTINGS
@given(slots=st.integers(min_value=1, max_value=3))
def test_mastercraft_backpack_multiplier_tiers(slots: int) -> None:
    expected = {1: 2.0, 2: 2.5, 3: 3.0}[slots]
    assert mastercraft_scrap_multiplier(f"+{slots} Mastercrafted Backpack", category="backpack") == expected


@PROP_SETTINGS
@given(name=st.text(alphabet=string.ascii_letters + " -", min_size=1, max_size=24))
def test_godcrafted_always_yields_triple_scrap(name: str) -> None:
    assert mastercraft_scrap_multiplier(f"Godcrafted {name}") == 3.0


@PROP_SETTINGS
@given(pct=st.integers(min_value=1, max_value=500))
def test_parse_exp_boost_round_trips_percent(pct: int) -> None:
    parsed = parse_exp_boost(f"+{pct}% EXP Boost")
    assert parsed is not None
    assert parsed.exp_boost_percent == pct
    assert parsed.boost_multiplier == round(1.0 + pct / 100.0, 4)


@PROP_SETTINGS
@given(
    ops=st.lists(
        st.tuples(
            st.floats(min_value=0.1, max_value=45.0, allow_nan=False, allow_infinity=False),
            st.sampled_from(["xp_gain", "cash_gain", "pause", "resume", "resize_live"]),
            st.integers(min_value=0, max_value=5_000),
        ),
        min_size=1,
        max_size=40,
    )
)
def test_session_engine_invariants_hold_over_sequences(
    ops: list[tuple[float, str, int]],
) -> None:
    engine = SessionEngine(boost_multiplier=1.5, rolling_window_seconds=300.0, live_window_seconds=60.0)
    t = 1_000.0
    engine.start(t)
    cur_xp = 1_000
    cur_cash = 1_000
    engine.ingest_xp(
        XpReading(
            level=10,
            current_xp=cur_xp,
            target_xp=100_000,
            percent=1.0,
            precision_step=1,
            source=HudSource.INNER_CITY,
        ),
        timestamp=t,
    )
    engine.ingest_cash(cur_cash, timestamp=t)

    for dt, op, value in ops:
        t += dt
        was_paused = engine.is_paused
        prev_active = engine.snapshot(t).active_seconds
        if op == "xp_gain":
            cur_xp += value
            pct = (cur_xp / 100_000) * 100.0
            engine.ingest_xp(
                XpReading(
                    level=10,
                    current_xp=cur_xp,
                    target_xp=100_000,
                    percent=pct,
                    precision_step=1,
                    source=HudSource.INNER_CITY,
                ),
                timestamp=t,
            )
        elif op == "cash_gain":
            cur_cash += value
            engine.ingest_cash(cur_cash, timestamp=t)
        elif op == "pause":
            engine.pause(t)
        elif op == "resume":
            engine.resume(t)
        elif op == "resize_live":
            engine.set_live_window_seconds(float(max(10, value % 240 + 10)))

        snap = engine.snapshot(t)
        assert snap.net_xp == snap.xp_gained - snap.xp_lost
        assert snap.active_seconds >= 0.0
        assert snap.xp_gained >= 0
        assert snap.xp_lost >= 0
        assert snap.cash_gained >= 0
        assert snap.deaths >= 0
        if was_paused and op != "resume":
            assert snap.active_seconds == prev_active

        active_now = engine._active_seconds_at(t)
        roll_cutoff = active_now - engine.rolling_window_seconds
        live_cutoff = active_now - engine.live_window_seconds
        expected_roll_xp = sum(ev[1] for ev in engine._events if ev[0] > roll_cutoff)
        expected_roll_cash = sum(ev[2] for ev in engine._events if ev[0] > roll_cutoff)
        expected_live_xp = sum(ev[1] for ev in engine._events if ev[0] > live_cutoff)
        expected_live_cash = sum(ev[2] for ev in engine._events if ev[0] > live_cutoff)
        actual_roll_xp, actual_roll_cash, _ = engine._window_totals(active_now, engine.rolling_window_seconds)
        actual_live_xp, actual_live_cash, _ = engine._window_totals(active_now, engine.live_window_seconds)
        assert actual_roll_xp == expected_roll_xp
        assert actual_roll_cash == expected_roll_cash
        assert actual_live_xp == expected_live_xp
        assert actual_live_cash == expected_live_cash


@PROP_SETTINGS
@given(
    scrap=st.integers(min_value=0, max_value=1_000_000),
    market=st.integers(min_value=0, max_value=1_000_000),
    has_market=st.booleans(),
)
def test_determine_valuation_action_invariants(
    scrap: int, market: int, has_market: bool
) -> None:
    best_val, action = determine_valuation_action(scrap, market, has_market)
    assert best_val >= 0
    assert best_val == max(scrap, market if has_market else 0)
    if not has_market:
        assert action != ValuationAction.SELL


@PROP_SETTINGS
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("item"), st.integers(min_value=1, max_value=10), st.integers(min_value=0, max_value=5000)),
            st.tuples(st.just("cash"), st.integers(min_value=1, max_value=5000), st.just(0)),
            st.tuples(st.just("remove"), st.integers(min_value=0, max_value=10), st.just(0)),
            st.tuples(st.just("verify"), st.integers(min_value=0, max_value=10), st.just(0)),
            st.tuples(st.just("recalc"), st.just(0), st.just(0)),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_valuation_engine_summary_matches_bruteforce(ops: list[tuple[str, int, int]]) -> None:
    prices: dict[str, int] = {"Bandages": 500}
    catalog = ItemCatalog(
        items=[
            CatalogItem(name="Bandages", normalized_name="bandages", category="medical", scrap_value=100)
        ]
    )
    engine = ValuationEngine(catalog=catalog, price_lookup=lambda n: prices.get(n))

    for kind, arg1, arg2 in ops:
        if kind == "item":
            prices["Bandages"] = arg2
            engine.add_loot_reading(
                LootReading(kind=LootKind.ITEM, item_name="Bandages", quantity=arg1, cash_amount=0, raw_text="Bandages")
            )
        elif kind == "cash":
            engine.add_loot_reading(
                LootReading(kind=LootKind.CASH, item_name=None, quantity=1, cash_amount=arg1, raw_text=f"${arg1}")
            )
        elif kind == "remove" and engine.entries_view:
            engine.remove_entry(arg1 % len(engine.entries_view))
        elif kind == "verify" and engine.entries_view:
            engine.mark_entry_verified(arg1 % len(engine.entries_view))
        elif kind == "recalc":
            engine.recalculate_all()

        summary = engine.summary()
        entries = engine.entries_view
        assert summary.cash_total == sum(e.cash_value for e in entries if e.kind == LootKind.CASH.value)
        assert summary.scrap_total == sum(e.scrap_value for e in entries if e.kind != LootKind.CASH.value)
        assert summary.market_sell_total == sum(e.market_value for e in entries if e.kind != LootKind.CASH.value)
        assert summary.best_loot_total == sum(
            max(e.scrap_value, e.market_value) for e in entries if e.kind != LootKind.CASH.value
        )
        assert summary.best_combined_total == summary.cash_total + summary.best_loot_total
        assert summary.item_count == sum(1 for e in entries if e.kind != LootKind.CASH.value)
        assert summary.cash_drop_count == sum(1 for e in entries if e.kind == LootKind.CASH.value)


@PROP_SETTINGS
@given(
    samples=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=3600.0, allow_nan=False, allow_infinity=False),
            st.integers(min_value=0, max_value=50_000),
        ),
        max_size=20,
    ),
    loot=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=3600.0, allow_nan=False, allow_infinity=False),
            st.booleans(),
            st.integers(min_value=0, max_value=50_000),
        ),
        max_size=20,
    ),
)
def test_money_per_hour_history_non_negative_and_aligned(
    samples: list[tuple[float, int]],
    loot: list[tuple[float, bool, int]],
) -> None:
    t = 0.0
    sample_records = []
    for active, cash in samples:
        t += active
        sample_records.append(
            SampleRecord(
                session_id=1,
                timestamp=t,
                active_seconds=active,
                level=1,
                current_xp=0,
                target_xp=100,
                xp_gained=0,
                xp_lost=0,
                net_xp=0,
                session_xp_per_hour=0.0,
                rolling_xp_per_hour=0.0,
                cash=cash,
                cash_gained=cash,
                session_cash_per_hour=0.0,
                rolling_cash_per_hour=0.0,
            )
        )
    loot_records = [
        LootEventRecord(
            session_id=1,
            timestamp=ts,
            raw_ocr_text="loot",
            item_name="Cash" if is_cash else "Item",
            kind=LootKind.CASH.value if is_cash else LootKind.ITEM.value,
            quantity=1,
            cash_value=val if is_cash else 0,
            scrap_value=0 if is_cash else val,
            market_value=0,
            best_action="CASH" if is_cash else "SCRAP",
            confidence=1.0,
        )
        for ts, is_cash, val in loot
    ]
    history = money_per_hour_history(sample_records, loot_records)
    assert len(history) == len(sample_records)
    for sample, rate in zip(sample_records, history):
        assert rate >= 0.0
        if sample.active_seconds == 0.0:
            assert rate == 0.0


@PROP_SETTINGS
@given(now=st.floats(min_value=0.0, max_value=2_000_000_000.0, allow_nan=False, allow_infinity=False))
def test_seconds_until_next_boss_cycle_bounds(now: float) -> None:
    rem = seconds_until_next_boss_cycle(now)
    assert 0.0 < rem <= 3600.0
    mod = (now + rem) % 3600.0
    assert min(mod, 3600.0 - mod) < 1e-4


@PROP_SETTINGS
@given(
    duration=st.floats(min_value=1.0, max_value=7200.0, allow_nan=False, allow_infinity=False),
    steps=st.lists(
        st.floats(min_value=0.0, max_value=900.0, allow_nan=False, allow_infinity=False),
        min_size=1,
        max_size=25,
    ),
)
def test_timer_manager_never_emits_duplicate_threshold_alerts(
    duration: float, steps: list[float]
) -> None:
    now = 1_000.0
    mgr = TimerManager(clock=lambda: now)
    mgr.add_custom_timer("Buff", duration_seconds=duration, started_at=now)
    seen: set[str] = set()
    for dt in steps:
        now += dt
        alerts = mgr.tick(now=now)
        for alert in alerts:
            assert alert.label not in seen
            seen.add(alert.label)
        for state in mgr.get_active_states(now=now):
            assert state.remaining_seconds >= 0.0


@PROP_SETTINGS
@given(
    a=st.text(alphabet="abcd12", max_size=10),
    b=st.text(alphabet="abcd12", max_size=10),
    c=st.text(alphabet="abcd12", max_size=10),
)
def test_levenshtein_metric_axioms(a: str, b: str, c: str) -> None:
    assert _levenshtein_distance(a, a) == 0
    assert _levenshtein_distance(a, b) == _levenshtein_distance(b, a)
    assert _levenshtein_distance(a, c) <= _levenshtein_distance(a, b) + _levenshtein_distance(b, c)


@PROP_SETTINGS
@given(
    win_l=st.integers(min_value=-500, max_value=500),
    win_t=st.integers(min_value=-500, max_value=500),
    win_w=st.integers(min_value=10, max_value=3840),
    win_h=st.integers(min_value=10, max_value=2160),
    x=st.floats(min_value=-0.5, max_value=1.5, allow_nan=False, allow_infinity=False),
    y=st.floats(min_value=-0.5, max_value=1.5, allow_nan=False, allow_infinity=False),
    w=st.floats(min_value=-0.2, max_value=1.5, allow_nan=False, allow_infinity=False),
    h=st.floats(min_value=-0.2, max_value=1.5, allow_nan=False, allow_infinity=False),
)
def test_region_to_pixel_rect_stays_within_window_bounds(
    win_l: int,
    win_t: int,
    win_w: int,
    win_h: int,
    x: float,
    y: float,
    w: float,
    h: float,
) -> None:
    win = WindowRect(left=win_l, top=win_t, right=win_l + win_w, bottom=win_t + win_h)
    region = NormalizedRegion(x=x, y=y, w=w, h=h)
    clamped = region.clamped()
    rect = region_to_pixel_rect(win, region)
    if clamped.w > 0.0 and clamped.h > 0.0:
        assert rect.is_valid
        assert win.left <= rect.left < rect.right <= win.right
        assert win.top <= rect.top < rect.bottom <= win.bottom
    else:
        assert not rect.is_valid


@PROP_SETTINGS
@given(
    shape=st.tuples(st.integers(min_value=1, max_value=16), st.integers(min_value=1, max_value=16)),
    seed_a=st.integers(min_value=0, max_value=10_000),
    seed_b=st.integers(min_value=0, max_value=10_000),
)
def test_frame_diff_score_is_bounded_reflexive_and_symmetric(
    shape: tuple[int, int], seed_a: int, seed_b: int
) -> None:
    a = np.random.default_rng(seed_a).integers(0, 256, size=shape, dtype=np.uint8)
    b = np.random.default_rng(seed_b).integers(0, 256, size=shape, dtype=np.uint8)
    assert frame_diff_score(a, a) == 0.0
    dab = frame_diff_score(a, b)
    dba = frame_diff_score(b, a)
    assert 0.0 <= dab <= 1.0
    assert abs(dab - dba) < 1e-9


@PROP_SETTINGS
@given(zone=st.text(max_size=60))
def test_zone_to_slug_produces_safe_slug(zone: str) -> None:
    slug = zone_to_slug(zone)
    assert slug
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug)


@PROP_SETTINGS
@given(
    cats=st.lists(
        st.sampled_from(sorted(HIGH_VOLATILITY_CATEGORIES) + ["armour", "headwear", "weapon_rifle", "weapon_melee"]),
        min_size=1,
        max_size=14,
        unique=True,
    ),
    ages=st.lists(st.floats(min_value=0.0, max_value=100_000.0, allow_nan=False, allow_infinity=False), min_size=14, max_size=14),
)
def test_prioritize_categories_permutation_and_never_fetched_first(
    cats: list[str], ages: list[float]
) -> None:
    now = 200_000.0
    ts_map = {cat: (0.0 if age == 0.0 else now - age) for cat, age in zip(cats, ages)}
    ordered = _prioritize_categories(cats, ts_map, now=now)
    assert sorted(ordered) == sorted(cats)
    seen_fetched = False
    for cat in ordered:
        if ts_map[cat] <= 0.0:
            assert not seen_fetched
        else:
            seen_fetched = True


@PROP_SETTINGS
@given(
    listings=st.lists(
        st.tuples(
            st.sampled_from(["Bandages", "Whiskey", "Iron Pipe"]),
            st.integers(min_value=1, max_value=100_000),
            st.integers(min_value=1, max_value=100),
        ),
        min_size=1,
        max_size=15,
    )
)
def test_parse_dfprofiler_batch_prices_bounds(listings: list[tuple[str, int, int]]) -> None:
    payload: dict[str, object] = {"tradelist_maxresults": len(listings)}
    for idx, (name, price, qty) in enumerate(listings):
        payload[f"tradelist_{idx}_itemname"] = name
        payload[f"tradelist_{idx}_price"] = price
        payload[f"tradelist_{idx}_quantity"] = qty
    result = parse_dfprofiler_batch_prices(payload)
    assert result
    for min_price, avg_price, count in result.values():
        assert 1 <= min_price <= avg_price
        assert count >= 1
