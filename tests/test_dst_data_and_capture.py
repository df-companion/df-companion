from __future__ import annotations

import csv
import gzip
import json
import math
from pathlib import Path
import threading
import time
from typing import Any, Mapping, Optional

from hypothesis import given, settings as hyp_settings, strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, invariant, rule
import numpy as np
from PIL import Image
import pytest

from df_tracker.capture.ocr_engine import (
    CaptureEvent,
    CaptureStatus,
    CaptureWorker,
    OcrResult,
    _looks_like_loot_modal,
    to_hud_text_mask,
)
from df_tracker.capture.screen_grabber import (
    DEFAULT_CAPTURE_REGIONS,
    INNER_CITY_CAPTURE_REGIONS,
    OUTPOST_CAPTURE_REGIONS,
    NormalizedRegion,
    PixelRect,
    ScreenGrabber,
    frame_diff_score,
    preprocess_hud_crop,
    preprocess_loot_crop,
    preprocess_white_hud_crop,
    region_to_pixel_rect,
    to_diff_gray,
)
from df_tracker.capture.win32_window import (
    GWL_EXSTYLE,
    GWL_STYLE,
    VK_E,
    VK_F,
    VK_LBUTTON,
    VK_T,
    WS_CAPTION,
    WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
    KeyReleasePoller,
    Win32WindowHelper,
    WindowRect,
    virtual_key_code,
)
from df_tracker.core.models import (
    CashReading,
    ExpBoostReading,
    LootEventRecord,
    LootKind,
    LootReading,
    OutpostSidebarReading,
    PriceCacheRecord,
    PriceHistoryPoint,
    SampleRecord,
    SessionRecord,
    TimerRecord,
    XpReading,
)
from df_tracker.data.database import (
    LOOT_CSV_HEADERS,
    SESSION_CSV_HEADERS,
    Database,
    export_loot_log_csv,
    export_sessions_csv,
)
from df_tracker.data.market_client import (
    MIN_INTER_REQUEST_SECONDS,
    DFProfilerMarketClient,
    HttpResponse,
    parse_dfprofiler_batch_prices,
    parse_dfprofiler_prices,
)
from df_tracker.data.price_fetcher import BackgroundPriceFetcher
from df_tracker.data.price_snapshot import (
    PriceSnapshotClient,
    parse_history_bytes,
    parse_snapshot_bytes,
    zone_to_slug,
)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = float(start)
        self.sleeps: list[float] = []
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> float:
        with self._lock:
            self._now += float(seconds)
            return self._now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append(float(seconds))
            self._now += float(seconds)


_SAFE_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x00",)),
    min_size=0,
    max_size=40,
)
_NON_EMPTY_KEY = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x00",)),
    min_size=1,
    max_size=24,
).filter(lambda s: s.strip() != "")
_FINITE_POS_FLOAT = st.floats(
    min_value=1.0, max_value=1e9, allow_nan=False, allow_infinity=False
)
_FINITE_NONNEG_FLOAT = st.floats(
    min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False
)
_CSV_TEXT = st.one_of(
    st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",),
            blacklist_characters=("\x00", "\r"),
        ),
        min_size=0,
        max_size=50,
    ),
    st.sampled_from(
        [
            "=SUM(A1:A2)",
            "+1+1",
            "-2+3",
            "@cmd|' /C calc'!A0",
            'quoted "item", with\nnewline',
            "héllo 日本語 🎯",
            "comma,sep,values",
            "line1\nline2\nline3",
        ]
    ),
)
_JSON_SETTING = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-1_000_000, max_value=1_000_000),
        st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False),
        _SAFE_TEXT,
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(_SAFE_TEXT, children, max_size=4),
    ),
    max_leaves=8,
)


class DatabaseStateMachine(RuleBasedStateMachine):
    sessions = Bundle("sessions")
    samples = Bundle("samples")
    loot_events = Bundle("loot_events")
    timers = Bundle("timers")

    def __init__(self) -> None:
        super().__init__()
        self.db = Database(":memory:")
        self.model_sessions: dict[int, SessionRecord] = {}
        self.model_samples: dict[int, SampleRecord] = {}
        self.model_loot: dict[int, LootEventRecord] = {}
        self.model_prices: dict[tuple[str, str], PriceCacheRecord] = {}
        self.model_aliases: dict[str, tuple[str, float, float]] = {}
        self.model_timers: dict[int, TimerRecord] = {}
        self.model_settings: dict[str, Any] = {}

    def teardown(self) -> None:
        self.db.close()

    @rule(
        target=sessions,
        started_at=_FINITE_POS_FLOAT,
        active_seconds=_FINITE_NONNEG_FLOAT,
        tag=_SAFE_TEXT,
        notes=_SAFE_TEXT,
        xp_gained=st.integers(min_value=0, max_value=10_000_000),
        cash_gained=st.integers(min_value=0, max_value=10_000_000),
    )
    def create_session(
        self,
        started_at: float,
        active_seconds: float,
        tag: str,
        notes: str,
        xp_gained: int,
        cash_gained: int,
    ) -> int:
        rec = SessionRecord(
            started_at=started_at,
            active_seconds=active_seconds,
            tag=tag,
            notes=notes,
            xp_gained=xp_gained,
            net_xp=xp_gained,
            cash_gained=cash_gained,
        )
        saved = self.db.create_session(rec)
        assert saved.id is not None
        self.model_sessions[saved.id] = saved
        return saved.id

    @rule(
        sid=sessions,
        notes=_SAFE_TEXT,
        xp_gained=st.integers(min_value=0, max_value=10_000_000),
    )
    def update_session(self, sid: int, notes: str, xp_gained: int) -> None:
        existing = self.model_sessions.get(sid)
        if existing is None:
            assert self.db.get_session(sid) is None
            return
        updated = SessionRecord(
            id=sid,
            started_at=existing.started_at,
            ended_at=existing.ended_at,
            active_seconds=existing.active_seconds,
            tag=existing.tag,
            notes=notes,
            xp_gained=xp_gained,
            net_xp=xp_gained,
            cash_gained=existing.cash_gained,
        )
        assert self.db.update_session(updated) is True
        self.model_sessions[sid] = updated

    @rule(sid=sessions)
    def delete_session(self, sid: int) -> None:
        existed = sid in self.model_sessions
        assert self.db.delete_session(sid) is existed
        if existed:
            self.model_sessions.pop(sid)
            self.model_samples = {
                k: v for k, v in self.model_samples.items() if v.session_id != sid
            }
            self.model_loot = {
                k: v for k, v in self.model_loot.items() if v.session_id != sid
            }

    @rule(
        target=samples,
        sid=sessions,
        ts=_FINITE_POS_FLOAT,
        level=st.one_of(st.none(), st.integers(min_value=1, max_value=500)),
        cash=st.one_of(st.none(), st.integers(min_value=0, max_value=10_000_000)),
    )
    def add_sample(
        self, sid: int, ts: float, level: Optional[int], cash: Optional[int]
    ) -> Optional[int]:
        if sid not in self.model_sessions:
            return None
        sample = SampleRecord(session_id=sid, timestamp=ts, level=level, cash=cash)
        saved = self.db.add_sample(sample)
        assert saved.id is not None
        self.model_samples[saved.id] = saved
        return saved.id

    @rule(
        sid=sessions,
        ts=_FINITE_POS_FLOAT,
        xp_gained=st.integers(min_value=0, max_value=10_000_000),
    )
    def save_sample_and_session(self, sid: int, ts: float, xp_gained: int) -> None:
        existing = self.model_sessions.get(sid)
        if existing is None:
            return
        updated_session = SessionRecord(
            id=sid,
            started_at=existing.started_at,
            ended_at=existing.ended_at,
            active_seconds=existing.active_seconds,
            tag=existing.tag,
            notes=existing.notes,
            xp_gained=xp_gained,
            net_xp=xp_gained,
            cash_gained=existing.cash_gained,
        )
        sample = SampleRecord(session_id=sid, timestamp=ts, xp_gained=xp_gained)
        saved = self.db.save_sample_and_session(sample, updated_session)
        assert saved.id is not None
        self.model_samples[saved.id] = saved
        self.model_sessions[sid] = updated_session

    @rule(sample_id=samples)
    def delete_sample(self, sample_id: Optional[int]) -> None:
        if sample_id is None:
            return
        existed = sample_id in self.model_samples
        assert self.db.delete_sample(sample_id) is existed
        self.model_samples.pop(sample_id, None)

    @rule(
        target=loot_events,
        sid=sessions,
        ts=_FINITE_POS_FLOAT,
        item_name=_NON_EMPTY_KEY,
        qty=st.integers(min_value=1, max_value=1000),
        scrap=st.integers(min_value=0, max_value=1_000_000),
        corrected=st.booleans(),
    )
    def add_loot_event(
        self,
        sid: int,
        ts: float,
        item_name: str,
        qty: int,
        scrap: int,
        corrected: bool,
    ) -> Optional[int]:
        if sid not in self.model_sessions:
            return None
        ev = LootEventRecord(
            session_id=sid,
            timestamp=ts,
            item_name=item_name,
            quantity=qty,
            scrap_value=scrap,
            corrected=corrected,
        )
        saved = self.db.add_loot_event(ev)
        assert saved.id is not None
        self.model_loot[saved.id] = saved
        return saved.id

    @rule(event_id=loot_events, corrected=st.booleans(), item_name=_NON_EMPTY_KEY)
    def update_loot_event(
        self, event_id: Optional[int], corrected: bool, item_name: str
    ) -> None:
        if event_id is None:
            return
        existing = self.model_loot.get(event_id)
        if existing is None:
            assert self.db.get_loot_event(event_id) is None
            return
        updated = LootEventRecord(
            id=event_id,
            session_id=existing.session_id,
            timestamp=existing.timestamp,
            item_name=item_name,
            quantity=existing.quantity,
            scrap_value=existing.scrap_value,
            corrected=corrected,
        )
        assert self.db.update_loot_event(updated) is True
        self.model_loot[event_id] = updated

    @rule(event_id=loot_events)
    def delete_loot_event(self, event_id: Optional[int]) -> None:
        if event_id is None:
            return
        existed = event_id in self.model_loot
        assert self.db.delete_loot_event(event_id) is existed
        self.model_loot.pop(event_id, None)

    @rule(
        item_name=_NON_EMPTY_KEY,
        zone=st.sampled_from(["Outpost Zone", "Global", "Camp Valcrest"]),
        price=st.integers(min_value=1, max_value=100_000_000),
        ts=_FINITE_POS_FLOAT,
    )
    def upsert_price(self, item_name: str, zone: str, price: int, ts: float) -> None:
        rec = PriceCacheRecord(
            item_name=item_name,
            trade_zone=zone,
            market_price=price,
            min_price=price,
            avg_price=price,
            sample_count=1,
            updated_at=ts,
        )
        self.db.upsert_price_cache(rec)
        self.model_prices[(item_name, zone)] = rec

    @rule(
        item_name=_NON_EMPTY_KEY,
        zone=st.sampled_from(["Outpost Zone", "Global", "Camp Valcrest"]),
    )
    def delete_price(self, item_name: str, zone: str) -> None:
        existed = (item_name, zone) in self.model_prices
        assert self.db.delete_price_cache(item_name, trade_zone=zone) is existed
        self.model_prices.pop((item_name, zone), None)

    @rule(raw=_NON_EMPTY_KEY, canonical=_NON_EMPTY_KEY, ts=_FINITE_POS_FLOAT)
    def upsert_alias(self, raw: str, canonical: str, ts: float) -> None:
        saved = self.db.upsert_ocr_alias(raw, canonical, timestamp=ts)
        prev = self.model_aliases.get(raw)
        created_at = prev[1] if prev is not None else ts
        self.model_aliases[raw] = (canonical, created_at, ts)
        assert saved.raw_text == raw
        assert saved.canonical_name == canonical

    @rule(raw=_NON_EMPTY_KEY)
    def delete_alias(self, raw: str) -> None:
        existed = raw in self.model_aliases
        assert self.db.delete_ocr_alias(raw) is existed
        self.model_aliases.pop(raw, None)

    @rule(
        target=timers,
        name=_NON_EMPTY_KEY,
        duration=st.floats(min_value=1.0, max_value=86400.0, allow_nan=False, allow_infinity=False),
        started_at=_FINITE_POS_FLOAT,
        active=st.booleans(),
    )
    def create_timer(
        self, name: str, duration: float, started_at: float, active: bool
    ) -> int:
        rec = TimerRecord(
            name=name,
            duration_seconds=duration,
            started_at=started_at,
            expires_at=started_at + duration,
            is_active=active,
        )
        saved = self.db.create_timer(rec)
        assert saved.id is not None
        self.model_timers[saved.id] = saved
        return saved.id

    @rule(tid=timers, active=st.booleans())
    def toggle_timer(self, tid: int, active: bool) -> None:
        existing = self.model_timers.get(tid)
        if existing is None:
            assert self.db.get_timer(tid) is None
            return
        updated = TimerRecord(
            id=tid,
            name=existing.name,
            category=existing.category,
            duration_seconds=existing.duration_seconds,
            started_at=existing.started_at,
            expires_at=existing.expires_at,
            is_active=active,
        )
        assert self.db.update_timer(updated) is True
        self.model_timers[tid] = updated

    @rule(tid=timers)
    def delete_timer(self, tid: int) -> None:
        existed = tid in self.model_timers
        assert self.db.delete_timer(tid) is existed
        self.model_timers.pop(tid, None)

    @rule(key=_NON_EMPTY_KEY, value=_JSON_SETTING)
    def set_setting(self, key: str, value: Any) -> None:
        self.db.set_setting(key, value)
        self.model_settings[key] = value

    @rule(key=_NON_EMPTY_KEY)
    def delete_setting(self, key: str) -> None:
        existed = key in self.model_settings
        assert self.db.delete_setting(key) is existed
        self.model_settings.pop(key, None)

    @invariant()
    def tables_match_reference_model(self) -> None:
        sessions = self.db.list_sessions()
        assert {s.id for s in sessions} == set(self.model_sessions.keys())
        assert [s.started_at for s in sessions] == sorted(
            (s.started_at for s in sessions), reverse=True
        )
        for s in sessions:
            assert s.id is not None
            assert s == self.model_sessions[s.id]
            db_samples = self.db.list_samples(s.id)
            expected_samples = sorted(
                (v for v in self.model_samples.values() if v.session_id == s.id),
                key=lambda x: (x.timestamp, x.id or 0),
            )
            assert db_samples == expected_samples
            db_loot = self.db.list_loot_events(s.id)
            expected_loot = sorted(
                (v for v in self.model_loot.values() if v.session_id == s.id),
                key=lambda x: (x.timestamp, x.id or 0),
            )
            assert db_loot == expected_loot

        prices = self.db.list_price_cache()
        assert {(p.item_name, p.trade_zone): p for p in prices} == self.model_prices
        count, max_ts = self.db.get_price_cache_summary()
        assert count == len(self.model_prices)
        expected_max = (
            max(p.updated_at for p in self.model_prices.values())
            if self.model_prices
            else None
        )
        assert max_ts == expected_max

        aliases = self.db.list_ocr_aliases()
        assert {a.raw_text for a in aliases} == set(self.model_aliases.keys())
        for a in aliases:
            expected_canonical, expected_created, expected_updated = self.model_aliases[
                a.raw_text
            ]
            assert a.canonical_name == expected_canonical
            assert a.created_at == expected_created
            assert a.updated_at == expected_updated

        timers = self.db.list_timers()
        assert {t.id: t for t in timers} == self.model_timers
        active_timers = self.db.list_timers(active_only=True)
        assert all(t.is_active for t in active_timers)
        assert {t.id for t in active_timers} == {
            tid for tid, t in self.model_timers.items() if t.is_active
        }

        assert self.db.list_settings() == self.model_settings


TestDatabaseStateMachine = DatabaseStateMachine.TestCase
TestDatabaseStateMachine.settings = hyp_settings(
    max_examples=40, stateful_step_count=20, deadline=None
)


def test_database_save_sample_and_session_rolls_back_on_missing_fk() -> None:
    db = Database(":memory:")
    try:
        session = db.create_session(SessionRecord(started_at=100.0, notes="orig"))
        assert session.id is not None
        bad_sample = SampleRecord(session_id=999_999, timestamp=101.0)
        updated_session = SessionRecord(id=session.id, started_at=100.0, notes="mutated")
        with pytest.raises(Exception):
            db.save_sample_and_session(bad_sample, updated_session)
        assert db.get_session(session.id) == session
        assert db.list_samples(session.id) == []
    finally:
        db.close()


def test_database_price_cache_compact_and_case_insensitive_invalidation() -> None:
    db = Database(":memory:")
    try:
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="BANDAGES",
                trade_zone="Outpost Zone",
                market_price=100,
                updated_at=10.0,
            )
        )
        assert db.get_price_cache("bandages", "Outpost Zone") is not None
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Bandages",
                trade_zone="Outpost Zone",
                market_price=150,
                updated_at=20.0,
            )
        )
        resolved = db.get_price_cache("b-a-n-d-a-g-e-s", "Outpost Zone")
        assert resolved is not None
        assert resolved.market_price == 150
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Ammo Box",
                trade_zone="Outpost Zone",
                market_price=500,
                updated_at=30.0,
            )
        )
        assert db.get_price_cache("Amm0Box", "Outpost Zone") is not None
        db.delete_price_cache("Ammo Box", "Outpost Zone")
        assert db.get_price_cache("Amm0Box", "Outpost Zone") is None
    finally:
        db.close()


@hyp_settings(max_examples=40, deadline=None)
@given(tag=_CSV_TEXT, notes=_CSV_TEXT)
def test_export_sessions_csv_round_trip_with_special_chars_and_unicode(
    tmp_path_factory: pytest.TempPathFactory, tag: str, notes: str
) -> None:
    out = tmp_path_factory.mktemp("csv") / "sessions.csv"
    session = SessionRecord(
        id=1,
        started_at=1000.0,
        ended_at=4600.0,
        active_seconds=3600.0,
        tag=tag,
        notes=notes,
        xp_gained=5000,
        cash_gained=1000,
        loot_scrap_total=200,
        loot_market_total=800,
    )
    export_sessions_csv(out, [session])
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == SESSION_CSV_HEADERS
        rows = list(reader)
    assert len(rows) == 1
    expected_tag = "'" + tag if tag and tag.startswith(("=", "+", "-", "@", "\t", "\r")) else tag
    expected_notes = "'" + notes if notes and notes.startswith(("=", "+", "-", "@", "\t", "\r")) else notes
    assert rows[0]["tag"] == expected_tag
    assert rows[0]["notes"] == expected_notes


@hyp_settings(max_examples=40, deadline=None)
@given(item_name=_CSV_TEXT, raw_ocr=_CSV_TEXT, action=_CSV_TEXT)
def test_export_loot_log_csv_round_trip_with_special_chars_and_unicode(
    tmp_path_factory: pytest.TempPathFactory,
    item_name: str,
    raw_ocr: str,
    action: str,
) -> None:
    out = tmp_path_factory.mktemp("csv") / "loot.csv"
    event = LootEventRecord(
        id=7,
        session_id=1,
        timestamp=1234.5,
        item_name=item_name,
        raw_ocr_text=raw_ocr,
        best_action=action,
        quantity=3,
        scrap_value=150,
        market_value=450,
    )
    export_loot_log_csv(out, [event])
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == LOOT_CSV_HEADERS
        rows = list(reader)
    assert len(rows) == 1
    expected_item = "'" + item_name if item_name and item_name.startswith(("=", "+", "-", "@", "\t", "\r")) else item_name
    expected_raw = "'" + raw_ocr if raw_ocr and raw_ocr.startswith(("=", "+", "-", "@", "\t", "\r")) else raw_ocr
    expected_action = "'" + action if action and action.startswith(("=", "+", "-", "@", "\t", "\r")) else action
    assert rows[0]["item_name"] == expected_item
    assert rows[0]["raw_ocr_text"] == expected_raw
    assert rows[0]["best_action"] == expected_action


def test_export_sessions_csv_neutralizes_formula_injection(tmp_path: Path) -> None:
    out = tmp_path / "sessions_formula.csv"
    export_sessions_csv(
        out,
        [
            SessionRecord(id=1, started_at=100.0, tag="=cmd|'/C calc'!A0", notes="+1+1"),
            SessionRecord(id=2, started_at=200.0, tag="-2+3", notes="@SUM(A1:A2)"),
        ],
    )
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        for col in ("tag", "notes"):
            assert not row[col].startswith(("=", "+", "-", "@"))


def test_export_loot_log_csv_neutralizes_formula_injection(tmp_path: Path) -> None:
    out = tmp_path / "loot_formula.csv"
    export_loot_log_csv(
        out,
        [
            LootEventRecord(
                id=1,
                session_id=1,
                timestamp=100.0,
                item_name="=HYPERLINK(\"http://evil\")",
                raw_ocr_text="@SUM(1,2)",
                best_action="+SELL",
                crop_path="-path",
            )
        ],
    )
    with out.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for col in ("item_name", "raw_ocr_text", "best_action", "crop_path"):
        assert not rows[0][col].startswith(("=", "+", "-", "@"))


def _make_dfprofiler_body(item_name: str, prices: list[tuple[int, int]]) -> str:
    payload: dict[str, Any] = {"tradelist_maxresults": len(prices)}
    for idx, (price, qty) in enumerate(prices):
        payload[f"tradelist_{idx}_itemname"] = item_name
        payload[f"tradelist_{idx}_price"] = price
        payload[f"tradelist_{idx}_quantity"] = qty
    return json.dumps(payload)


def test_market_client_strict_cache_first_and_ttl_expiry() -> None:
    clock = FakeClock(1000.0)
    calls = 0

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        nonlocal calls
        calls += 1
        return HttpResponse(200, _make_dfprofiler_body("Bandages", [(200, 1), (400, 1)]))

    with Database(":memory:") as db:
        client = DFProfilerMarketClient(
            db,
            transport=transport,
            ttl_seconds=300.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        first = client.lookup_price("Bandages")
        assert first is not None and first.market_price == 200 and first.avg_price == 300
        assert calls == 1

        clock.advance(299.0)
        cached = client.lookup_price("Bandages")
        assert cached is not None and cached.market_price == 200
        assert calls == 1

        clock.advance(2.0)
        refreshed = client.lookup_price("Bandages")
        assert refreshed is not None and refreshed.market_price == 200
        assert calls == 2

        forced = client.lookup_price("Bandages", force_refresh=True)
        assert forced is not None
        assert calls == 3


def test_market_client_enforces_minimum_rate_limit_spacing() -> None:
    clock = FakeClock(5000.0)
    request_times: list[float] = []

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        request_times.append(clock())
        return HttpResponse(200, _make_dfprofiler_body("Item", [(100, 1)]))

    with Database(":memory:") as db:
        client = DFProfilerMarketClient(
            db,
            transport=transport,
            min_request_interval=0.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        assert client.min_request_interval == MIN_INTER_REQUEST_SECONDS
        client.lookup_price("Alpha", force_refresh=True)
        client.lookup_price("Beta", force_refresh=True)
        client.lookup_price("Gamma", force_refresh=True)

    assert len(request_times) == 3
    for prev, curr in zip(request_times, request_times[1:]):
        assert curr - prev >= MIN_INTER_REQUEST_SECONDS
    assert all(s > 0.0 for s in clock.sleeps)


def test_market_client_persistent_429_cooldown_across_instances() -> None:
    clock = FakeClock(2000.0)
    calls = 0

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return HttpResponse(429, "Too Many Requests", {"Retry-After": "120"})
        return HttpResponse(200, _make_dfprofiler_body("Morphine", [(500, 1)]))

    with Database(":memory:") as db:
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Morphine",
                trade_zone="Outpost Zone",
                market_price=420,
                updated_at=100.0,
            )
        )
        c1 = DFProfilerMarketClient(
            db, transport=transport, clock=clock, sleep_fn=clock.sleep
        )
        fallback = c1.lookup_price("Morphine", force_refresh=True)
        assert fallback is not None and fallback.market_price == 420
        assert c1.is_in_cooldown() is True
        assert calls == 1

        c2 = DFProfilerMarketClient(
            db, transport=transport, clock=clock, sleep_fn=clock.sleep
        )
        assert c2.is_in_cooldown() is True
        still_fallback = c2.lookup_price("Morphine", force_refresh=True)
        assert still_fallback is not None and still_fallback.market_price == 420
        assert calls == 1

        clock.advance(121.0)
        assert c2.is_in_cooldown() is False
        recovered = c2.lookup_price("Morphine", force_refresh=True)
        assert recovered is not None and recovered.market_price == 500
        assert calls == 2


_FAULT_KIND = st.sampled_from(
    [
        "ok",
        "ok_empty",
        "ok_non_mapping",
        "corrupt_json",
        "429_numeric",
        "429_http_date",
        "500",
        "timeout",
        "conn_error",
    ]
)


@hyp_settings(max_examples=40, deadline=None)
@given(faults=st.lists(_FAULT_KIND, min_size=1, max_size=15))
def test_market_client_fault_injection_storm_preserves_stale_cache(
    faults: list[str],
) -> None:
    clock = FakeClock(10_000.0)
    idx = 0
    call_times: list[float] = []

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        nonlocal idx
        kind = faults[idx % len(faults)]
        idx += 1
        call_times.append(clock())
        if kind == "ok":
            return HttpResponse(200, _make_dfprofiler_body("Bandages", [(250, 1)]))
        if kind == "ok_empty":
            return HttpResponse(200, json.dumps({"tradelist_maxresults": 0}))
        if kind == "ok_non_mapping":
            return HttpResponse(200, json.dumps([1, 2, 3]))
        if kind == "corrupt_json":
            return HttpResponse(200, "{not-valid-json")
        if kind == "429_numeric":
            return HttpResponse(429, "", {"Retry-After": "10"})
        if kind == "429_http_date":
            return HttpResponse(429, "", {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"})
        if kind == "500":
            return HttpResponse(500, "Server Error")
        if kind == "timeout":
            raise TimeoutError("timed out")
        raise ConnectionError("connection reset")

    with Database(":memory:") as db:
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Bandages",
                trade_zone="Outpost Zone",
                market_price=111,
                updated_at=0.0,
            )
        )
        client = DFProfilerMarketClient(
            db,
            transport=transport,
            rate_limit_cooldown_seconds=15.0,
            error_cooldown_seconds=5.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        for _ in faults:
            res = client.lookup_price("Bandages", force_refresh=True)
            assert res is not None
            assert res.market_price in (111, 250)
            clock.advance(0.5)
            if client.is_in_cooldown():
                before = len(call_times)
                client.lookup_price("Bandages", force_refresh=True)
                assert len(call_times) == before

    for prev, curr in zip(call_times, call_times[1:]):
        assert curr - prev >= MIN_INTER_REQUEST_SECONDS


def test_market_client_fetch_category_prices_fault_injection() -> None:
    clock = FakeClock(3000.0)
    responses: list[Any] = [
        HttpResponse(
            200,
            json.dumps(
                {
                    "tradelist_maxresults": 2,
                    "tradelist_0_itemname": "Bandages",
                    "tradelist_0_price": 300,
                    "tradelist_0_quantity": 2,
                    "tradelist_1_itemname": "Bandages",
                    "tradelist_1_price": 250,
                    "tradelist_1_quantity": 1,
                }
            ),
        ),
        HttpResponse(200, "{broken"),
        HttpResponse(200, "[]"),
        HttpResponse(500, "error"),
        HttpResponse(429, "", {"Retry-After": "30"}),
        RuntimeError("boom"),
    ]
    cursor = 0

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        nonlocal cursor
        item = responses[cursor]
        cursor += 1
        if isinstance(item, Exception):
            raise item
        return item

    with Database(":memory:") as db:
        client = DFProfilerMarketClient(
            db,
            transport=transport,
            error_cooldown_seconds=2.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        batch = client.fetch_category_prices("medical")
        assert batch == {"Bandages": (150, 200, 2)}

        assert client.fetch_category_prices("medical") == {}
        clock.advance(5.0)
        assert client.fetch_category_prices("medical") == {}
        clock.advance(5.0)
        assert client.fetch_category_prices("medical") == {}
        clock.advance(5.0)
        assert client.fetch_category_prices("medical") == {}
        clock.advance(31.0)
        assert client.fetch_category_prices("medical") == {}


def test_market_client_huge_tradelist_payload_parses_accurately() -> None:
    payload: dict[str, Any] = {"tradelist_maxresults": 5000}
    for i in range(5000):
        payload[f"tradelist_{i}_itemname"] = "9mm Handgun Bullets"
        payload[f"tradelist_{i}_price"] = 100 + (i % 50)
        payload[f"tradelist_{i}_quantity"] = 1
    parsed = parse_dfprofiler_prices(payload, "9mm Handgun Ammo")
    assert parsed == (100, 124, 5000)
    batch = parse_dfprofiler_batch_prices(payload)
    assert batch["9mm Handgun Bullets"] == (100, 124, 5000)


def test_market_client_retry_after_infinity_does_not_lock_cooldown_forever() -> None:
    clock = FakeClock(1000.0)
    with Database(":memory:") as db:
        client = DFProfilerMarketClient(
            db,
            transport=lambda *a, **kw: HttpResponse(429, "", {"Retry-After": "inf"}),
            clock=clock,
            sleep_fn=clock.sleep,
        )
        client.lookup_price("Bandages")
        assert client.cooldown_until is not None
        assert math.isfinite(client.cooldown_until)


def test_price_snapshot_client_fault_injection_and_etag_flow() -> None:
    clock = FakeClock(5000.0)
    valid_payload = {
        "trade_zone": "Outpost Zone",
        "updated_at": 4999.0,
        "items": {
            "Bandages": {"min": 150, "avg": 200, "count": 4},
            "InvalidZero": {"min": 0, "avg": 0, "count": 1},
            "BadType": {"min": "abc", "avg": 10},
            "NotAMap": 123,
            "   ": {"min": 50, "avg": 50},
        },
    }
    gz_body = gzip.compress(json.dumps(valid_payload).encode("utf-8"))
    truncated_gz = gz_body[:10]
    scripted: list[Any] = [
        (200, gz_body, '"etag-1"'),
        (304, b"", '"etag-1"'),
        (500, b"boom", None),
        TimeoutError("network timeout"),
        (200, truncated_gz, '"etag-bad"'),
        (200, b"{corrupt", '"etag-bad"'),
    ]
    seen_etags: list[Optional[str]] = []
    idx = 0

    def fetch_fn(url: str, *, etag: Optional[str] = None) -> tuple[int, bytes, Optional[str]]:
        nonlocal idx
        seen_etags.append(etag)
        entry = scripted[idx]
        idx += 1
        if isinstance(entry, Exception):
            raise entry
        return entry

    with Database(":memory:") as db:
        client = PriceSnapshotClient(db, fetch_fn=fetch_fn, clock=clock)
        assert zone_to_slug("Outpost Zone!") == "outpost-zone"
        assert client.sync_zone("Outpost Zone") == 1
        assert seen_etags[-1] is None
        cached = db.get_price_cache("Bandages", "Outpost Zone")
        assert cached is not None and cached.market_price == 150

        assert client.sync_zone("Outpost Zone") == 0
        assert seen_etags[-1] == '"etag-1"'
        for _ in range(4):
            assert client.sync_zone("Outpost Zone") == 0
            assert seen_etags[-1] == '"etag-1"'

        still = db.get_price_cache("Bandages", "Outpost Zone")
        assert still is not None and still.market_price == 150


def test_price_snapshot_client_sync_zone_preserves_etag_on_empty_or_non_mapping_payload() -> None:
    valid_payload = {
        "trade_zone": "Outpost Zone",
        "updated_at": 1000.0,
        "items": {"Bandages": {"min": 150, "avg": 200, "count": 4}},
    }
    gz_body = gzip.compress(json.dumps(valid_payload).encode("utf-8"))
    responses = [
        (200, gz_body, '"etag-good"'),
        (200, b"[1,2,3]", '"etag-bad"'),
        (200, b"{}", '"etag-check"'),
    ]
    seen_etags: list[Optional[str]] = []
    idx = 0

    def fetch_fn(url: str, *, etag: Optional[str] = None) -> tuple[int, bytes, Optional[str]]:
        nonlocal idx
        seen_etags.append(etag)
        entry = responses[idx]
        idx += 1
        return entry

    with Database(":memory:") as db:
        client = PriceSnapshotClient(db, fetch_fn=fetch_fn)
        assert client.sync_zone("Outpost Zone") == 1
        assert client.sync_zone("Outpost Zone") == 0
        client.sync_zone("Outpost Zone")
        assert seen_etags[-1] == '"etag-good"'


def test_price_snapshot_client_sync_history_preserves_etag_on_empty_or_non_mapping_payload() -> None:
    gz_history = gzip.compress(
        json.dumps({"trade_zone": "Outpost Zone", "items": {"Bandages": [[1000, 150, 200, 1]]}}).encode(
            "utf-8"
        )
    )
    responses = [
        (200, gz_history, '"h-good"'),
        (200, b"[]", '"h-bad"'),
        (200, b"{}", '"h-check"'),
    ]
    seen_etags: list[Optional[str]] = []
    idx = 0

    def fetch_fn(url: str, *, etag: Optional[str] = None) -> tuple[int, bytes, Optional[str]]:
        nonlocal idx
        seen_etags.append(etag)
        entry = responses[idx]
        idx += 1
        return entry

    with Database(":memory:") as db:
        client = PriceSnapshotClient(db, fetch_fn=fetch_fn)
        assert client.sync_history("Outpost Zone") == 1
        assert client.sync_history("Outpost Zone") == 0
        client.sync_history("Outpost Zone")
        assert seen_etags[-1] == '"h-good"'


def test_price_snapshot_history_fault_injection_and_huge_payload() -> None:
    items = {
        f"Item{i}": [[1000 + j, 50 + j, 60 + j, 2] for j in range(10)]
        for i in range(200)
    }
    gz_history = gzip.compress(
        json.dumps({"trade_zone": "Outpost Zone", "items": items}).encode("utf-8")
    )
    assert len(parse_history_bytes(gz_history)) == 2000
    assert len(parse_snapshot_bytes(b"[]")) == 0
    assert len(parse_history_bytes(b"[]")) == 0

    scripted: list[Any] = [
        (200, gz_history, '"h-1"'),
        (200, b"\x1f\x8b\x08\x00", '"h-bad"'),
        (200, b"{corrupt", '"h-bad"'),
        ConnectionError("drop"),
        (304, b"", '"h-1"'),
    ]
    idx = 0

    def fetch_fn(url: str, *, etag: Optional[str] = None) -> tuple[int, bytes, Optional[str]]:
        nonlocal idx
        entry = scripted[idx]
        idx += 1
        if isinstance(entry, Exception):
            raise entry
        return entry

    with Database(":memory:") as db:
        client = PriceSnapshotClient(db, fetch_fn=fetch_fn)
        assert client.sync_history("Outpost Zone") == 2000
        for _ in range(4):
            assert client.sync_history("Outpost Zone") == 0
        item_count, point_count = db.get_price_history_summary("Outpost Zone")
        assert item_count == 200
        assert point_count == 2000


def test_background_price_fetcher_cache_hit_and_fault_graceful_fallback(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "bg_prices.db"
    clock = FakeClock(10_000.0)
    callbacks = threading.Event()
    calls: list[str] = []

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        term = kwargs["data"]["term"]
        calls.append(term)
        if term == "FailItem":
            raise ConnectionError("offline")
        return HttpResponse(200, _make_dfprofiler_body(term, [(300, 1)]))

    fetcher = BackgroundPriceFetcher(
        str(db_file),
        on_price=callbacks.set,
        transport=transport,
        clock=clock,
        retry_after_seconds=600.0,
    )
    try:
        fetcher.request("Medkit", "Outpost Zone")
        assert callbacks.wait(timeout=2.0) is True
        assert calls == ["Medkit"]
        with Database(db_file) as db:
            rec = db.get_price_cache("Medkit", "Outpost Zone")
            assert rec is not None and rec.market_price == 300
    finally:
        fetcher.stop(timeout=2.0)

    clock2 = FakeClock(20_000.0)
    fail_calls: list[str] = []
    transport_called = threading.Event()
    fired = threading.Event()

    def failing_transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        fail_calls.append(kwargs["data"]["term"])
        transport_called.set()
        return HttpResponse(429, "", {"Retry-After": "120"})

    fetcher2 = BackgroundPriceFetcher(
        str(db_file),
        on_price=fired.set,
        transport=failing_transport,
        clock=clock2,
        retry_after_seconds=600.0,
    )
    try:
        fetcher2.request("RareGun", "Outpost Zone", force=True)
        assert transport_called.wait(timeout=2.0) is True
    finally:
        fetcher2.stop(timeout=2.0)
    assert fail_calls == ["RareGun"]
    assert fired.is_set() is False


def test_background_price_fetcher_deduplicates_unlisted_items_until_retry_window(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "unlisted.db"
    clock = FakeClock(30_000.0)
    calls: list[str] = []

    def transport(method: str, url: str, **kwargs: Any) -> HttpResponse:
        calls.append(kwargs["data"]["term"])
        return HttpResponse(200, json.dumps({"tradelist_maxresults": 0}))

    fetcher = BackgroundPriceFetcher(
        str(db_file),
        on_price=lambda: None,
        transport=transport,
        clock=clock,
        retry_after_seconds=60.0,
    )
    try:
        fetcher.request("GhostItem", "Outpost Zone")
        fetcher.request("GhostItem", "Outpost Zone")
        time.sleep(0.1)
        assert len(calls) == 1
        clock.advance(61.0)
        fetcher.request("GhostItem", "Outpost Zone")
        fetcher.stop(timeout=2.0)
    finally:
        fetcher.stop(timeout=2.0)
    assert len(calls) == 2


class FakeWin32Backend:
    def __init__(self) -> None:
        self.windows: dict[int, dict[str, Any]] = {}
        self.foreground: int = 0
        self.keys_down: set[int] = set()
        self.cursor_pos: tuple[int, int] = (0, 0)
        self.monitor_rect: Optional[WindowRect] = WindowRect(0, 0, 1920, 1080)

    def add_window(
        self,
        hwnd: int,
        title: str,
        process_name: str,
        rect: WindowRect,
        *,
        visible: bool = True,
        style: int = WS_CAPTION,
        ex_style: int = WS_EX_LAYERED,
    ) -> None:
        self.windows[hwnd] = {
            "title": title,
            "process_name": process_name,
            "pid": hwnd * 10,
            "client_rect": rect,
            "window_rect": rect,
            "visible": visible,
            "style": style,
            "ex_style": ex_style,
        }

    def enum_windows(self) -> list[int]:
        return list(self.windows.keys())

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def is_window_visible(self, hwnd: int) -> bool:
        win = self.windows.get(hwnd)
        return bool(win and win["visible"])

    def get_window_text(self, hwnd: int) -> str:
        win = self.windows.get(hwnd)
        return win["title"] if win else ""

    def get_window_pid(self, hwnd: int) -> int:
        win = self.windows.get(hwnd)
        return int(win["pid"]) if win else 0

    def get_process_name(self, pid: int) -> str:
        for win in self.windows.values():
            if win["pid"] == pid:
                return win["process_name"]
        return ""

    def get_client_rect_screen(self, hwnd: int) -> Optional[WindowRect]:
        win = self.windows.get(hwnd)
        return win["client_rect"] if win else None

    def get_window_rect(self, hwnd: int) -> Optional[WindowRect]:
        win = self.windows.get(hwnd)
        return win["window_rect"] if win else None

    def get_foreground_window(self) -> int:
        return self.foreground

    def get_window_long(self, hwnd: int, index: int) -> int:
        win = self.windows[hwnd]
        return win["style"] if index == GWL_STYLE else win["ex_style"]

    def set_window_long(self, hwnd: int, index: int, value: int) -> int:
        win = self.windows[hwnd]
        key = "style" if index == GWL_STYLE else "ex_style"
        prev = win[key]
        win[key] = value
        return prev

    def set_window_pos(
        self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
    ) -> bool:
        win = self.windows.get(hwnd)
        if win is None:
            return False
        if width > 0 and height > 0:
            win["window_rect"] = WindowRect(x, y, x + width, y + height)
            win["client_rect"] = WindowRect(x, y, x + width, y + height)
        return True

    def get_monitor_rect_for_window(self, hwnd: int) -> Optional[WindowRect]:
        return self.monitor_rect

    def is_key_down(self, vk_code: int) -> bool:
        return vk_code in self.keys_down

    def get_cursor_pos(self) -> tuple[int, int]:
        return self.cursor_pos


class FakeGrabber:
    def __init__(self, image: Optional[Image.Image] = None) -> None:
        self.image = image if image is not None else Image.new("RGB", (64, 32), (20, 20, 20))
        self.fail_with: Optional[Exception] = None
        self.calls = 0
        self.closed = False

    def grab_region(
        self, window_rect: WindowRect, region: NormalizedRegion
    ) -> Image.Image:
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        return self.image

    def close(self) -> None:
        self.closed = True


class FakeOcrBackend:
    def __init__(self) -> None:
        self.fail_with: Optional[Exception] = None
        self.xp_reading: Optional[XpReading] = None
        self.cash_reading: Optional[CashReading] = None
        self.boost_reading: Optional[ExpBoostReading] = None
        self.loot_reading: Optional[LootReading] = None
        self.loot_text: str = ""
        self.outpost_reading: Optional[OutpostSidebarReading] = None

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    def read_xp(self, image: Image.Image) -> tuple[Optional[XpReading], OcrResult]:
        self._maybe_fail()
        return self.xp_reading, OcrResult(text="XP", confidence=0.9)

    def read_cash(self, image: Image.Image) -> tuple[Optional[CashReading], OcrResult]:
        self._maybe_fail()
        return self.cash_reading, OcrResult(text="$100", confidence=0.9)

    def read_loot(self, image: Image.Image) -> tuple[Optional[LootReading], OcrResult]:
        self._maybe_fail()
        return self.loot_reading, OcrResult(text=self.loot_text, confidence=0.9)

    def read_exp_boost(
        self, image: Image.Image
    ) -> tuple[Optional[ExpBoostReading], OcrResult]:
        self._maybe_fail()
        return self.boost_reading, OcrResult(text="EXP BOOST", confidence=0.9)

    def read_outpost_sidebar(
        self, image: Image.Image
    ) -> tuple[Optional[OutpostSidebarReading], OcrResult]:
        self._maybe_fail()
        return self.outpost_reading, OcrResult(text="OUTPOST", confidence=0.9)


def test_win32_window_helper_borderless_click_through_and_filtering() -> None:
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier Market - Chrome", "chrome.exe", WindowRect(0, 0, 800, 600))
    backend.add_window(2, "DF Companion", "DeadFrontier.exe", WindowRect(0, 0, 400, 300))
    backend.add_window(3, "Dead Frontier", "DeadFrontier.exe", WindowRect(10, 10, 1290, 730))
    backend.foreground = 3
    helper = Win32WindowHelper(backend=backend)

    found = helper.find_game_window()
    assert found is not None and found.hwnd == 3

    assert helper.enable_borderless(3) is True
    assert helper.is_borderless(3) is True
    assert helper.enable_borderless(3) is True
    assert helper.toggle_borderless(3) is False
    assert helper.is_borderless(3) is False

    assert helper.enable_borderless(3) is True
    backend.windows.pop(3)
    assert helper.restore_borderless(3) is False
    assert helper.find_game_window() is None

    backend.add_window(4, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 800, 600))
    style_on = helper.set_click_through(4, True)
    assert (style_on & WS_EX_LAYERED) and (style_on & WS_EX_TRANSPARENT)
    assert helper.is_click_through(4) is True
    style_off = helper.set_click_through(4, False)
    assert (style_off & WS_EX_LAYERED) and not (style_off & WS_EX_TRANSPARENT)
    assert helper.is_click_through(4) is False


def test_win32_key_release_poller_foreground_gating_and_key_switching() -> None:
    backend = FakeWin32Backend()
    poller = KeyReleasePoller(backend=backend, key="f", require_foreground=True)
    assert poller.vk_code == VK_F

    backend.keys_down.add(VK_F)
    assert poller.poll(is_target_foreground=False) is False
    backend.keys_down.clear()
    assert poller.poll(is_target_foreground=True) is False

    backend.keys_down.add(VK_F)
    assert poller.poll(is_target_foreground=True) is False
    backend.keys_down.clear()
    assert poller.poll(is_target_foreground=True) is True

    poller.set_key("E")
    assert poller.vk_code == VK_E
    assert virtual_key_code("0x46") == VK_F
    with pytest.raises(ValueError):
        virtual_key_code("")
    with pytest.raises(ValueError):
        virtual_key_code(0)


@hyp_settings(max_examples=40, deadline=None)
@given(
    left=st.integers(min_value=-2000, max_value=2000),
    top=st.integers(min_value=-2000, max_value=2000),
    width=st.integers(min_value=0, max_value=3840),
    height=st.integers(min_value=0, max_value=2160),
    rx=st.floats(min_value=-0.5, max_value=1.5, allow_nan=False, allow_infinity=False),
    ry=st.floats(min_value=-0.5, max_value=1.5, allow_nan=False, allow_infinity=False),
    rw=st.floats(min_value=-0.2, max_value=1.5, allow_nan=False, allow_infinity=False),
    rh=st.floats(min_value=-0.2, max_value=1.5, allow_nan=False, allow_infinity=False),
)
def test_screen_grabber_region_to_pixel_rect_invariants(
    left: int,
    top: int,
    width: int,
    height: int,
    rx: float,
    ry: float,
    rw: float,
    rh: float,
) -> None:
    win = WindowRect(left, top, left + width, top + height)
    rect = region_to_pixel_rect(win, NormalizedRegion(rx, ry, rw, rh))
    if not win.is_valid or rect.width == 0 or rect.height == 0:
        assert not rect.is_valid
        return
    assert rect.is_valid
    assert win.left <= rect.left < rect.right <= win.right
    assert win.top <= rect.top < rect.bottom <= win.bottom


def test_screen_grabber_rejects_invalid_pixel_rect() -> None:
    grabber = ScreenGrabber(mss_factory=lambda: None)
    with pytest.raises(ValueError):
        grabber.grab_rect(PixelRect(0, 0, 0, 10))
    with pytest.raises(ValueError):
        grabber.grab_region(WindowRect(0, 0, 0, 0), NormalizedRegion(0.0, 0.0, 0.5, 0.5))


@hyp_settings(max_examples=40, deadline=None)
@given(
    kind=st.sampled_from(["solid", "noise", "extreme_wide", "extreme_tall", "tiny", "empty"]),
    mode=st.sampled_from(["RGB", "L", "RGBA"]),
    color=st.tuples(
        st.integers(0, 255), st.integers(0, 255), st.integers(0, 255)
    ),
    seed=st.integers(0, 10_000),
)
def test_image_preprocessors_handle_solid_noisy_and_extreme_aspect_images(
    kind: str, mode: str, color: tuple[int, int, int], seed: int
) -> None:
    if kind == "empty":
        img = Image.new(mode, (0, 0))
    elif kind == "tiny":
        img = Image.new(mode, (1, 1), color if mode != "L" else color[0])
    elif kind == "extreme_wide":
        img = Image.new(mode, (500, 1), color if mode != "L" else color[0])
    elif kind == "extreme_tall":
        img = Image.new(mode, (1, 500), color if mode != "L" else color[0])
    elif kind == "solid":
        img = Image.new(mode, (40, 20), color if mode != "L" else color[0])
    else:
        rng = np.random.default_rng(seed)
        channels = 1 if mode == "L" else (4 if mode == "RGBA" else 3)
        shape = (20, 40) if channels == 1 else (20, 40, channels)
        arr = rng.integers(0, 256, size=shape, dtype=np.uint8)
        img = Image.fromarray(arr, mode=mode)

    hud = preprocess_hud_crop(img, scale=1, pad=4)
    loot = preprocess_loot_crop(img, scale=1, pad=4)
    white = preprocess_white_hud_crop(img, scale=1, pad=4, include_yellow=False)
    yellow = preprocess_white_hud_crop(img, scale=1, pad=4, include_yellow=True)
    for out in (hud, loot, white, yellow):
        assert isinstance(out, Image.Image)
        assert out.mode == "RGB"

    mask = to_hud_text_mask(img, include_yellow=True)
    gray = to_diff_gray(img)
    assert mask.dtype == np.uint8
    assert gray.dtype == np.uint8
    assert 0.0 <= frame_diff_score(img, img) <= 1.0
    assert isinstance(_looks_like_loot_modal(gray), bool)


def test_capture_worker_window_closed_mid_poll_and_recovery() -> None:
    clock = FakeClock(1000.0)
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
    backend.foreground = 1
    grabber = FakeGrabber()
    ocr = FakeOcrBackend()
    ocr.xp_reading = XpReading(level=50, current_xp=100, target_xp=1000, percent=10.0, precision_step=10)
    statuses: list[str] = []

    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=grabber,
        ocr_engine=ocr,
        poll_interval_seconds=0.05,
        on_status_change=statuses.append,
        clock=clock,
    )

    ev1 = worker.poll_once()
    assert ev1 is not None and ev1.xp is not None
    assert worker.status == CaptureStatus.TRACKING.value

    grabber.fail_with = RuntimeError("window closed mid-grab")
    with pytest.raises(RuntimeError):
        worker.poll_once()

    grabber.fail_with = None
    backend.windows.clear()
    ev_none = worker.poll_once()
    assert ev_none is None
    assert worker.status == CaptureStatus.WAITING.value

    backend.add_window(2, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
    backend.foreground = 2
    ev2 = worker.poll_once()
    assert ev2 is not None and ev2.xp is not None
    assert worker.status == CaptureStatus.TRACKING.value
    assert statuses == [
        CaptureStatus.TRACKING.value,
        CaptureStatus.WAITING.value,
        CaptureStatus.TRACKING.value,
    ]


def test_capture_worker_0x0_crop_and_empty_regions() -> None:
    clock = FakeClock(2000.0)
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
    backend.foreground = 1
    grabber = FakeGrabber(image=Image.new("RGB", (0, 0)))
    ocr = FakeOcrBackend()
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=grabber,
        ocr_engine=ocr,
        clock=clock,
    )
    ev = worker.poll_once()
    assert ev is not None

    worker.set_regions({})
    ev_empty = worker.poll_once()
    assert ev_empty is not None
    assert ev_empty.raw_texts == {}


def test_capture_worker_rapid_reconfiguration_and_start_stop_storm() -> None:
    clock = FakeClock(3000.0)
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
    backend.foreground = 1
    grabber = FakeGrabber()
    ocr = FakeOcrBackend()
    ocr.loot_reading = LootReading(kind=LootKind.ITEM, item_name="Bandages", quantity=1)
    ocr.loot_text = "ITEM FOUND\nBandages"
    errors: list[Exception] = []

    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=grabber,
        ocr_engine=ocr,
        poll_interval_seconds=0.05,
        on_error=errors.append,
        clock=clock,
    )

    for cycle in range(3):
        worker.start()
        assert worker.is_running is True
        worker.set_regions(OUTPOST_CAPTURE_REGIONS if cycle % 2 == 0 else INNER_CITY_CAPTURE_REGIONS)
        worker.set_outpost_mode(cycle % 2 == 0)
        worker.set_loot_key("E" if cycle % 2 == 0 else "F")
        worker.set_poll_interval(0.03)
        worker.trigger_loot_snapshot()
        time.sleep(0.06)
        worker.stop(timeout=2.0)
        assert worker.is_running is False

    assert errors == []


@hyp_settings(max_examples=40, deadline=None)
@given(
    ops=st.lists(
        st.sampled_from(
            [
                "poll",
                "toggle_window",
                "toggle_fg",
                "toggle_outpost",
                "empty_regions",
                "default_regions",
                "manual_loot",
                "key_down",
                "key_up",
                "ocr_error",
            ]
        ),
        min_size=1,
        max_size=20,
    )
)
def test_capture_worker_stateful_poll_storm(ops: list[str]) -> None:
    clock = FakeClock(4000.0)
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
    backend.foreground = 1
    grabber = FakeGrabber()
    ocr = FakeOcrBackend()
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=grabber,
        ocr_engine=ocr,
        clock=clock,
    )

    for op in ops:
        clock.advance(1.0)
        if op == "toggle_window":
            if 1 in backend.windows:
                backend.windows.pop(1)
            else:
                backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1280, 720))
        elif op == "toggle_fg":
            backend.foreground = 0 if backend.foreground == 1 else 1
        elif op == "toggle_outpost":
            worker.set_outpost_mode(not worker._outpost_mode)
        elif op == "empty_regions":
            worker.set_regions({})
        elif op == "default_regions":
            worker.set_regions(DEFAULT_CAPTURE_REGIONS)
        elif op == "manual_loot":
            worker.trigger_loot_snapshot()
        elif op == "key_down":
            backend.keys_down.add(VK_F)
        elif op == "key_up":
            backend.keys_down.discard(VK_F)
        elif op == "ocr_error":
            ocr.fail_with = RuntimeError("ocr glitch")
            try:
                worker.poll_once()
            except RuntimeError:
                pass
            ocr.fail_with = None
            continue
        worker.poll_once()


def test_capture_worker_loot_decision_edges() -> None:
    clock = FakeClock(5000.0)
    backend = FakeWin32Backend()
    backend.add_window(1, "Dead Frontier", "DeadFrontier.exe", WindowRect(0, 0, 1000, 1000))
    backend.foreground = 1
    events: list[CaptureEvent] = []
    worker = CaptureWorker(
        window_helper=Win32WindowHelper(backend=backend),
        grabber=FakeGrabber(),
        ocr_engine=FakeOcrBackend(),
        on_event=events.append,
        clock=clock,
    )
    rect = WindowRect(0, 0, 1000, 1000)
    loot_region = NormalizedRegion(0.2, 0.3, 0.5, 0.3)

    backend.keys_down.add(VK_E)
    worker._check_loot_decision(rect, loot_region, 1.0)
    assert events[-1].loot_decision == "taken"

    worker._decision_sent = False
    worker._prev_t_down = False
    backend.keys_down = {VK_T}
    worker._check_loot_decision(rect, loot_region, 2.0)
    assert events[-1].loot_decision == "discarded"

    worker._decision_sent = False
    worker._prev_lbtn_down = False
    backend.keys_down = {VK_LBUTTON}
    backend.cursor_pos = (600, 450)
    worker._check_loot_decision(rect, loot_region, 3.0)
    assert events[-1].loot_decision == "discarded"
