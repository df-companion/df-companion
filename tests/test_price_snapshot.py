from __future__ import annotations

import gzip
import json
import threading

from df_tracker.core.models import PriceCacheRecord
from df_tracker.data.database import Database
from df_tracker.data.price_snapshot import BackgroundSnapshotSync, PriceSnapshotClient


def _make_snapshot_bytes(trade_zone: str = "Outpost Zone", updated_at: float = 1_000.0) -> bytes:
    payload = {
        "trade_zone": trade_zone,
        "updated_at": updated_at,
        "items": {
            "AA-12": {"min": 72000, "avg": 75000, "count": 4},
            "AK 47": {"min": 18000, "avg": 20000, "count": 6},
        },
    }
    return gzip.compress(json.dumps(payload).encode("utf-8"))


def test_get_price_cache_summary_filters_by_zone(tmp_path):
    with Database(tmp_path / "summary.db") as db:
        assert db.get_price_cache_summary("Outpost Zone") == (0, None)
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AA-12",
                trade_zone="Outpost Zone",
                market_price=72000,
                min_price=72000,
                avg_price=75000,
                sample_count=4,
                updated_at=1_500.0,
            )
        )
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AK 47",
                trade_zone="Outpost Zone",
                market_price=18000,
                min_price=18000,
                avg_price=20000,
                sample_count=6,
                updated_at=2_000.0,
            )
        )
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="475 Magnum",
                trade_zone="Other Zone",
                market_price=5000,
                min_price=5000,
                avg_price=5500,
                sample_count=2,
                updated_at=3_000.0,
            )
        )

        assert db.get_price_cache_summary("Outpost Zone") == (2, 2_000.0)
        assert db.get_price_cache_summary("Other Zone") == (1, 3_000.0)
        assert db.get_price_cache_summary() == (3, 3_000.0)


def test_sync_zone_force_bypasses_saved_etag(tmp_path):
    seen_etags: list[str | None] = []
    body = _make_snapshot_bytes()

    def fetch_fn(url, *, etag=None, timeout=12.0):
        seen_etags.append(etag)
        if etag == '"v1"':
            return 304, b"", etag
        return 200, body, '"v1"'

    with Database(tmp_path / "sync.db") as db:
        client = PriceSnapshotClient(db, fetch_fn=fetch_fn)
        assert client.sync_zone("Outpost Zone") == 2
        assert client.sync_zone("Outpost Zone") == 0
        assert client.sync_zone("Outpost Zone", force=True) == 2

    assert seen_etags == [None, '"v1"', None]


def test_background_snapshot_sync_trigger_now_forces_immediate_refresh(tmp_path):
    db_path = tmp_path / "bg_sync.db"
    seen_etags: list[str | None] = []
    updated_event = threading.Event()
    calls = 0
    body = _make_snapshot_bytes()

    def fetch_fn(url, *, etag=None, timeout=12.0):
        seen_etags.append(etag)
        if etag == '"v1"':
            return 304, b"", etag
        return 200, body, '"v1"'

    def on_updated():
        nonlocal calls
        calls += 1
        updated_event.set()

    sync = BackgroundSnapshotSync(
        str(db_path),
        trade_zone_provider=lambda: "Outpost Zone",
        on_updated=on_updated,
        interval_seconds=3600.0,
        fetch_fn=fetch_fn,
    )
    sync.start()
    try:
        assert updated_event.wait(timeout=3.0)
        assert calls == 1
        updated_event.clear()

        sync.trigger_now(force=True)
        assert updated_event.wait(timeout=3.0)
        assert calls == 2
        assert seen_etags[-1] is None
    finally:
        sync.stop(timeout=2.0)


def test_build_catalog_lookup_includes_implants_category():
    from scripts.build_price_snapshot import _build_catalog_lookup

    catalog = [
        {"name": "Monkey Implant", "category": "implants", "non_transferable": True},
        {"name": "Stanplant", "category": "implants", "non_transferable": True},
        {"name": "AA-12", "category": "weapon_shotgun", "non_transferable": False},
    ]
    name_map, categories = _build_catalog_lookup(catalog)
    assert "implants" in categories
    assert "weapon_shotgun" in categories
    assert "monkeyimplant" not in name_map
    assert "stanplant" not in name_map
    assert "aa12" in name_map
