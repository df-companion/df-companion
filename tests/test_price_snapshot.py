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


def test_get_price_cache_falls_back_to_case_insensitive_lookup(tmp_path):
    with Database(tmp_path / "case.db") as db:
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Doll",
                trade_zone="Outpost Zone",
                market_price=1500,
                min_price=1500,
                avg_price=1600,
                sample_count=3,
                updated_at=2_000.0,
            )
        )
        found = db.get_price_cache("DOLL", "Outpost Zone")
        assert found is not None
        assert found.item_name == "Doll"
        assert found.market_price == 1500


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


def test_prioritize_categories_favors_volatile_over_weapons_and_armour():
    from scripts.build_price_snapshot import _prioritize_categories

    now = 100_000.0
    cats = [
        "armour",
        "weapon_rifle",
        "food",
        "ammo_rifle",
        "medical",
        "barricading",
        "misc",
        "implants",
    ]
    # All refreshed 1h ago except implants (never fetched)
    ts = {c: now - 3600.0 for c in cats if c != "implants"}
    ordered = _prioritize_categories(cats, ts, now=now)
    assert ordered[0] == "implants"
    assert set(ordered[1:6]) == {"food", "ammo_rifle", "medical", "barricading", "misc"}
    assert ordered[-2:] == ["armour", "weapon_rifle"]

    # When weapon_rifle is 7h stale (ratio ~1.17) and food is 15m fresh (ratio 0.5),
    # weapon_rifle rotates ahead of food.
    ts2 = {"weapon_rifle": now - 25_200.0, "food": now - 900.0}
    ordered2 = _prioritize_categories(["food", "weapon_rifle"], ts2, now=now)
    assert ordered2 == ["weapon_rifle", "food"]


def test_load_existing_snapshot_handles_missing_plain_gzip_and_invalid(tmp_path):
    from scripts.build_price_snapshot import load_existing_snapshot

    missing = tmp_path / "missing.json.gz"
    assert load_existing_snapshot(missing) == {"items": {}, "category_ts": {}}

    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps({"items": {"AA-12": {"min": 100}}}), encoding="utf-8")
    loaded_plain = load_existing_snapshot(plain)
    assert loaded_plain["items"] == {"AA-12": {"min": 100}}
    assert loaded_plain["category_ts"] == {}

    gz = tmp_path / "data.json.gz"
    gz.write_bytes(_make_snapshot_bytes())
    loaded_gz = load_existing_snapshot(gz)
    assert "AA-12" in loaded_gz["items"]

    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    assert load_existing_snapshot(non_dict) == {"items": {}, "category_ts": {}}


def test_build_price_snapshot_main_writes_gzipped_output_and_stops_on_cooldown(
    tmp_path, monkeypatch
):
    import sys
    import scripts.build_price_snapshot as bps

    out_path = tmp_path / "outpost-zone.json.gz"
    out_path.write_bytes(
        gzip.compress(
            json.dumps(
                {
                    "items": {"Old Item": {"min": 50, "avg": 50, "count": 1, "ts": 1.0}},
                    "category_ts": {},
                }
            ).encode("utf-8")
        )
    )
    calls: list[str] = []

    class FakeClient:
        def __init__(self, **kwargs):
            self._cooldown = False
            self.last_status_code = 200

        def fetch_category_prices(self, category, trade_zone="Outpost Zone"):
            calls.append(category)
            if len(calls) == 1:
                return {"AA-12": (70000, 72000, 3)}
            self._cooldown = True
            self.last_status_code = 429
            return {}

        def is_in_cooldown(self):
            return self._cooldown

    monkeypatch.setattr(bps, "DFProfilerMarketClient", FakeClient)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_price_snapshot.py",
            "--zone",
            "Outpost Zone",
            "--out",
            str(out_path),
            "--delay",
            "1.5",
            "--max-categories",
            "3",
        ],
    )
    assert bps.main() == 0
    saved = json.loads(gzip.decompress(out_path.read_bytes()).decode("utf-8"))
    assert saved["trade_zone"] == "Outpost Zone"
    assert "Old Item" in saved["items"]
    assert saved["items"]["AA-12"]["min"] == 70000
    assert len(calls) == 2


def test_parse_snapshot_bytes_skips_invalid_entries():
    from df_tracker.data.price_snapshot import parse_snapshot_bytes

    assert parse_snapshot_bytes(b"[1, 2]") == []
    assert parse_snapshot_bytes(b'{"items": []}') == []

    payload = {
        "updated_at": 500.0,
        "trade_zone": "",
        "items": {
            "Good": {"min": 100, "avg": 120, "count": 2},
            "NotMapping": "bad",
            "BadType": {"min": "abc"},
            "Zero": {"min": 0},
            "Negative": {"min": -10},
            "   ": {"min": 50},
        },
    }
    records = parse_snapshot_bytes(json.dumps(payload).encode("utf-8"), fallback_zone="Fallback")
    assert len(records) == 1
    assert records[0].item_name == "Good"
    assert records[0].trade_zone == "Fallback"
    assert records[0].updated_at == 500.0


def test_default_fetch_handles_200_304_and_500(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    from df_tracker.data.price_snapshot import _default_fetch

    class FakeResp:
        def __init__(self, status, body, headers):
            self.status = status
            self._body = body
            self.headers = headers

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen_headers: list[dict] = []

    def ok_urlopen(req, timeout=12.0):
        seen_headers.append(dict(req.headers))
        return FakeResp(200, b"payload", {"ETag": '"e1"'})

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    assert _default_fetch("https://example.com/p.gz", etag='"e0"') == (200, b"payload", '"e1"')
    assert seen_headers[0].get("If-none-match") == '"e0"'

    def err_304(req, timeout=12.0):
        raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, io.BytesIO())

    monkeypatch.setattr(urllib.request, "urlopen", err_304)
    assert _default_fetch("https://example.com/p.gz", etag='"e1"') == (304, b"", '"e1"')

    def err_500(req, timeout=12.0):
        raise urllib.error.HTTPError(req.full_url, 500, "Error", {}, io.BytesIO())

    monkeypatch.setattr(urllib.request, "urlopen", err_500)
    assert _default_fetch("https://example.com/p.gz") == (500, b"", None)


def test_price_snapshot_client_and_background_sync_edge_cases(tmp_path):
    with Database(tmp_path / "edge.db") as db:
        empty_client = PriceSnapshotClient(db, url_template="")
        assert empty_client.sync_zone("Outpost Zone") == 0

        def boom_fetch(url, *, etag=None, timeout=12.0):
            raise OSError("offline")

        assert PriceSnapshotClient(db, fetch_fn=boom_fetch).sync_zone("Outpost Zone") == 0

        def bad_payload(url, *, etag=None, timeout=12.0):
            return 200, b"not-json", '"bad"'

        assert PriceSnapshotClient(db, fetch_fn=bad_payload).sync_zone("Outpost Zone") == 0

        def status_404(url, *, etag=None, timeout=12.0):
            return 404, b"", None

        assert PriceSnapshotClient(db, fetch_fn=status_404).sync_zone("Outpost Zone") == 0

    noop_sync = BackgroundSnapshotSync(
        str(tmp_path / "noop.db"),
        trade_zone_provider=lambda: "Outpost Zone",
        on_updated=lambda: None,
        url_template="",
    )
    noop_sync.start()
    noop_sync.stop()

    called = threading.Event()
    err_sync = BackgroundSnapshotSync(
        str(tmp_path / "err.db"),
        trade_zone_provider=lambda: "Outpost Zone",
        on_updated=lambda: (_ for _ in ()).throw(RuntimeError("callback fail")),
        fetch_fn=lambda url, *, etag=None, timeout=12.0: (
            called.set() or (200, _make_snapshot_bytes(), '"v1"')
        ),
    )
    err_sync.start()
    err_sync.start()
    try:
        assert called.wait(timeout=3.0)
    finally:
        err_sync.stop(timeout=2.0)
