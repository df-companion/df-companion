from __future__ import annotations

import json


class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_market_client_queries_dfprofiler_and_serves_fresh_sqlite_cache_within_ttl(
    tmp_path,
):
    from df_tracker.data.database import Database
    from df_tracker.data.market_client import (
        DFPROFILER_SEARCH_URL,
        DFProfilerMarketClient,
        HttpResponse,
    )

    clock = FakeClock(1_000.0)
    calls: list[dict] = []

    def transport(method, url, *, headers=None, data=None, timeout=10.0):
        calls.append({"method": method, "url": url, "headers": headers, "data": data})
        payload = {
            "tradelist_maxresults": 3,
            "tradelist_0_itemname": "AA-12",
            "tradelist_0_price": "72000",
            "tradelist_0_quantity": "1",
            "tradelist_1_itemname": "AA-12",
            "tradelist_1_price": "78000",
            "tradelist_1_quantity": "1",
            "tradelist_2_itemname": "Other Shotgun",
            "tradelist_2_price": "10000",
            "tradelist_2_quantity": "1",
        }
        return HttpResponse(status_code=200, body=json.dumps(payload))

    db_path = tmp_path / "market.db"
    with Database(db_path) as db:
        client = DFProfilerMarketClient(
            db=db,
            transport=transport,
            ttl_seconds=600.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )

        first = client.lookup_price("AA-12", trade_zone="Outpost Zone")
        assert first is not None
        assert first.market_price == 72_000
        assert first.min_price == 72_000
        assert first.avg_price == 75_000
        assert first.sample_count == 2
        assert len(calls) == 1
        assert calls[0]["url"] == DFPROFILER_SEARCH_URL
        assert calls[0]["method"] == "POST"
        assert calls[0]["data"]["term"] == "AA-12"
        assert calls[0]["data"]["location"] == "21"

        clock.advance(300.0)
        cached = client.lookup_price("AA-12", trade_zone="Outpost Zone")
        assert cached is not None
        assert cached.market_price == 72_000
        assert len(calls) == 1

        clock.advance(400.0)
        refreshed = client.lookup_price("AA-12", trade_zone="Outpost Zone")
        assert refreshed is not None
        assert len(calls) == 2


def test_market_client_enforces_at_least_1_5s_inter_request_spacing(tmp_path):
    from df_tracker.data.database import Database
    from df_tracker.data.market_client import DFProfilerMarketClient, HttpResponse

    clock = FakeClock(2_000.0)
    request_times: list[float] = []

    def transport(method, url, *, headers=None, data=None, timeout=10.0):
        request_times.append(clock())
        term = (data or {}).get("term", "")
        payload = {
            "tradelist_maxresults": 1,
            "tradelist_0_itemname": term,
            "tradelist_0_price": "25000",
            "tradelist_0_quantity": "1",
        }
        return HttpResponse(status_code=200, body=json.dumps(payload))

    with Database(tmp_path / "spacing.db") as db:
        client = DFProfilerMarketClient(
            db=db,
            transport=transport,
            min_request_interval=0.2,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        assert client.min_request_interval >= 1.5

        assert client.get_market_price("AA-12") == 25_000
        clock.advance(0.4)
        assert client.get_market_price("AK 47") == 25_000
        clock.advance(2.0)
        assert client.get_market_price("475 Magnum") == 25_000

    assert len(request_times) == 3
    assert request_times[1] - request_times[0] >= 1.5
    assert request_times[2] - request_times[1] >= 1.5
    assert len(clock.sleeps) == 1
    assert abs(clock.sleeps[0] - 1.1) < 1e-6


def test_market_client_records_429_cooldown_and_falls_back_silently_to_stale_or_none(
    tmp_path,
):
    from df_tracker.data.database import Database
    from df_tracker.data.market_client import DFProfilerMarketClient, HttpResponse

    clock = FakeClock(5_000.0)
    mode = {"status": 200}
    calls = {"count": 0}

    def transport(method, url, *, headers=None, data=None, timeout=10.0):
        calls["count"] += 1
        if mode["status"] == 429:
            return HttpResponse(
                status_code=429,
                body="Too Many Requests",
                headers={"Retry-After": "120"},
            )
        term = (data or {}).get("term", "")
        payload = {
            "tradelist_maxresults": 1,
            "tradelist_0_itemname": term,
            "tradelist_0_price": "60000",
            "tradelist_0_quantity": "1",
        }
        return HttpResponse(status_code=200, body=json.dumps(payload))

    with Database(tmp_path / "cooldown.db") as db:
        client = DFProfilerMarketClient(
            db=db,
            transport=transport,
            ttl_seconds=60.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )

        initial = client.get_market_price("AA-12")
        assert initial == 60_000
        assert calls["count"] == 1

        clock.advance(100.0)
        mode["status"] = 429

        stale_fallback = client.get_market_price("AA-12")
        assert stale_fallback == 60_000
        assert calls["count"] == 2
        assert client.is_in_cooldown() is True

        uncached_during_cooldown = client.get_market_price("AK 47")
        assert uncached_during_cooldown is None
        assert calls["count"] == 2

        clock.advance(125.0)
        mode["status"] = 200
        assert client.is_in_cooldown() is False
        recovered = client.get_market_price("AK 47")
        assert recovered == 60_000
        assert calls["count"] == 3


def test_market_client_network_error_falls_back_cleanly_and_preserves_offline_scrap(
    tmp_path,
):
    from df_tracker.core.models import ValuationAction
    from df_tracker.core.valuation import ValuationEngine
    from df_tracker.data.database import Database
    from df_tracker.data.item_catalog import ItemCatalog
    from df_tracker.data.market_client import DFProfilerMarketClient

    clock = FakeClock(8_000.0)
    calls = {"count": 0}

    def failing_transport(method, url, *, headers=None, data=None, timeout=10.0):
        calls["count"] += 1
        raise ConnectionError("network unreachable")

    with Database(tmp_path / "neterr.db") as db:
        client = DFProfilerMarketClient(
            db=db,
            transport=failing_transport,
            error_cooldown_seconds=45.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        engine = ValuationEngine(
            catalog=ItemCatalog(db=db),
            price_lookup=client.get_market_price,
            db=db,
        )

        entry = engine.add_raw_loot("Found: AA-12", timestamp=8_005.0)
        assert entry is not None
        assert entry.item_name == "AA-12"
        assert entry.scrap_value == 48_450
        assert entry.market_value == 0
        assert entry.best_value == 48_450
        assert entry.best_action == ValuationAction.SCRAP
        assert client.is_in_cooldown() is True
        assert calls["count"] == 1

        second = engine.add_raw_loot("Found: AK 47", timestamp=8_010.0)
        assert second is not None
        assert second.scrap_value == 19_250
        assert second.best_action == ValuationAction.SCRAP
        assert calls["count"] == 1


def test_resolve_trade_zone_code_and_batch_parser_edge_cases():
    from df_tracker.data.market_client import (
        parse_dfprofiler_batch_prices,
        resolve_trade_zone_code,
    )

    assert resolve_trade_zone_code("") == "21"
    assert resolve_trade_zone_code("14") == "14"
    assert resolve_trade_zone_code("unknown zone") == "21"
    assert resolve_trade_zone_code("camp valcrest") == "22"

    assert parse_dfprofiler_batch_prices({}) == {}
    assert parse_dfprofiler_batch_prices({"tradelist_maxresults": "bad"}) == {}
    payload = {
        "tradelist_maxresults": 6,
        "tradelist_0_itemname": "",
        "tradelist_0_price": "100",
        "tradelist_1_itemname": "!!!",
        "tradelist_1_price": "100",
        "tradelist_2_itemname": "Bandages",
        "tradelist_2_price": "oops",
        "tradelist_3_itemname": "Bandages",
        "tradelist_3_price": "0",
        "tradelist_4_itemname": "Bandages",
        "tradelist_4_price": "1000",
        "tradelist_4_quantity": "2",
        "tradelist_5_itemname": "Bandages",
        "tradelist_5_price": "700",
        "tradelist_5_quantity": "1",
    }
    assert parse_dfprofiler_batch_prices(payload) == {"Bandages": (500, 600, 2)}


def test_urllib_http_transport_handles_success_and_http_error(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    from df_tracker.data.market_client import urllib_http_transport

    class FakeResp:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self):
            return b'{"ok":true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen = {}

    def ok_urlopen(req, timeout=10.0):
        seen["method"] = req.get_method()
        seen["body"] = req.data
        return FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    resp = urllib_http_transport(
        "POST",
        "https://example.com/search",
        headers={"X-Test": "1"},
        data={"term": "AA-12"},
    )
    assert resp.status_code == 200
    assert resp.body == '{"ok":true}'
    assert seen["method"] == "POST"
    assert b"term=AA-12" in seen["body"]

    def err_urlopen(req, timeout=10.0):
        raise urllib.error.HTTPError(
            req.full_url, 429, "Too Many", {"Retry-After": "9"}, io.BytesIO(b"limit")
        )

    monkeypatch.setattr(urllib.request, "urlopen", err_urlopen)
    err_resp = urllib_http_transport("GET", "https://example.com/search")
    assert err_resp.status_code == 429
    assert err_resp.body == "limit"
    assert err_resp.header("retry-after") == "9"


def test_market_client_fetch_category_prices_and_error_branches(tmp_path):
    from df_tracker.data.database import Database
    from df_tracker.data.market_client import DFProfilerMarketClient, HttpResponse

    clock = FakeClock(10_000.0)
    responses: list[object] = [
        HttpResponse(
            status_code=200,
            body=json.dumps(
                {
                    "tradelist_maxresults": 1,
                    "tradelist_0_itemname": "Bandages",
                    "tradelist_0_price": "400",
                    "tradelist_0_quantity": "2",
                }
            ),
        ),
        HttpResponse(status_code=200, body="not json"),
        HttpResponse(status_code=200, body="[1,2]"),
        HttpResponse(status_code=503, body="down"),
        HttpResponse(status_code=429, body="slow down", headers={"Retry-After": "bad"}),
        ConnectionError("drop"),
    ]

    def transport(method, url, *, headers=None, data=None, timeout=10.0):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    with Database(tmp_path / "cat.db") as db:
        client = DFProfilerMarketClient(
            db=db,
            transport=transport,
            error_cooldown_seconds=10.0,
            rate_limit_cooldown_seconds=25.0,
            clock=clock,
            sleep_fn=clock.sleep,
        )
        assert client.fetch_category_prices("medical") == {"Bandages": (200, 200, 1)}

        assert client.fetch_category_prices("medical") == {}
        assert client.is_in_cooldown()
        assert client.fetch_category_prices("medical") == {}

        clock.advance(20.0)
        assert client.fetch_category_prices("medical") == {}
        clock.advance(20.0)
        assert client.fetch_category_prices("medical") == {}
        clock.advance(20.0)
        assert client.fetch_category_prices("medical") == {}
        assert client.cooldown_until == clock() + 25.0
        clock.advance(30.0)
        assert client.fetch_category_prices("medical") == {}


def test_background_price_fetcher_dedup_force_cooldown_and_stop(tmp_path):
    import threading
    from df_tracker.data.market_client import HttpResponse
    from df_tracker.data.price_fetcher import BackgroundPriceFetcher

    db_path = tmp_path / "fetcher.db"
    clock = FakeClock(1_000.0)
    calls: list[str] = []
    got_price = threading.Event()
    mode = {"status": 200}

    def transport(method, url, *, headers=None, data=None, timeout=10.0):
        term = (data or {}).get("term", "")
        calls.append(term)
        if mode["status"] == 429:
            return HttpResponse(status_code=429, body="", headers={"Retry-After": "60"})
        if mode["status"] == "err":
            raise RuntimeError("boom")
        return HttpResponse(
            status_code=200,
            body=json.dumps(
                {
                    "tradelist_maxresults": 1,
                    "tradelist_0_itemname": term,
                    "tradelist_0_price": "1500",
                    "tradelist_0_quantity": "1",
                }
            ),
        )

    idle = BackgroundPriceFetcher(str(db_path), on_price=lambda: None, transport=transport)
    idle.stop()
    idle.request("AA-12", "Outpost Zone")
    assert calls == []

    fetcher = BackgroundPriceFetcher(
        str(db_path),
        on_price=got_price.set,
        transport=transport,
        clock=clock,
        retry_after_seconds=600.0,
    )
    try:
        fetcher.request("AA-12", "Outpost Zone")
        assert got_price.wait(timeout=3.0)
        fetcher.request("AA-12", "Outpost Zone")
        clock.advance(2.0)
        fetcher.request("AA-12", "Outpost Zone", force=True)
        got_price.clear()
        mode["status"] = 429
        fetcher.request("AK 47", "Outpost Zone")
        fetcher.request("475 Magnum", "Outpost Zone")
        mode["status"] = "err"
        clock.advance(70.0)
        fetcher.request("Bandages", "Outpost Zone", force=True)
    finally:
        fetcher.stop(timeout=2.0)

    assert calls.count("AA-12") == 2
