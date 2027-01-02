from __future__ import annotations

from dataclasses import replace
import io
import json
import math
from pathlib import Path
import tempfile
import zipfile

from hypothesis import HealthCheck, given, settings, strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, initialize, invariant, rule
import pytest

from df_tracker.core.diagnostics import (
    _default_redactions,
    build_bug_report_zip_bytes,
    sanitize_text,
    sanitize_value,
)
from df_tracker.core.models import (
    CashReading,
    CatalogItem,
    HudSource,
    LootKind,
    LootReading,
    OcrAliasRecord,
    TimerPreset,
    TimerRecord,
    ValuationAction,
    XpReading,
)
from df_tracker.core.ocr_parser import (
    is_mastercrafted_loot,
    mastercraft_scrap_multiplier,
    parse_cash,
    parse_exp_boost,
    parse_inner_city_boost,
    parse_inner_city_xp,
    parse_loot_popup,
    parse_outpost_sidebar,
)
from df_tracker.core.perf_monitor import PerfMonitor, VERDICT_APP_SPIKE, VERDICT_NOT_APP
from df_tracker.core.session_engine import (
    SessionEngine,
    _BOOST_MISSES_TO_CLEAR,
    _CASH_JUMP_FRACTION,
    _CASH_JUMP_MIN,
)
from df_tracker.core.timers import (
    PRESET_DEFINITIONS,
    THRESHOLD_1M_SECONDS,
    THRESHOLD_5M_SECONDS,
    TimerManager,
    seconds_until_next_boss_cycle,
)
from df_tracker.core.tracer import SpanTracer
from df_tracker.core.valuation import ValuationEngine, determine_valuation_action
from df_tracker.data.item_catalog import ItemCatalog, normalize_alias_key, normalize_item_key

STATEFUL_SETTINGS = settings(
    max_examples=50,
    stateful_step_count=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
PARSER_SETTINGS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
COMMON_SETTINGS = settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


class _InMemoryTimerStore:
    def __init__(self) -> None:
        self._rows: dict[int, TimerRecord] = {}
        self._next_id = 1

    def create_timer(self, timer: TimerRecord) -> TimerRecord:
        saved = replace(timer, id=self._next_id)
        self._next_id += 1
        self._rows[saved.id] = saved
        return saved

    def list_timers(self, active_only: bool = False) -> list[TimerRecord]:
        items = list(self._rows.values())
        if active_only:
            items = [t for t in items if t.is_active]
        return list(items)

    def update_timer(self, timer: TimerRecord) -> bool:
        if timer.id is None or timer.id not in self._rows:
            return False
        self._rows[timer.id] = timer
        return True

    def delete_timer(self, timer_id: int) -> bool:
        return self._rows.pop(timer_id, None) is not None


class _InMemoryAliasStore:
    def __init__(self) -> None:
        self._rows: dict[str, OcrAliasRecord] = {}

    def upsert_ocr_alias(
        self, raw_text: str, canonical_name: str, timestamp: float | None = None
    ) -> OcrAliasRecord:
        key = normalize_alias_key(raw_text)
        ts = 0.0 if timestamp is None else float(timestamp)
        prev = self._rows.get(key)
        rec = OcrAliasRecord(
            raw_text=key,
            canonical_name=canonical_name,
            created_at=prev.created_at if prev else ts,
            updated_at=ts,
        )
        self._rows[key] = rec
        return rec

    def list_ocr_aliases(self) -> list[OcrAliasRecord]:
        return list(self._rows.values())

    def delete_ocr_alias(self, raw_text: str) -> bool:
        key = normalize_alias_key(raw_text)
        return self._rows.pop(key, None) is not None


def _base_catalog_items() -> list[CatalogItem]:
    return [
        CatalogItem("Beta Merc", "betamerc", "weapon_rifle", 5000),
        CatalogItem("Alpha Bull", "alphabull", "weapon_pistol", 1200),
        CatalogItem("Steel Jacket", "steeljacket", "armour", 3000),
        CatalogItem("Large Backpack", "largebackpack", "backpack", 2500),
        CatalogItem("Leather Coat", "leathercoat", "clothing_coat", 400),
        CatalogItem("Rifle Ammo", "rifleammo", "ammo", 100),
        CatalogItem("Bandages", "bandages", "medical", 250),
        CatalogItem("Christmas Stocking 2024", "christmasstocking2024", "misc", 1000),
        CatalogItem("Christmas Stocking 2025", "christmasstocking2025", "misc", 1000),
        CatalogItem("Model 500", "model500", "weapon_pistol", 900),
        CatalogItem("Model 800", "model800", "weapon_pistol", 900),
    ]


class _SessionOracle:
    def __init__(
        self,
        boost_multiplier: float = 1.0,
        rolling_window_seconds: float = 300.0,
        live_window_seconds: float = 60.0,
    ) -> None:
        self.boost_multiplier = float(boost_multiplier)
        self.manual_boost_multiplier = float(boost_multiplier)
        self.boost_detected = False
        self.boost_misses = 0
        self.rolling_window_seconds = float(rolling_window_seconds)
        self.live_window_seconds = float(live_window_seconds)
        self.reset()

    def reset(self) -> None:
        self.started_at: float | None = None
        self.segment_started_at: float | None = None
        self.active_accumulated = 0.0
        self.is_paused = False
        self.start_level: int | None = None
        self.last_xp: XpReading | None = None
        self.pending_xp_drop: XpReading | None = None
        self.pending_level: int | None = None
        self.xp_gained = 0
        self.xp_lost = 0
        self.deaths = 0
        self.level_ups = 0
        self.last_cash: int | None = None
        self.pending_cash_drop: int | None = None
        self.pending_cash_jump: int | None = None
        self.cash_gained = 0
        self.events: list[tuple[float, int, int]] = []

    def start(self, now: float) -> None:
        self.reset()
        self.started_at = now
        self.segment_started_at = now

    def pause(self, now: float) -> None:
        if self.started_at is None or self.is_paused:
            return
        if self.segment_started_at is not None:
            self.active_accumulated += max(0.0, now - self.segment_started_at)
        self.segment_started_at = None
        self.is_paused = True

    def resume(self, now: float) -> None:
        if self.started_at is None or not self.is_paused:
            return
        self.segment_started_at = now
        self.is_paused = False

    def active_seconds_at(self, now: float) -> float:
        if self.started_at is None:
            return 0.0
        if self.is_paused or self.segment_started_at is None:
            return self.active_accumulated
        return self.active_accumulated + max(0.0, now - self.segment_started_at)

    def _record_event(self, active_time: float, xp_delta: int = 0, cash_gain: int = 0) -> None:
        if xp_delta == 0 and cash_gain == 0:
            return
        if self.events and self.events[-1][0] == active_time:
            t, px, pc = self.events[-1]
            self.events[-1] = (t, px + xp_delta, pc + cash_gain)
        else:
            self.events.append((active_time, xp_delta, cash_gain))
        max_window = max(self.live_window_seconds, self.rolling_window_seconds)
        cutoff = active_time - max_window
        self.events = [ev for ev in self.events if ev[0] > cutoff]

    def set_boost_multiplier(self, multiplier: float) -> None:
        self.boost_multiplier = float(multiplier)
        self.manual_boost_multiplier = float(multiplier)
        self.boost_detected = False
        self.boost_misses = 0

    def observe_boost(self, multiplier: float | None) -> None:
        if self.is_paused:
            return
        if multiplier is not None and multiplier > 0:
            self.boost_multiplier = float(multiplier)
            self.boost_detected = True
            self.boost_misses = 0
        elif self.boost_detected:
            self.boost_misses += 1
            if self.boost_misses >= _BOOST_MISSES_TO_CLEAR:
                self.boost_multiplier = self.manual_boost_multiplier
                self.boost_detected = False

    def ingest_xp(self, reading: XpReading, now: float) -> None:
        if self.started_at is None:
            self.start(now)
        if self.is_paused:
            return
        active_now = self.active_seconds_at(now)
        if self.last_xp is None:
            self.start_level = reading.level
            self.last_xp = reading
            return
        last = self.last_xp
        if reading.level == last.level:
            self.pending_level = None
            delta = reading.current_xp - last.current_xp
            if -reading.precision_step < delta < 0:
                self.pending_xp_drop = None
            elif delta >= 0:
                self.pending_xp_drop = None
                self.xp_gained += delta
                self._record_event(active_now, xp_delta=delta)
                self.last_xp = reading
            else:
                if self.pending_xp_drop is None:
                    self.pending_xp_drop = reading
                else:
                    tol = max(
                        reading.precision_step,
                        self.pending_xp_drop.precision_step,
                        int(0.02 * max(last.target_xp, 1)),
                    )
                    if abs(reading.current_xp - self.pending_xp_drop.current_xp) > tol:
                        self.pending_xp_drop = reading
                    else:
                        if reading.current_xp > self.pending_xp_drop.current_xp:
                            loss = last.current_xp - self.pending_xp_drop.current_xp
                            post = reading.current_xp - self.pending_xp_drop.current_xp
                            self.xp_lost += loss
                            self.xp_gained += post
                            self._record_event(active_now, xp_delta=post - loss)
                        else:
                            loss = last.current_xp - reading.current_xp
                            self.xp_lost += loss
                            self._record_event(active_now, xp_delta=-loss)
                        self.deaths += 1
                        self.last_xp = reading
                        self.pending_xp_drop = None
        else:
            is_next = reading.level == last.level + 1
            restarted = reading.current_xp < last.current_xp
            if not (is_next and restarted) and self.pending_level != reading.level:
                self.pending_level = reading.level
                return
            self.pending_level = None
            self.pending_xp_drop = None
            if is_next and (restarted or reading.target_xp != last.target_xp):
                delta = max(0, last.target_xp - last.current_xp + reading.current_xp)
                self.xp_gained += delta
                self.level_ups += 1
                self._record_event(active_now, xp_delta=delta)
            elif not (self.xp_gained or self.xp_lost or self.level_ups):
                self.start_level = reading.level
            self.last_xp = reading

    def ingest_cash(self, amount: int, now: float) -> None:
        if self.started_at is None:
            self.start(now)
        if self.is_paused:
            return
        if amount < 0:
            return
        active_now = self.active_seconds_at(now)
        if self.last_cash is None:
            self.last_cash = amount
            return
        delta = amount - self.last_cash
        if delta >= 0:
            self.pending_cash_drop = None
            pending = self.pending_cash_jump
            self.pending_cash_jump = None
            if delta > max(_CASH_JUMP_MIN, int(_CASH_JUMP_FRACTION * self.last_cash)):
                if not (pending is not None and abs(amount - pending) <= max(1_000, int(0.05 * pending))):
                    self.pending_cash_jump = amount
                    return
            if delta > 0:
                self.cash_gained += delta
                self._record_event(active_now, cash_gain=delta)
            self.last_cash = amount
        else:
            self.pending_cash_jump = None
            if self.pending_cash_drop is None:
                self.pending_cash_drop = amount
                return
            tol = max(100, int(0.05 * max(self.last_cash, 1)))
            if abs(amount - self.pending_cash_drop) > tol:
                self.pending_cash_drop = amount
                return
            if amount > self.pending_cash_drop:
                post = amount - self.pending_cash_drop
                self.cash_gained += post
                self._record_event(active_now, cash_gain=post)
            self.last_cash = amount
            self.pending_cash_drop = None

    def window_totals(self, active_seconds: float, window_seconds: float) -> tuple[int, int, float]:
        if active_seconds <= 0.0:
            return 0, 0, 0.0
        if active_seconds <= window_seconds:
            return (
                sum(ev[1] for ev in self.events),
                sum(ev[2] for ev in self.events),
                active_seconds,
            )
        cutoff = active_seconds - window_seconds
        return (
            sum(ev[1] for ev in self.events if ev[0] > cutoff),
            sum(ev[2] for ev in self.events if ev[0] > cutoff),
            window_seconds,
        )


@STATEFUL_SETTINGS
class SessionEngineStateMachine(RuleBasedStateMachine):
    @initialize()
    def setup(self) -> None:
        self.engine = SessionEngine(boost_multiplier=1.0, rolling_window_seconds=300.0, live_window_seconds=60.0)
        self.oracle = _SessionOracle(boost_multiplier=1.0, rolling_window_seconds=300.0, live_window_seconds=60.0)
        self.now = 1_000.0

    @rule(dt=st.floats(min_value=0.0, max_value=120.0, allow_nan=False, allow_infinity=False))
    def advance_time(self, dt: float) -> None:
        self.now += dt

    @rule()
    def start(self) -> None:
        self.engine.start(self.now)
        self.oracle.start(self.now)

    @rule()
    def pause(self) -> None:
        self.engine.pause(self.now)
        self.oracle.pause(self.now)

    @rule()
    def resume(self) -> None:
        self.engine.resume(self.now)
        self.oracle.resume(self.now)

    @rule()
    def reset(self) -> None:
        self.engine.reset()
        self.oracle.reset()

    @rule(
        level=st.integers(min_value=1, max_value=415),
        current_xp=st.integers(min_value=0, max_value=50_000_000),
        target_xp=st.integers(min_value=1, max_value=20_000_000),
        precision_step=st.sampled_from([1, 1000, 100000]),
    )
    def ingest_xp(self, level: int, current_xp: int, target_xp: int, precision_step: int) -> None:
        pct = round((current_xp / target_xp) * 100.0, 2)
        reading = XpReading(
            level=level,
            current_xp=current_xp,
            target_xp=target_xp,
            percent=pct,
            precision_step=precision_step,
            source=HudSource.INNER_CITY,
        )
        self.engine.ingest_xp(reading, timestamp=self.now)
        self.oracle.ingest_xp(reading, self.now)

    @rule(delta=st.integers(min_value=0, max_value=500_000))
    def ingest_xp_banked_level_up(self, delta: int) -> None:
        if self.oracle.last_xp is None:
            base = XpReading(level=10, current_xp=12_000, target_xp=10_000, percent=120.0, precision_step=1)
            self.engine.ingest_xp(base, timestamp=self.now)
            self.oracle.ingest_xp(base, self.now)
            return
        last = self.oracle.last_xp
        nxt = XpReading(
            level=last.level + 1,
            current_xp=delta,
            target_xp=max(last.target_xp + 5_000, 1),
            percent=round((delta / max(last.target_xp + 5_000, 1)) * 100.0, 2),
            precision_step=1,
        )
        self.engine.ingest_xp(nxt, timestamp=self.now)
        self.oracle.ingest_xp(nxt, self.now)

    @rule(drop=st.integers(min_value=1, max_value=20_000), confirm=st.booleans())
    def ingest_xp_death_or_glitch(self, drop: int, confirm: bool) -> None:
        if self.oracle.last_xp is None or self.oracle.last_xp.current_xp == 0:
            return
        last = self.oracle.last_xp
        lower = max(0, last.current_xp - drop)
        r = XpReading(
            level=last.level,
            current_xp=lower,
            target_xp=last.target_xp,
            percent=round((lower / last.target_xp) * 100.0, 2),
            precision_step=1,
        )
        self.engine.ingest_xp(r, timestamp=self.now)
        self.oracle.ingest_xp(r, self.now)
        if confirm:
            self.now += 1.0
            self.engine.ingest_xp(r, timestamp=self.now)
            self.oracle.ingest_xp(r, self.now)

    @rule(amount=st.integers(min_value=-100, max_value=500_000))
    def ingest_cash(self, amount: int) -> None:
        self.engine.ingest_cash(CashReading(amount=amount), timestamp=self.now)
        self.oracle.ingest_cash(amount, self.now)

    @rule(multiplier=st.one_of(st.none(), st.floats(min_value=0.0, max_value=5.0, allow_nan=False, allow_infinity=False)))
    def observe_boost(self, multiplier: float | None) -> None:
        self.engine.observe_boost(multiplier)
        self.oracle.observe_boost(multiplier)

    @rule(multiplier=st.floats(min_value=0.5, max_value=5.0, allow_nan=False, allow_infinity=False))
    def set_boost_multiplier(self, multiplier: float) -> None:
        self.engine.set_boost_multiplier(multiplier)
        self.oracle.set_boost_multiplier(multiplier)

    @rule(seconds=st.floats(min_value=10.0, max_value=300.0, allow_nan=False, allow_infinity=False))
    def set_live_window_seconds(self, seconds: float) -> None:
        self.engine.set_live_window_seconds(seconds)
        self.oracle.live_window_seconds = float(seconds)

    @invariant()
    def matches_oracle(self) -> None:
        snap = self.engine.snapshot(self.now)
        active = self.oracle.active_seconds_at(self.now)
        assert snap.is_paused == self.oracle.is_paused
        assert math.isclose(snap.active_seconds, active, rel_tol=1e-9, abs_tol=1e-9)
        assert snap.xp_gained == self.oracle.xp_gained
        assert snap.xp_lost == self.oracle.xp_lost
        assert snap.net_xp == self.oracle.xp_gained - self.oracle.xp_lost
        assert snap.deaths == self.oracle.deaths
        assert snap.level_ups == self.oracle.level_ups
        assert snap.cash_gained == self.oracle.cash_gained
        assert snap.current_cash == self.oracle.last_cash
        assert math.isclose(snap.boost_multiplier, self.oracle.boost_multiplier, rel_tol=1e-9, abs_tol=1e-9)
        if self.oracle.last_xp is None:
            assert snap.level is None
            assert snap.current_xp is None
            assert snap.target_xp is None
            assert snap.level_up_eta_seconds is None
        else:
            assert snap.level == self.oracle.last_xp.level
            assert snap.current_xp == self.oracle.last_xp.current_xp
            assert snap.target_xp == self.oracle.last_xp.target_xp
            if self.oracle.last_xp.current_xp >= self.oracle.last_xp.target_xp:
                assert snap.level_up_eta_seconds == 0.0
        if active > 0.0:
            r_xp, r_cash, r_span = self.oracle.window_totals(active, self.oracle.rolling_window_seconds)
            l_xp, l_cash, l_span = self.oracle.window_totals(active, self.oracle.live_window_seconds)
            assert math.isclose(snap.rolling_xp_per_hour, r_xp / (r_span / 3600.0), rel_tol=1e-6, abs_tol=1e-6)
            assert math.isclose(snap.rolling_cash_per_hour, r_cash / (r_span / 3600.0), rel_tol=1e-6, abs_tol=1e-6)
            assert math.isclose(snap.live_xp_per_hour, l_xp / (l_span / 3600.0), rel_tol=1e-6, abs_tol=1e-6)
            assert math.isclose(snap.live_cash_per_hour, l_cash / (l_span / 3600.0), rel_tol=1e-6, abs_tol=1e-6)
            assert math.isclose(
                snap.base_xp_per_hour,
                snap.session_xp_per_hour / self.oracle.boost_multiplier,
                rel_tol=1e-6,
                abs_tol=1e-6,
            )


TestSessionEngineStateful = SessionEngineStateMachine.TestCase


@STATEFUL_SETTINGS
class ValuationEngineStateMachine(RuleBasedStateMachine):
    @initialize()
    def setup(self) -> None:
        self.catalog = ItemCatalog(items=_base_catalog_items())
        self.prices: dict[str, int] = {"Beta Merc": 12_000, "Rifle Ammo": 150}
        self.engine = ValuationEngine(
            catalog=self.catalog,
            price_lookup=lambda name: self.prices.get(name),
        )
        self.expected_count = 0
        self.last_revision = self.engine.revision

    @rule(amount=st.integers(min_value=-50, max_value=100_000))
    def add_cash_reading(self, amount: int) -> None:
        entry = self.engine.add_loot_reading(
            LootReading(kind=LootKind.CASH, cash_amount=amount, raw_text=f"${amount}")
        )
        assert entry.cash_value == max(0, amount)
        assert entry.best_action == ValuationAction.CASH
        self.expected_count += 1

    @rule(
        item_name=st.sampled_from(["Beta Merc", "Alpha Bull", "Steel Jacket", "Large Backpack", "Rifle Ammo", "Unknown Gadget"]),
        qty=st.integers(min_value=0, max_value=50),
        prefix=st.sampled_from(["", "Mastercrafted ", "Godcrafted ", "8/8/8 ", "24/24 ", "+3 "]),
    )
    def add_item_reading(self, item_name: str, qty: int, prefix: str) -> None:
        raw = f"ITEM FOUND\n{prefix}{item_name}"
        entry = self.engine.add_loot_reading(
            LootReading(kind=LootKind.ITEM, item_name=item_name, quantity=qty, raw_text=raw)
        )
        assert entry.quantity == max(1, qty)
        self.expected_count += 1

    @rule(index=st.integers(min_value=-2, max_value=20))
    def remove_entry(self, index: int) -> None:
        before = len(self.engine.entries)
        removed = self.engine.remove_entry(index)
        if 0 <= index < before:
            assert removed is not None
            self.expected_count -= 1
        else:
            assert removed is None

    @rule(index=st.integers(min_value=-2, max_value=20))
    def mark_entry_verified(self, index: int) -> None:
        before = len(self.engine.entries)
        updated = self.engine.mark_entry_verified(index)
        if 0 <= index < before:
            assert updated is not None and updated.corrected
        else:
            assert updated is None

    @rule(index=st.integers(min_value=-2, max_value=20), discarded=st.booleans())
    def mark_entry_discarded(self, index: int, discarded: bool) -> None:
        before = len(self.engine.entries)
        updated = self.engine.mark_entry_discarded(index, discarded=discarded)
        if 0 <= index < before:
            assert updated is not None and updated.discarded == discarded
        else:
            assert updated is None

    @rule(
        name=st.sampled_from(["Beta Merc", "Alpha Bull", "Steel Jacket", "Large Backpack", "Rifle Ammo", "Unknown Gadget"]),
        price=st.one_of(st.none(), st.integers(min_value=0, max_value=500_000)),
    )
    def mutate_price(self, name: str, price: int | None) -> None:
        if price is None:
            self.prices.pop(name, None)
        else:
            self.prices[name] = price

    @rule()
    def recalculate_all(self) -> None:
        summary = self.engine.recalculate_all()
        assert summary == self.engine.summary()

    @rule()
    def clear(self) -> None:
        self.engine.clear()
        self.expected_count = 0

    @invariant()
    def summary_matches_entries_oracle(self) -> None:
        entries = self.engine.entries
        assert len(entries) == self.expected_count
        assert self.engine.revision >= self.last_revision
        self.last_revision = self.engine.revision

        cash_total = 0
        scrap_total = 0
        market_sell_total = 0
        best_loot_total = 0
        item_count = 0
        cash_drop_count = 0
        unknown_count = 0

        for e in entries:
            if e.kind == LootKind.ITEM.value:
                bv, ba = determine_valuation_action(
                    scrap_total=e.scrap_value,
                    market_total=e.market_value,
                    has_market_price=e.market_unit_price is not None,
                )
                assert e.best_value == bv
                assert e.best_action == ba
            if e.discarded:
                continue
            if e.kind == LootKind.CASH.value:
                cash_total += e.cash_value
                cash_drop_count += 1
            else:
                item_count += 1
                scrap_total += e.scrap_value
                market_sell_total += e.market_value
                best_loot_total += max(e.scrap_value, e.market_value)
                if e.best_action == ValuationAction.UNKNOWN:
                    unknown_count += 1

        s = self.engine.summary()
        assert s.cash_total == cash_total
        assert s.scrap_total == scrap_total
        assert s.market_sell_total == market_sell_total
        assert s.best_loot_total == best_loot_total
        assert s.best_combined_total == cash_total + best_loot_total
        assert s.item_count == item_count
        assert s.cash_drop_count == cash_drop_count
        assert s.unknown_count == unknown_count


TestValuationEngineStateful = ValuationEngineStateMachine.TestCase


@STATEFUL_SETTINGS
class TimerManagerStateMachine(RuleBasedStateMachine):
    @initialize()
    def setup(self) -> None:
        self.now = 1_700_000_000.0
        self.store = _InMemoryTimerStore()
        self.mgr = TimerManager(db=self.store, clock=lambda: self.now)
        self.oracle: dict[int, TimerRecord] = {}
        self.store_ids: set[int] = set()

    @rule(preset=st.sampled_from(list(TimerPreset)))
    def start_preset(self, preset: TimerPreset) -> None:
        rec = self.mgr.start_preset(preset, started_at=self.now)
        assert rec.id is not None
        _, category, default_dur = PRESET_DEFINITIONS[preset]
        dur = seconds_until_next_boss_cycle(self.now) if preset == TimerPreset.BOSS_CYCLE else default_dur
        assert dur is not None
        assert math.isclose(rec.duration_seconds, dur, rel_tol=1e-9, abs_tol=1e-9)
        assert rec.category == category
        self.oracle[rec.id] = rec
        self.store_ids.add(rec.id)

    @rule(
        name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 ", min_size=1, max_size=20).filter(lambda s: bool(s.strip())),
        duration=st.floats(min_value=1.0, max_value=14_400.0, allow_nan=False, allow_infinity=False),
    )
    def add_custom_timer(self, name: str, duration: float) -> None:
        rec = self.mgr.add_custom_timer(name, duration, started_at=self.now)
        assert rec.id is not None
        self.oracle[rec.id] = rec
        self.store_ids.add(rec.id)

    @rule(timer_id=st.integers(min_value=1, max_value=30))
    def reset_timer(self, timer_id: int) -> None:
        res = self.mgr.reset_timer(timer_id, started_at=self.now)
        existing = self.oracle.get(timer_id)
        if existing is None:
            assert res is None
            return
        assert res is not None
        dur = seconds_until_next_boss_cycle(self.now) if existing.category == "boss_cycle" else existing.duration_seconds
        self.oracle[timer_id] = replace(
            existing,
            duration_seconds=dur,
            started_at=self.now,
            expires_at=self.now + dur,
            is_active=True,
            alerted_5m=dur <= float(THRESHOLD_5M_SECONDS),
            alerted_1m=dur <= float(THRESHOLD_1M_SECONDS),
            alerted_expired=False,
        )

    @rule(timer_id=st.integers(min_value=1, max_value=30))
    def remove_timer(self, timer_id: int) -> None:
        removed = self.mgr.remove_timer(timer_id)
        existed = (self.oracle.pop(timer_id, None) is not None) or (timer_id in self.store_ids)
        self.store_ids.discard(timer_id)
        assert removed == existed

    @rule(dt=st.floats(min_value=0.0, max_value=1_200.0, allow_nan=False, allow_infinity=False))
    def tick(self, dt: float) -> None:
        self.now += dt
        alerts = self.mgr.tick(now=self.now)
        expected_labels: dict[int, str] = {}
        for tid, timer in list(self.oracle.items()):
            if not timer.is_active:
                continue
            rem = timer.expires_at - self.now
            if rem <= 0.0 and not timer.alerted_expired:
                expected_labels[tid] = "expired"
                self.oracle[tid] = replace(timer, is_active=False, alerted_5m=True, alerted_1m=True, alerted_expired=True)
            elif 0.0 < rem <= float(THRESHOLD_1M_SECONDS) and not timer.alerted_1m:
                expected_labels[tid] = "1m"
                self.oracle[tid] = replace(timer, alerted_5m=True, alerted_1m=True)
            elif float(THRESHOLD_1M_SECONDS) < rem <= float(THRESHOLD_5M_SECONDS) and not timer.alerted_5m:
                expected_labels[tid] = "5m"
                self.oracle[tid] = replace(timer, alerted_5m=True)
        got_labels = {a.timer_id: a.label for a in alerts}
        assert got_labels == expected_labels
        assert [a.threshold_seconds for a in alerts] == sorted(a.threshold_seconds for a in alerts)

    @rule()
    def reload_from_store(self) -> None:
        self.mgr.reload()
        self.oracle = {tid: t for tid, t in self.oracle.items() if t.is_active}

    @invariant()
    def active_states_match_oracle(self) -> None:
        states = self.mgr.get_active_states(now=self.now)
        oracle_active_ids = {tid for tid, t in self.oracle.items() if t.is_active}
        assert {s.timer.id for s in states} == oracle_active_ids
        assert all(s.remaining_seconds >= 0.0 for s in states)
        keys = [(s.remaining_seconds, s.timer.id or 0) for s in states]
        assert keys == sorted(keys)


TestTimerManagerStateful = TimerManagerStateMachine.TestCase


@STATEFUL_SETTINGS
class ItemCatalogStateMachine(RuleBasedStateMachine):
    @initialize()
    def setup(self) -> None:
        self.store = _InMemoryAliasStore()
        self.catalog = ItemCatalog(items=_base_catalog_items(), db=self.store)
        self.aliases: dict[str, str] = {}
        self.registered_names: set[str] = {normalize_item_key(i.name) for i in _base_catalog_items()}

    @rule(
        raw=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_", min_size=2, max_size=24).filter(lambda s: bool(s.strip())),
        target_name=st.sampled_from([i.name for i in _base_catalog_items()] + ["Custom Target"]),
    )
    def learn_alias(self, raw: str, target_name: str) -> None:
        resolved = self.catalog.learn_alias(raw, target_name, timestamp=1.0)
        self.aliases[normalize_alias_key(raw)] = resolved

    @rule(raw=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 -_", min_size=1, max_size=24))
    def remove_alias(self, raw: str) -> None:
        key = normalize_alias_key(raw)
        removed = self.catalog.remove_alias(raw)
        existed = self.aliases.pop(key, None) is not None
        assert removed == existed

    @rule(names=st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ", min_size=3, max_size=20), min_size=0, max_size=5))
    def register_market_names(self, names: list[str]) -> None:
        self.catalog.register_market_names(names)
        for n in names:
            clean = n.strip()
            if clean:
                norm = normalize_item_key(clean)
                if norm:
                    self.registered_names.add(norm)
                    assert self.catalog.get_item(clean) is not None

    @rule(item=st.sampled_from(_base_catalog_items()))
    def match_homoglyph(self, item: CatalogItem) -> None:
        mutated = item.name.translate(str.maketrans({"o": "0", "O": "0", "l": "1", "I": "1", "s": "5", "S": "5", "b": "8", "B": "8"}))
        m = self.catalog.match(mutated)
        alias_key = normalize_alias_key(mutated)
        if alias_key in self.aliases:
            assert m is not None and m.match_type == "alias"
            return
        if item.name.startswith("Model "):
            return
        assert m is not None
        assert m.item.name == item.name or m.confidence >= 0.8

    @rule(color=st.sampled_from(["black", "white", "red", "blue", "dark", "bloody"]))
    def match_clothing_color_variant(self, color: str) -> None:
        query = f"{color} Leather Coat"
        m = self.catalog.match(query)
        if normalize_alias_key(query) in self.aliases:
            assert m is not None and m.match_type == "alias"
            return
        assert m is not None
        assert m.item.name == "Leather Coat"
        assert m.match_type == "exact"

    @rule()
    def reload_aliases(self) -> None:
        self.catalog.reload_aliases()

    @invariant()
    def aliases_match_oracle_and_override(self) -> None:
        assert self.catalog.list_aliases() == self.aliases
        for alias_key, target_name in self.aliases.items():
            m = self.catalog.match(alias_key)
            assert m is not None
            assert m.match_type == "alias"
            assert m.confidence == 1.0
            assert m.item.name == target_name


TestItemCatalogStateful = ItemCatalogStateMachine.TestCase


@PARSER_SETTINGS
@given(text=st.text(min_size=0, max_size=200))
def test_ocr_parsers_never_crash_on_arbitrary_unicode(text: str) -> None:
    cash = parse_cash(text)
    if cash is not None:
        assert cash.amount >= 0
    xp = parse_inner_city_xp(text)
    if xp is not None:
        assert xp.level >= 0
        assert xp.current_xp >= 0
        assert xp.target_xp > 0
    sidebar = parse_outpost_sidebar(text)
    if sidebar is not None:
        assert math.isclose(sidebar.boost_multiplier, round(1.0 + sidebar.exp_boost_percent / 100.0, 4), rel_tol=1e-9, abs_tol=1e-9)
    loot = parse_loot_popup(text)
    if loot is not None:
        assert loot.quantity >= 1
        assert loot.cash_amount >= 0
    b1 = parse_exp_boost(text)
    b2 = parse_inner_city_boost(text)
    assert b1 == b2
    assert mastercraft_scrap_multiplier(text) in {1.0, 2.0, 2.5, 3.0}
    assert is_mastercrafted_loot(text) == (mastercraft_scrap_multiplier(text) > 1.0)


@PARSER_SETTINGS
@given(
    amount=st.integers(min_value=0, max_value=10**18),
    prefix=st.sampled_from(["", "Cash: ", "CASH - ", "Money: "]),
)
def test_parse_cash_metamorphic_comma_and_plain(amount: int, prefix: str) -> None:
    plain = parse_cash(f"{prefix}${amount}")
    grouped = parse_cash(f"{prefix}${amount:,}")
    assert plain is not None
    assert grouped is not None
    assert plain.amount == amount
    assert grouped.amount == amount


@PARSER_SETTINGS
@given(amount=st.integers(min_value=1, max_value=10**12))
def test_parse_cash_rejects_negative_amounts(amount: int) -> None:
    assert parse_cash(f"-${amount}") is None
    assert parse_cash(f"Cash: -${amount}") is None
    assert parse_cash(f"${-amount}") is None


@PARSER_SETTINGS
@given(
    level=st.integers(min_value=1, max_value=415),
    cur=st.integers(min_value=1, max_value=5000),
    tgt=st.integers(min_value=100, max_value=5000),
)
def test_parse_inner_city_xp_pipe_equals_slash(level: int, cur: int, tgt: int) -> None:
    pct = (cur / tgt) * 100.0
    slash_res = parse_inner_city_xp(f"LVL {level} {cur}K / {tgt}K ({pct:.1f}%)")
    pipe_res = parse_inner_city_xp(f"LVL {level} {cur}K | {tgt}K ({pct:.1f}%)")
    assert slash_res is not None
    assert pipe_res is not None
    assert slash_res.level == pipe_res.level
    assert slash_res.current_xp == pipe_res.current_xp
    assert slash_res.target_xp == pipe_res.target_xp


@PARSER_SETTINGS
@given(percent=st.integers(min_value=0, max_value=500), zero_char=st.sampled_from(["o", "0"]))
def test_parse_exp_boost_homoglyph_o_and_zero(percent: int, zero_char: str) -> None:
    b = parse_exp_boost(f"+{percent}% EXP B{zero_char}{zero_char}ST")
    assert b is not None
    assert b.exp_boost_percent == percent
    assert b.boost_multiplier == round(1.0 + percent / 100.0, 4)
    assert parse_inner_city_boost(f"+{percent}% EXP B{zero_char}{zero_char}ST") == b


@PARSER_SETTINGS
@given(qty=st.integers(min_value=1, max_value=9999))
def test_parse_loot_popup_quantity_formats_equivalent(qty: int) -> None:
    a = parse_loot_popup(f"ITEM FOUND\n12.7mm Rifle Bullets ({qty})")
    b = parse_loot_popup(f"ITEM FOUND\n12.7mm Rifle Bullets x {qty}")
    c = parse_loot_popup(f"ITEM FOUND\n{qty}x 12.7mm Rifle Bullets")
    assert a is not None and b is not None and c is not None
    assert a.item_name == b.item_name == c.item_name == "12.7mm Rifle Bullets"
    assert a.quantity == b.quantity == c.quantity == qty


@PARSER_SETTINGS
@given(text=st.text(alphabet=" \t\r\n", min_size=0, max_size=20))
def test_parse_outpost_sidebar_blank_returns_none(text: str) -> None:
    assert parse_outpost_sidebar(text) is None


@COMMON_SETTINGS
@given(
    username=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-", min_size=4, max_size=16),
    drive=st.sampled_from(["C", "D", "E"]),
    sep=st.sampled_from(["\\", "/"]),
    secret=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.", min_size=8, max_size=24),
)
def test_diagnostics_redaction_blocks_paths_and_secrets_in_text_value_and_zip(
    username: str, drive: str, sep: str, secret: str
) -> None:
    path = f"{drive}:{sep}Users{sep}{username}{sep}AppData{sep}Local"
    bearer = f"Bearer {secret}"
    raw = f"error at {path} with auth {bearer}"
    sanitized = sanitize_text(raw, extra_redactions=(secret, bearer))
    assert username not in sanitized
    assert secret not in sanitized
    assert bearer not in sanitized

    nested = sanitize_value(
        {"path": path, "nested": [bearer, {"secret": secret}], "key_" + secret: "ok"},
        extra_redactions=(secret, bearer),
    )
    serialized = json.dumps(nested)
    assert username not in serialized
    assert secret not in serialized
    assert bearer not in serialized

    zip_bytes = build_bug_report_zip_bytes(
        app_version="0.3.2",
        settings={"theme_id": "df_native", "api_key": secret, "bearer_token": bearer},
        ocr_debug_lines=[raw],
        recent_errors=[raw],
        display_info={"note": path},
        extra_redactions=(secret, bearer),
    )
    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
        for name in zf.namelist():
            content = zf.read(name).decode("utf-8", errors="replace")
            assert username not in content, name
            assert secret not in content, name
            assert bearer not in content, name


@COMMON_SETTINGS
@given(text=st.text(min_size=0, max_size=120))
def test_diagnostics_default_redactions_never_leak(text: str) -> None:
    defaults = [tok for tok in _default_redactions() if len(tok) >= 3]
    out = sanitize_text(text)
    for tok in defaults:
        assert tok not in out


@COMMON_SETTINGS
@given(
    window_size=st.integers(min_value=1, max_value=10),
    history_size=st.integers(min_value=1, max_value=15),
    max_spikes=st.integers(min_value=1, max_value=10),
    ocr_values=st.lists(st.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=40),
    ui_values=st.lists(st.floats(min_value=0.0, max_value=200.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=40),
)
def test_perf_monitor_bounded_buffers_and_monotonic_spikes(
    window_size: int,
    history_size: int,
    max_spikes: int,
    ocr_values: list[float],
    ui_values: list[float],
) -> None:
    mon = PerfMonitor(
        window_size=window_size,
        history_size=history_size,
        max_spikes=max_spikes,
        ocr_spike_ms=800.0,
        ui_spike_ms=50.0,
    )
    expected_spikes = 0
    prev_max_ocr = 0.0
    prev_max_ui = 0.0

    for idx, val in enumerate(ocr_values):
        is_spike = mon.record_ocr_ms(val, elapsed_seconds=float(idx))
        assert is_spike == (val >= 800.0)
        if is_spike:
            expected_spikes += 1
        snap = mon.snapshot()
        assert snap.max_ocr_ms >= prev_max_ocr
        prev_max_ocr = snap.max_ocr_ms
        assert snap.spike_count == expected_spikes
        mon.sample_tick(elapsed_seconds=float(idx))

    for idx, val in enumerate(ui_values):
        is_spike = mon.record_ui_ms(val, elapsed_seconds=float(idx))
        assert is_spike == (val >= 50.0)
        if is_spike:
            expected_spikes += 1
        snap = mon.snapshot()
        assert snap.max_ui_ms >= prev_max_ui
        prev_max_ui = snap.max_ui_ms
        assert snap.spike_count == expected_spikes

    assert len(mon.history()) <= history_size
    assert len(mon.spikes()) <= max_spikes
    for sp in mon.spikes():
        assert sp.verdict in (VERDICT_APP_SPIKE, VERDICT_NOT_APP)

    mon.clear_history()
    assert mon.history() == []
    assert mon.spikes() == []
    assert mon.snapshot().spike_count == 0
    assert mon.snapshot().max_ocr_ms == 0.0
    assert mon.snapshot().max_ui_ms == 0.0


@COMMON_SETTINGS
@given(
    max_spans=st.integers(min_value=10, max_value=40),
    ops=st.lists(
        st.tuples(
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=12),
            st.integers(min_value=1, max_value=4),
            st.booleans(),
        ),
        min_size=1,
        max_size=25,
    ),
)
def test_span_tracer_bounded_exports_and_exception_status(
    max_spans: int, ops: list[tuple[str, int, bool]]
) -> None:
    tracer = SpanTracer(max_spans=max_spans)
    total_spans = 0

    for name, depth, should_fail in ops:
        def _run(level: int) -> None:
            nonlocal total_spans
            total_spans += 1
            with tracer.start_span(f"{name}_{level}", category="test", attributes={"d": level}):
                if level > 1:
                    _run(level - 1)
                elif should_fail:
                    raise RuntimeError("boom")

        try:
            _run(depth)
        except RuntimeError:
            assert should_fail

    spans = tracer.recent_spans(max_spans + 50)
    assert len(spans) <= max_spans
    assert len(spans) == min(total_spans, max_spans)

    with tempfile.TemporaryDirectory() as tmp:
        chrome_path = Path(tmp) / "chrome.json"
        otel_path = Path(tmp) / "otel.json"
        tracer.export_chrome_trace_json(chrome_path)
        tracer.export_otel_json(otel_path)
        chrome_doc = json.loads(chrome_path.read_text(encoding="utf-8"))
        otel_doc = json.loads(otel_path.read_text(encoding="utf-8"))
        assert len(chrome_doc["traceEvents"]) == len(spans)
        assert chrome_doc["displayTimeUnit"] == "ms"
        otel_spans = otel_doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert len(otel_spans) == len(spans)
        for ev in chrome_doc["traceEvents"]:
            assert ev["ph"] == "X"
            assert ev["dur"] >= 0.0
        for sp in otel_spans:
            assert int(sp["endTimeUnixNano"]) >= int(sp["startTimeUnixNano"])
            assert sp["status"]["code"] in (1, 2)


def test_valuation_recalculate_all_preserves_discarded_flag() -> None:
    catalog = ItemCatalog(items=_base_catalog_items())
    engine = ValuationEngine(catalog=catalog)
    engine.add_loot_reading(
        LootReading(kind=LootKind.ITEM, item_name="Beta Merc", quantity=1, raw_text="ITEM FOUND\nBeta Merc")
    )
    engine.mark_entry_discarded(0, discarded=True)
    assert engine.entries[0].discarded is True
    assert engine.summary().item_count == 0
    engine.recalculate_all()
    assert engine.entries[0].discarded is True
    assert engine.summary().item_count == 0


def test_parse_inner_city_xp_handles_huge_integers_without_overflow() -> None:
    huge = "9" * 320
    parse_inner_city_xp(f"LVL 1 {huge} / 1 (100%)")


def test_parse_outpost_sidebar_handles_huge_integers_without_overflow() -> None:
    huge = "9" * 320
    parse_outpost_sidebar(f"Level: 1\n{huge} / 1")

