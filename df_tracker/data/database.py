from __future__ import annotations

import csv
from dataclasses import replace
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Iterable, Optional, Union

from df_tracker.core.models import (
    LootEventRecord,
    OcrAliasRecord,
    PriceCacheRecord,
    PriceHistoryPoint,
    SampleRecord,
    SessionRecord,
    TimerRecord,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL,
    ended_at REAL,
    active_seconds REAL NOT NULL DEFAULT 0.0,
    tag TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    start_level INTEGER,
    end_level INTEGER,
    xp_gained INTEGER NOT NULL DEFAULT 0,
    xp_lost INTEGER NOT NULL DEFAULT 0,
    net_xp INTEGER NOT NULL DEFAULT 0,
    deaths INTEGER NOT NULL DEFAULT 0,
    level_ups INTEGER NOT NULL DEFAULT 0,
    boost_multiplier REAL NOT NULL DEFAULT 1.0,
    session_xp_per_hour REAL NOT NULL DEFAULT 0.0,
    base_xp_per_hour REAL NOT NULL DEFAULT 0.0,
    cash_gained INTEGER NOT NULL DEFAULT 0,
    session_cash_per_hour REAL NOT NULL DEFAULT 0.0,
    loot_scrap_total INTEGER NOT NULL DEFAULT 0,
    loot_market_total INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    timestamp REAL NOT NULL,
    active_seconds REAL NOT NULL DEFAULT 0.0,
    level INTEGER,
    current_xp INTEGER,
    target_xp INTEGER,
    xp_gained INTEGER NOT NULL DEFAULT 0,
    xp_lost INTEGER NOT NULL DEFAULT 0,
    net_xp INTEGER NOT NULL DEFAULT 0,
    session_xp_per_hour REAL NOT NULL DEFAULT 0.0,
    rolling_xp_per_hour REAL NOT NULL DEFAULT 0.0,
    cash INTEGER,
    cash_gained INTEGER NOT NULL DEFAULT 0,
    session_cash_per_hour REAL NOT NULL DEFAULT 0.0,
    rolling_cash_per_hour REAL NOT NULL DEFAULT 0.0
);

CREATE INDEX IF NOT EXISTS idx_samples_session_ts
    ON samples (session_id, timestamp);

CREATE TABLE IF NOT EXISTS loot_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    timestamp REAL NOT NULL,
    raw_ocr_text TEXT NOT NULL DEFAULT '',
    item_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'item',
    quantity INTEGER NOT NULL DEFAULT 1,
    cash_value INTEGER NOT NULL DEFAULT 0,
    scrap_value INTEGER NOT NULL DEFAULT 0,
    market_value INTEGER NOT NULL DEFAULT 0,
    best_action TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 1.0,
    crop_path TEXT NOT NULL DEFAULT '',
    corrected INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_loot_events_session_ts
    ON loot_events (session_id, timestamp);

CREATE TABLE IF NOT EXISTS price_cache (
    item_name TEXT NOT NULL,
    trade_zone TEXT NOT NULL DEFAULT 'Global',
    market_price INTEGER NOT NULL,
    min_price INTEGER,
    avg_price INTEGER,
    sample_count INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (item_name, trade_zone)
);

CREATE TABLE IF NOT EXISTS price_history (
    item_name TEXT NOT NULL,
    trade_zone TEXT NOT NULL DEFAULT 'Outpost Zone',
    timestamp REAL NOT NULL,
    min_price INTEGER NOT NULL,
    avg_price INTEGER,
    sample_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (item_name, trade_zone, timestamp)
);

CREATE INDEX IF NOT EXISTS idx_price_history_zone_item_ts
    ON price_history (trade_zone, item_name, timestamp);

CREATE TABLE IF NOT EXISTS ocr_aliases (
    raw_text TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS timers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'custom',
    duration_seconds REAL NOT NULL,
    started_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    alerted_5m INTEGER NOT NULL DEFAULT 0,
    alerted_1m INTEGER NOT NULL DEFAULT 0,
    alerted_expired INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _finite_float(value: float, default: float = 0.0) -> float:
    f = float(value)
    return f if math.isfinite(f) else default


def _compact_item_key(name: str) -> str:
    lowered = str(name or "").strip().lower()
    lowered = re.sub(r"(?<=[a-z])0|0(?=[a-z])", "o", lowered)
    return re.sub(r"[^a-z0-9]", "", lowered)


class Database:
    def __init__(self, db_path: Union[Path, str] = ":memory:") -> None:
        self.db_path: Union[Path, str] = (
            Path(db_path) if db_path != ":memory:" else ":memory:"
        )
        if isinstance(self.db_path, Path):
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA busy_timeout = 10000")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute("PRAGMA temp_store = MEMORY")
            self._conn.execute("PRAGMA cache_size = -8000")
        self._init_schema()
        self._price_compact_index: dict[str, dict[str, str]] = {}

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionRecord:
        return SessionRecord(
            id=row["id"],
            started_at=float(row["started_at"] or 0.0),
            ended_at=row["ended_at"],
            active_seconds=float(row["active_seconds"] or 0.0),
            tag=row["tag"],
            notes=row["notes"],
            start_level=row["start_level"],
            end_level=row["end_level"],
            xp_gained=row["xp_gained"],
            xp_lost=row["xp_lost"],
            net_xp=row["net_xp"],
            deaths=row["deaths"],
            level_ups=row["level_ups"],
            boost_multiplier=float(row["boost_multiplier"] or 1.0),
            session_xp_per_hour=float(row["session_xp_per_hour"] or 0.0),
            base_xp_per_hour=float(row["base_xp_per_hour"] or 0.0),
            cash_gained=row["cash_gained"],
            session_cash_per_hour=float(row["session_cash_per_hour"] or 0.0),
            loot_scrap_total=row["loot_scrap_total"],
            loot_market_total=row["loot_market_total"],
        )

    def create_session(self, session: SessionRecord) -> SessionRecord:
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO sessions (
                    started_at, ended_at, active_seconds, tag, notes,
                    start_level, end_level, xp_gained, xp_lost, net_xp,
                    deaths, level_ups, boost_multiplier,
                    session_xp_per_hour, base_xp_per_hour,
                    cash_gained, session_cash_per_hour,
                    loot_scrap_total, loot_market_total
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _finite_float(session.started_at),
                    None if session.ended_at is None else _finite_float(session.ended_at),
                    _finite_float(session.active_seconds),
                    session.tag,
                    session.notes,
                    session.start_level,
                    session.end_level,
                    session.xp_gained,
                    session.xp_lost,
                    session.net_xp,
                    session.deaths,
                    session.level_ups,
                    _finite_float(session.boost_multiplier, 1.0),
                    _finite_float(session.session_xp_per_hour),
                    _finite_float(session.base_xp_per_hour),
                    session.cash_gained,
                    _finite_float(session.session_cash_per_hour),
                    session.loot_scrap_total,
                    session.loot_market_total,
                ),
            )
            return replace(session, id=cursor.lastrowid)

    def get_session(self, session_id: int) -> Optional[SessionRecord]:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def list_sessions(
        self, limit: Optional[int] = None, tag: Optional[str] = None
    ) -> list[SessionRecord]:
        sql = "SELECT * FROM sessions"
        params: list[object] = []
        if tag is not None:
            sql += " WHERE tag = ?"
            params.append(tag)
        sql += " ORDER BY started_at DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_session(row) for row in rows]

    def update_session(self, session: SessionRecord) -> bool:
        if session.id is None:
            raise ValueError("Cannot update SessionRecord without id")
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE sessions SET
                    started_at = ?, ended_at = ?, active_seconds = ?,
                    tag = ?, notes = ?, start_level = ?, end_level = ?,
                    xp_gained = ?, xp_lost = ?, net_xp = ?,
                    deaths = ?, level_ups = ?, boost_multiplier = ?,
                    session_xp_per_hour = ?, base_xp_per_hour = ?,
                    cash_gained = ?, session_cash_per_hour = ?,
                    loot_scrap_total = ?, loot_market_total = ?
                WHERE id = ?
                """,
                (
                    _finite_float(session.started_at),
                    None if session.ended_at is None else _finite_float(session.ended_at),
                    _finite_float(session.active_seconds),
                    session.tag,
                    session.notes,
                    session.start_level,
                    session.end_level,
                    session.xp_gained,
                    session.xp_lost,
                    session.net_xp,
                    session.deaths,
                    session.level_ups,
                    _finite_float(session.boost_multiplier, 1.0),
                    _finite_float(session.session_xp_per_hour),
                    _finite_float(session.base_xp_per_hour),
                    session.cash_gained,
                    _finite_float(session.session_cash_per_hour),
                    session.loot_scrap_total,
                    session.loot_market_total,
                    session.id,
                ),
            )
            return cursor.rowcount > 0

    def delete_session(self, session_id: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM sessions WHERE id = ?", (session_id,)
            )
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_sample(row: sqlite3.Row) -> SampleRecord:
        return SampleRecord(
            id=row["id"],
            session_id=row["session_id"],
            timestamp=float(row["timestamp"] or 0.0),
            active_seconds=float(row["active_seconds"] or 0.0),
            level=row["level"],
            current_xp=row["current_xp"],
            target_xp=row["target_xp"],
            xp_gained=row["xp_gained"],
            xp_lost=row["xp_lost"],
            net_xp=row["net_xp"],
            session_xp_per_hour=float(row["session_xp_per_hour"] or 0.0),
            rolling_xp_per_hour=float(row["rolling_xp_per_hour"] or 0.0),
            cash=row["cash"],
            cash_gained=row["cash_gained"],
            session_cash_per_hour=float(row["session_cash_per_hour"] or 0.0),
            rolling_cash_per_hour=float(row["rolling_cash_per_hour"] or 0.0),
        )

    def save_sample_and_session(
        self, sample: SampleRecord, session: SessionRecord
    ) -> SampleRecord:
        if session.id is None:
            raise ValueError("Cannot update SessionRecord without id")
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO samples (
                    session_id, timestamp, active_seconds,
                    level, current_xp, target_xp,
                    xp_gained, xp_lost, net_xp,
                    session_xp_per_hour, rolling_xp_per_hour,
                    cash, cash_gained,
                    session_cash_per_hour, rolling_cash_per_hour
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample.session_id,
                    _finite_float(sample.timestamp),
                    _finite_float(sample.active_seconds),
                    sample.level,
                    sample.current_xp,
                    sample.target_xp,
                    sample.xp_gained,
                    sample.xp_lost,
                    sample.net_xp,
                    _finite_float(sample.session_xp_per_hour),
                    _finite_float(sample.rolling_xp_per_hour),
                    sample.cash,
                    sample.cash_gained,
                    _finite_float(sample.session_cash_per_hour),
                    _finite_float(sample.rolling_cash_per_hour),
                ),
            )
            self._conn.execute(
                """
                UPDATE sessions SET
                    started_at = ?, ended_at = ?, active_seconds = ?,
                    tag = ?, notes = ?, start_level = ?, end_level = ?,
                    xp_gained = ?, xp_lost = ?, net_xp = ?,
                    deaths = ?, level_ups = ?, boost_multiplier = ?,
                    session_xp_per_hour = ?, base_xp_per_hour = ?,
                    cash_gained = ?, session_cash_per_hour = ?,
                    loot_scrap_total = ?, loot_market_total = ?
                WHERE id = ?
                """,
                (
                    _finite_float(session.started_at),
                    None if session.ended_at is None else _finite_float(session.ended_at),
                    _finite_float(session.active_seconds),
                    session.tag,
                    session.notes,
                    session.start_level,
                    session.end_level,
                    session.xp_gained,
                    session.xp_lost,
                    session.net_xp,
                    session.deaths,
                    session.level_ups,
                    _finite_float(session.boost_multiplier, 1.0),
                    _finite_float(session.session_xp_per_hour),
                    _finite_float(session.base_xp_per_hour),
                    session.cash_gained,
                    _finite_float(session.session_cash_per_hour),
                    session.loot_scrap_total,
                    session.loot_market_total,
                    session.id,
                ),
            )
            return replace(sample, id=cursor.lastrowid)

    def add_sample(self, sample: SampleRecord) -> SampleRecord:
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO samples (
                    session_id, timestamp, active_seconds,
                    level, current_xp, target_xp,
                    xp_gained, xp_lost, net_xp,
                    session_xp_per_hour, rolling_xp_per_hour,
                    cash, cash_gained,
                    session_cash_per_hour, rolling_cash_per_hour
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample.session_id,
                    _finite_float(sample.timestamp),
                    _finite_float(sample.active_seconds),
                    sample.level,
                    sample.current_xp,
                    sample.target_xp,
                    sample.xp_gained,
                    sample.xp_lost,
                    sample.net_xp,
                    _finite_float(sample.session_xp_per_hour),
                    _finite_float(sample.rolling_xp_per_hour),
                    sample.cash,
                    sample.cash_gained,
                    _finite_float(sample.session_cash_per_hour),
                    _finite_float(sample.rolling_cash_per_hour),
                ),
            )
            return replace(sample, id=cursor.lastrowid)

    def get_sample(self, sample_id: int) -> Optional[SampleRecord]:
        row = self._conn.execute(
            "SELECT * FROM samples WHERE id = ?", (sample_id,)
        ).fetchone()
        return self._row_to_sample(row) if row is not None else None

    def list_samples(self, session_id: int) -> list[SampleRecord]:
        rows = self._conn.execute(
            "SELECT * FROM samples WHERE session_id = ? ORDER BY timestamp ASC, id ASC",
            (session_id,),
        ).fetchall()
        return [self._row_to_sample(row) for row in rows]

    def update_sample(self, sample: SampleRecord) -> bool:
        if sample.id is None:
            raise ValueError("Cannot update SampleRecord without id")
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE samples SET
                    session_id = ?, timestamp = ?, active_seconds = ?,
                    level = ?, current_xp = ?, target_xp = ?,
                    xp_gained = ?, xp_lost = ?, net_xp = ?,
                    session_xp_per_hour = ?, rolling_xp_per_hour = ?,
                    cash = ?, cash_gained = ?,
                    session_cash_per_hour = ?, rolling_cash_per_hour = ?
                WHERE id = ?
                """,
                (
                    sample.session_id,
                    _finite_float(sample.timestamp),
                    _finite_float(sample.active_seconds),
                    sample.level,
                    sample.current_xp,
                    sample.target_xp,
                    sample.xp_gained,
                    sample.xp_lost,
                    sample.net_xp,
                    _finite_float(sample.session_xp_per_hour),
                    _finite_float(sample.rolling_xp_per_hour),
                    sample.cash,
                    sample.cash_gained,
                    _finite_float(sample.session_cash_per_hour),
                    _finite_float(sample.rolling_cash_per_hour),
                    sample.id,
                ),
            )
            return cursor.rowcount > 0

    def delete_sample(self, sample_id: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM samples WHERE id = ?", (sample_id,)
            )
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_loot_event(row: sqlite3.Row) -> LootEventRecord:
        return LootEventRecord(
            id=row["id"],
            session_id=row["session_id"],
            timestamp=row["timestamp"],
            raw_ocr_text=row["raw_ocr_text"],
            item_name=row["item_name"],
            kind=row["kind"],
            quantity=row["quantity"],
            cash_value=row["cash_value"],
            scrap_value=row["scrap_value"],
            market_value=row["market_value"],
            best_action=row["best_action"],
            confidence=row["confidence"],
            crop_path=row["crop_path"],
            corrected=bool(row["corrected"]),
        )

    def add_loot_event(self, event: LootEventRecord) -> LootEventRecord:
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO loot_events (
                    session_id, timestamp, raw_ocr_text, item_name, kind,
                    quantity, cash_value, scrap_value, market_value,
                    best_action, confidence, crop_path, corrected
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.session_id,
                    event.timestamp,
                    event.raw_ocr_text,
                    event.item_name,
                    event.kind,
                    event.quantity,
                    event.cash_value,
                    event.scrap_value,
                    event.market_value,
                    event.best_action,
                    event.confidence,
                    event.crop_path,
                    int(event.corrected),
                ),
            )
            return replace(event, id=cursor.lastrowid)

    def get_loot_event(self, event_id: int) -> Optional[LootEventRecord]:
        row = self._conn.execute(
            "SELECT * FROM loot_events WHERE id = ?", (event_id,)
        ).fetchone()
        return self._row_to_loot_event(row) if row is not None else None

    def list_loot_events(self, session_id: int) -> list[LootEventRecord]:
        rows = self._conn.execute(
            "SELECT * FROM loot_events WHERE session_id = ? ORDER BY timestamp ASC, id ASC",
            (session_id,),
        ).fetchall()
        return [self._row_to_loot_event(row) for row in rows]

    def update_loot_event(self, event: LootEventRecord) -> bool:
        if event.id is None:
            raise ValueError("Cannot update LootEventRecord without id")
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE loot_events SET
                    session_id = ?, timestamp = ?, raw_ocr_text = ?,
                    item_name = ?, kind = ?, quantity = ?,
                    cash_value = ?, scrap_value = ?, market_value = ?,
                    best_action = ?, confidence = ?, crop_path = ?,
                    corrected = ?
                WHERE id = ?
                """,
                (
                    event.session_id,
                    event.timestamp,
                    event.raw_ocr_text,
                    event.item_name,
                    event.kind,
                    event.quantity,
                    event.cash_value,
                    event.scrap_value,
                    event.market_value,
                    event.best_action,
                    event.confidence,
                    event.crop_path,
                    int(event.corrected),
                    event.id,
                ),
            )
            return cursor.rowcount > 0

    def delete_loot_event(self, event_id: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM loot_events WHERE id = ?", (event_id,)
            )
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_price_cache(row: sqlite3.Row) -> PriceCacheRecord:
        return PriceCacheRecord(
            item_name=row["item_name"],
            trade_zone=row["trade_zone"],
            market_price=row["market_price"],
            min_price=row["min_price"],
            avg_price=row["avg_price"],
            sample_count=row["sample_count"],
            updated_at=row["updated_at"],
        )

    def bulk_upsert_price_cache(self, entries: Iterable[PriceCacheRecord]) -> int:
        entry_list = list(entries)
        rows = [
            (
                entry.item_name,
                entry.trade_zone,
                entry.market_price,
                entry.min_price,
                entry.avg_price,
                entry.sample_count,
                entry.updated_at,
            )
            for entry in entry_list
        ]
        if not rows:
            return 0
        history_rows = [
            (
                entry.item_name,
                entry.trade_zone,
                float(entry.updated_at),
                int(entry.min_price if entry.min_price is not None else entry.market_price),
                int(entry.avg_price) if entry.avg_price is not None else None,
                int(entry.sample_count),
            )
            for entry in entry_list
            if int(entry.min_price if entry.min_price is not None else entry.market_price) > 0
        ]
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO price_cache (
                    item_name, trade_zone, market_price, min_price,
                    avg_price, sample_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_name, trade_zone) DO UPDATE SET
                    market_price = excluded.market_price,
                    min_price = excluded.min_price,
                    avg_price = excluded.avg_price,
                    sample_count = excluded.sample_count,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            if history_rows:
                self._conn.executemany(
                    """
                    INSERT OR REPLACE INTO price_history (
                        item_name, trade_zone, timestamp, min_price,
                        avg_price, sample_count
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    history_rows,
                )
        self._price_compact_index.clear()
        return len(rows)

    def upsert_price_cache(self, entry: PriceCacheRecord) -> PriceCacheRecord:
        min_val = int(entry.min_price if entry.min_price is not None else entry.market_price)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO price_cache (
                    item_name, trade_zone, market_price, min_price,
                    avg_price, sample_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_name, trade_zone) DO UPDATE SET
                    market_price = excluded.market_price,
                    min_price = excluded.min_price,
                    avg_price = excluded.avg_price,
                    sample_count = excluded.sample_count,
                    updated_at = excluded.updated_at
                """,
                (
                    entry.item_name,
                    entry.trade_zone,
                    entry.market_price,
                    entry.min_price,
                    entry.avg_price,
                    entry.sample_count,
                    entry.updated_at,
                ),
            )
            if min_val > 0:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO price_history (
                        item_name, trade_zone, timestamp, min_price,
                        avg_price, sample_count
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.item_name,
                        entry.trade_zone,
                        float(entry.updated_at),
                        min_val,
                        int(entry.avg_price) if entry.avg_price is not None else None,
                        int(entry.sample_count),
                    ),
                )
        self._price_compact_index.pop(entry.trade_zone, None)
        return entry

    def get_price_cache(
        self, item_name: str, trade_zone: str = "Global"
    ) -> Optional[PriceCacheRecord]:
        row = self._conn.execute(
            "SELECT * FROM price_cache WHERE item_name = ? AND trade_zone = ?",
            (item_name, trade_zone),
        ).fetchone()
        if row is None:
            row = self._conn.execute(
                "SELECT * FROM price_cache WHERE LOWER(item_name) = LOWER(?) AND trade_zone = ? LIMIT 1",
                (item_name, trade_zone),
            ).fetchone()
        if row is None:
            target_key = _compact_item_key(item_name)
            if target_key:
                zone_index = self._price_compact_index.get(trade_zone)
                if zone_index is None:
                    zone_index = {}
                    all_rows = self._conn.execute(
                        "SELECT item_name, updated_at FROM price_cache WHERE trade_zone = ? ORDER BY updated_at ASC",
                        (trade_zone,),
                    ).fetchall()
                    for r in all_rows:
                        r_name = str(r["item_name"])
                        ck = _compact_item_key(r_name)
                        if not ck:
                            continue
                        prev = zone_index.get(ck)
                        # Prefer Title/mixed-case canonical names over ALL-CAPS OCR keys.
                        if prev is None or (prev.isupper() and not r_name.isupper()) or (
                            prev.isupper() == r_name.isupper()
                        ):
                            zone_index[ck] = r_name
                    self._price_compact_index[trade_zone] = zone_index
                canonical = zone_index.get(target_key)
                if canonical is not None:
                    row = self._conn.execute(
                        "SELECT * FROM price_cache WHERE item_name = ? AND trade_zone = ?",
                        (canonical, trade_zone),
                    ).fetchone()
        return self._row_to_price_cache(row) if row is not None else None

    def get_price_cache_summary(
        self, trade_zone: Optional[str] = None
    ) -> tuple[int, Optional[float]]:
        zone = str(trade_zone or "").strip()
        if zone:
            row = self._conn.execute(
                "SELECT COUNT(*), MAX(updated_at) FROM price_cache WHERE trade_zone = ?",
                (zone,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*), MAX(updated_at) FROM price_cache"
            ).fetchone()
        if row is None:
            return 0, None
        return int(row[0] or 0), float(row[1]) if row[1] is not None else None

    def list_price_cache(
        self, trade_zone: Optional[str] = None
    ) -> list[PriceCacheRecord]:
        if trade_zone is None:
            rows = self._conn.execute(
                "SELECT * FROM price_cache ORDER BY item_name ASC, trade_zone ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM price_cache WHERE trade_zone = ? ORDER BY item_name ASC",
                (trade_zone,),
            ).fetchall()
        return [self._row_to_price_cache(row) for row in rows]

    def delete_price_cache(self, item_name: str, trade_zone: str = "Global") -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM price_cache WHERE item_name = ? AND trade_zone = ?",
                (item_name, trade_zone),
            )
            self._price_compact_index.pop(trade_zone, None)
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_price_history(row: sqlite3.Row) -> PriceHistoryPoint:
        return PriceHistoryPoint(
            item_name=row["item_name"],
            trade_zone=row["trade_zone"],
            timestamp=float(row["timestamp"]),
            min_price=int(row["min_price"]),
            avg_price=int(row["avg_price"]) if row["avg_price"] is not None else None,
            sample_count=int(row["sample_count"] or 0),
        )

    def record_price_history(self, point: PriceHistoryPoint) -> None:
        if int(point.min_price) <= 0:
            return
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO price_history (
                    item_name, trade_zone, timestamp, min_price,
                    avg_price, sample_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    point.item_name,
                    point.trade_zone,
                    float(point.timestamp),
                    int(point.min_price),
                    int(point.avg_price) if point.avg_price is not None else None,
                    int(point.sample_count),
                ),
            )

    def bulk_insert_price_history(self, points: Iterable[PriceHistoryPoint]) -> int:
        rows = [
            (
                point.item_name,
                point.trade_zone,
                float(point.timestamp),
                int(point.min_price),
                int(point.avg_price) if point.avg_price is not None else None,
                int(point.sample_count),
            )
            for point in points
            if int(point.min_price) > 0
        ]
        if not rows:
            return 0
        with self._conn:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO price_history (
                    item_name, trade_zone, timestamp, min_price,
                    avg_price, sample_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def get_price_history(
        self,
        item_name: str,
        trade_zone: str = "Outpost Zone",
        *,
        since: Optional[float] = None,
        limit: Optional[int] = None,
    ) -> list[PriceHistoryPoint]:
        def _query(case_insensitive: bool) -> list[sqlite3.Row]:
            cond = "LOWER(item_name) = LOWER(?)" if case_insensitive else "item_name = ?"
            sql = f"SELECT * FROM price_history WHERE {cond} AND trade_zone = ?"
            params: list[object] = [item_name, trade_zone]
            if since is not None:
                sql += " AND timestamp >= ?"
                params.append(float(since))
            sql += " ORDER BY timestamp ASC"
            if limit is not None and limit > 0:
                sql += " LIMIT ?"
                params.append(int(limit))
            return self._conn.execute(sql, params).fetchall()

        rows = _query(False)
        if not rows:
            rows = _query(True)
        return [self._row_to_price_history(row) for row in rows]

    def list_price_history_items(self, trade_zone: str = "Outpost Zone") -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT item_name FROM price_history WHERE trade_zone = ? ORDER BY item_name ASC",
            (trade_zone,),
        ).fetchall()
        return [str(row["item_name"]) for row in rows]

    def get_price_history_summary(
        self, trade_zone: Optional[str] = None
    ) -> tuple[int, int]:
        zone = str(trade_zone or "").strip()
        if zone:
            row = self._conn.execute(
                "SELECT COUNT(DISTINCT item_name), COUNT(*) FROM price_history WHERE trade_zone = ?",
                (zone,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(DISTINCT item_name), COUNT(*) FROM price_history"
            ).fetchone()
        if row is None:
            return 0, 0
        return int(row[0] or 0), int(row[1] or 0)

    @staticmethod
    def _row_to_ocr_alias(row: sqlite3.Row) -> OcrAliasRecord:
        return OcrAliasRecord(
            raw_text=row["raw_text"],
            canonical_name=row["canonical_name"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_ocr_alias(
        self, raw_text: str, canonical_name: str, timestamp: Optional[float] = None
    ) -> OcrAliasRecord:
        now = time.time() if timestamp is None else float(timestamp)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO ocr_aliases (raw_text, canonical_name, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(raw_text) DO UPDATE SET
                    canonical_name = excluded.canonical_name,
                    updated_at = excluded.updated_at
                """,
                (raw_text, canonical_name, now, now),
            )
        record = self.get_ocr_alias(raw_text)
        assert record is not None
        return record

    def get_ocr_alias(self, raw_text: str) -> Optional[OcrAliasRecord]:
        row = self._conn.execute(
            "SELECT * FROM ocr_aliases WHERE raw_text = ?", (raw_text,)
        ).fetchone()
        return self._row_to_ocr_alias(row) if row is not None else None

    def list_ocr_aliases(self) -> list[OcrAliasRecord]:
        rows = self._conn.execute(
            "SELECT * FROM ocr_aliases ORDER BY raw_text ASC"
        ).fetchall()
        return [self._row_to_ocr_alias(row) for row in rows]

    def delete_ocr_alias(self, raw_text: str) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM ocr_aliases WHERE raw_text = ?", (raw_text,)
            )
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_timer(row: sqlite3.Row) -> TimerRecord:
        return TimerRecord(
            id=row["id"],
            name=row["name"],
            category=row["category"],
            duration_seconds=float(row["duration_seconds"] or 0.0),
            started_at=float(row["started_at"] or 0.0),
            expires_at=float(row["expires_at"] or 0.0),
            is_active=bool(row["is_active"]),
            alerted_5m=bool(row["alerted_5m"]),
            alerted_1m=bool(row["alerted_1m"]),
            alerted_expired=bool(row["alerted_expired"]),
        )

    def create_timer(self, timer: TimerRecord) -> TimerRecord:
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO timers (
                    name, category, duration_seconds, started_at, expires_at,
                    is_active, alerted_5m, alerted_1m, alerted_expired
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timer.name,
                    timer.category,
                    _finite_float(timer.duration_seconds),
                    _finite_float(timer.started_at),
                    _finite_float(timer.expires_at),
                    int(timer.is_active),
                    int(timer.alerted_5m),
                    int(timer.alerted_1m),
                    int(timer.alerted_expired),
                ),
            )
            return replace(timer, id=cursor.lastrowid)

    def get_timer(self, timer_id: int) -> Optional[TimerRecord]:
        row = self._conn.execute(
            "SELECT * FROM timers WHERE id = ?", (timer_id,)
        ).fetchone()
        return self._row_to_timer(row) if row is not None else None

    def list_timers(self, active_only: bool = False) -> list[TimerRecord]:
        if active_only:
            rows = self._conn.execute(
                "SELECT * FROM timers WHERE is_active = 1 ORDER BY expires_at ASC, id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM timers ORDER BY expires_at ASC, id ASC"
            ).fetchall()
        return [self._row_to_timer(row) for row in rows]

    def update_timer(self, timer: TimerRecord) -> bool:
        if timer.id is None:
            raise ValueError("Cannot update TimerRecord without id")
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE timers SET
                    name = ?, category = ?, duration_seconds = ?,
                    started_at = ?, expires_at = ?, is_active = ?,
                    alerted_5m = ?, alerted_1m = ?, alerted_expired = ?
                WHERE id = ?
                """,
                (
                    timer.name,
                    timer.category,
                    _finite_float(timer.duration_seconds),
                    _finite_float(timer.started_at),
                    _finite_float(timer.expires_at),
                    int(timer.is_active),
                    int(timer.alerted_5m),
                    int(timer.alerted_1m),
                    int(timer.alerted_expired),
                    timer.id,
                ),
            )
            return cursor.rowcount > 0

    def delete_timer(self, timer_id: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM timers WHERE id = ?", (timer_id,)
            )
            return cursor.rowcount > 0

    def set_setting(
        self, key: str, value: Any, timestamp: Optional[float] = None
    ) -> None:
        now = time.time() if timestamp is None else float(timestamp)
        encoded = json.dumps(value)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, encoded, now),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return default

    def list_settings(self) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT key, value FROM settings ORDER BY key ASC"
        ).fetchall()
        result: dict[str, Any] = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except (TypeError, ValueError):
                continue
        return result

    def delete_setting(self, key: str) -> bool:
        with self._conn:
            cursor = self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            return cursor.rowcount > 0

    def export_sessions_csv(
        self,
        output_path: Union[Path, str],
        limit: Optional[int] = None,
        tag: Optional[str] = None,
    ) -> Path:
        sessions = self.list_sessions(limit=limit, tag=tag)
        return export_sessions_csv(output_path, sessions)

    def export_loot_log_csv(
        self, session_id: int, output_path: Union[Path, str]
    ) -> Path:
        events = self.list_loot_events(session_id)
        return export_loot_log_csv(output_path, events)


SESSION_CSV_HEADERS = [
    "session_id",
    "started_at",
    "ended_at",
    "active_seconds",
    "tag",
    "start_level",
    "end_level",
    "xp_gained",
    "xp_lost",
    "net_xp",
    "deaths",
    "level_ups",
    "boost_multiplier",
    "session_xp_per_hour",
    "base_xp_per_hour",
    "cash_gained",
    "session_cash_per_hour",
    "loot_scrap_total",
    "loot_market_total",
    "total_scrap_per_hour",
    "total_market_per_hour",
    "notes",
]

LOOT_CSV_HEADERS = [
    "event_id",
    "session_id",
    "timestamp",
    "kind",
    "item_name",
    "raw_ocr_text",
    "quantity",
    "cash_value",
    "scrap_total",
    "market_sell_total",
    "best_action",
    "confidence",
    "corrected",
    "crop_path",
]


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    if value and value.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def export_sessions_csv(
    output_path: Union[Path, str], sessions: Iterable[SessionRecord]
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 with BOM ensures Windows Excel opens DF Companion exports cleanly.
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SESSION_CSV_HEADERS)
        writer.writeheader()
        for session in sessions:
            active_hours = (
                session.active_seconds / 3600.0
                if session.active_seconds > 0.0 and math.isfinite(session.active_seconds)
                else 0.0
            )
            if active_hours > 0.0:
                scrap_rate = (session.cash_gained + session.loot_scrap_total) / active_hours
                market_rate = (session.cash_gained + session.loot_market_total) / active_hours
                total_scrap_per_hour = scrap_rate if math.isfinite(scrap_rate) else 0.0
                total_market_per_hour = market_rate if math.isfinite(market_rate) else 0.0
            else:
                total_scrap_per_hour = 0.0
                total_market_per_hour = 0.0
            writer.writerow(
                {
                    "session_id": session.id if session.id is not None else "",
                    "started_at": session.started_at,
                    "ended_at": session.ended_at if session.ended_at is not None else "",
                    "active_seconds": round(session.active_seconds, 2),
                    "tag": _csv_safe(session.tag),
                    "start_level": session.start_level if session.start_level is not None else "",
                    "end_level": session.end_level if session.end_level is not None else "",
                    "xp_gained": session.xp_gained,
                    "xp_lost": session.xp_lost,
                    "net_xp": session.net_xp,
                    "deaths": session.deaths,
                    "level_ups": session.level_ups,
                    "boost_multiplier": session.boost_multiplier,
                    "session_xp_per_hour": round(session.session_xp_per_hour, 2),
                    "base_xp_per_hour": round(session.base_xp_per_hour, 2),
                    "cash_gained": session.cash_gained,
                    "session_cash_per_hour": round(session.session_cash_per_hour, 2),
                    "loot_scrap_total": session.loot_scrap_total,
                    "loot_market_total": session.loot_market_total,
                    "total_scrap_per_hour": round(total_scrap_per_hour, 2),
                    "total_market_per_hour": round(total_market_per_hour, 2),
                    "notes": _csv_safe(session.notes),
                }
            )
    return path


def export_loot_log_csv(
    output_path: Union[Path, str], events: Iterable[LootEventRecord]
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOOT_CSV_HEADERS)
        writer.writeheader()
        for event in events:
            writer.writerow(
                {
                    "event_id": event.id if event.id is not None else "",
                    "session_id": event.session_id,
                    "timestamp": event.timestamp,
                    "kind": event.kind,
                    "item_name": _csv_safe(event.item_name),
                    "raw_ocr_text": _csv_safe(event.raw_ocr_text),
                    "quantity": event.quantity,
                    "cash_value": event.cash_value,
                    "scrap_total": event.scrap_value,
                    "market_sell_total": event.market_value,
                    "best_action": _csv_safe(event.best_action),
                    "confidence": event.confidence,
                    "corrected": event.corrected,
                    "crop_path": _csv_safe(event.crop_path),
                }
            )
    return path
