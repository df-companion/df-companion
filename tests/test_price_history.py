from __future__ import annotations

import gzip
import json
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from df_tracker.core.models import PriceCacheRecord, PriceHistoryPoint
from df_tracker.data.database import Database
from df_tracker.data.price_snapshot import (
    PriceSnapshotClient,
    parse_history_bytes,
)
from df_tracker.ui.charts import PriceHistoryChartWidget
from df_tracker.ui.dashboard import DASHBOARD_TAB_NAMES, DashboardWindow
from scripts.build_price_snapshot import (
    append_history_snapshot,
    load_existing_history,
    write_gzip_json,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_price_history_database_round_trip_and_auto_record() -> None:
    db = Database(":memory:")
    try:
        db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AA-12",
                trade_zone="Outpost Zone",
                market_price=50_000,
                min_price=50_000,
                avg_price=62_000,
                sample_count=5,
                updated_at=1_000.0,
            )
        )
        db.bulk_upsert_price_cache(
            [
                PriceCacheRecord(
                    item_name="AA-12",
                    trade_zone="Outpost Zone",
                    market_price=55_000,
                    min_price=55_000,
                    avg_price=65_000,
                    sample_count=4,
                    updated_at=2_800.0,
                ),
                PriceCacheRecord(
                    item_name="Zero Item",
                    trade_zone="Outpost Zone",
                    market_price=0,
                    min_price=0,
                    avg_price=0,
                    sample_count=0,
                    updated_at=2_800.0,
                ),
            ]
        )
        db.record_price_history(
            PriceHistoryPoint(
                item_name="AA-12",
                trade_zone="Outpost Zone",
                timestamp=4_600.0,
                min_price=0,
                avg_price=0,
                sample_count=0,
            )
        )
        pts = db.get_price_history("aa-12", "Outpost Zone")
        assert len(pts) == 2
        assert [p.min_price for p in pts] == [50_000, 55_000]
        assert db.get_price_history("AA-12", "Outpost Zone", since=2_000.0)[0].min_price == 55_000
        assert db.get_price_history("AA-12", "Outpost Zone", limit=1)[0].min_price == 50_000
        assert db.list_price_history_items("Outpost Zone") == ["AA-12"]
        assert db.get_price_history_summary("Outpost Zone") == (1, 2)
        assert db.get_price_history_summary() == (1, 2)
    finally:
        db.close()


def test_history_builder_dedup_downsample_and_round_trip(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    history = {"trade_zone": "Outpost Zone", "items": {}}
    history = append_history_snapshot(
        history,
        {
            "AA-12": {"min": 1000, "avg": 1200, "count": 3, "ts": now - 10 * 86400},
            "Bad": {"min": 0, "avg": 0, "count": 0, "ts": now},
        },
        trade_zone="Outpost Zone",
        now=now,
    )
    history = append_history_snapshot(
        history,
        {"AA-12": {"min": 1100, "avg": 1300, "count": 4, "ts": now - 10 * 86400 + 3600}},
        trade_zone="Outpost Zone",
        now=now,
    )
    history = append_history_snapshot(
        history,
        {"AA-12": {"min": 1100, "avg": 1300, "count": 4, "ts": now - 10 * 86400 + 4000}},
        trade_zone="Outpost Zone",
        now=now,
    )
    history = append_history_snapshot(
        history,
        {"AA-12": {"min": 1500, "avg": 1700, "count": 6, "ts": now - 100}},
        trade_zone="Outpost Zone",
        now=now,
    )
    assert "Bad" not in history["items"]
    assert len(history["items"]["AA-12"]) == 2
    assert history["items"]["AA-12"][0][1] == 1100
    assert history["items"]["AA-12"][1][1] == 1500

    out = tmp_path / "hist.json.gz"
    assert write_gzip_json(out, history) > 0
    reloaded = load_existing_history(out)
    assert reloaded["items"]["AA-12"] == history["items"]["AA-12"]
    assert load_existing_history(tmp_path / "missing.json.gz")["items"] == {}


def test_parse_history_bytes_and_client_sync() -> None:
    payload = {
        "trade_zone": "Outpost Zone",
        "items": {
            "Christmas Stocking": [
                [1700000000, 12000, 15000, 8],
                [1700003600, 14000, 16500, 6],
                [1700007200, 0, 0, 0],
            ],
            "Invalid": "bad",
        },
    }
    raw = gzip.compress(json.dumps(payload).encode("utf-8"))
    pts = parse_history_bytes(raw)
    assert len(pts) == 2
    assert pts[0].item_name == "Christmas Stocking"
    assert pts[1].min_price == 14000

    db = Database(":memory:")
    try:
        calls: list[tuple[str, str | None]] = []

        def fake_fetch(url: str, *, etag: str | None = None):
            calls.append((url, etag))
            if etag == '"h-etag"':
                return 304, b"", etag
            return 200, raw, '"h-etag"'

        client = PriceSnapshotClient(db, fetch_fn=fake_fetch)
        assert client.sync_history("Outpost Zone") == 2
        assert client.sync_history("Outpost Zone") == 0
        assert calls[1][1] == '"h-etag"'
        assert db.get_price_history_summary("Outpost Zone") == (1, 2)
    finally:
        db.close()


def test_price_history_chart_widget_and_market_tab() -> None:
    app = _ensure_qapp()
    chart = PriceHistoryChartWidget()
    chart.resize(640, 320)
    chart.show()
    app.processEvents()
    chart.repaint()

    pts = [
        PriceHistoryPoint("AA-12", "Outpost Zone", 1_700_000_000.0, 42_000, 50_000, 5),
        PriceHistoryPoint("AA-12", "Outpost Zone", 1_700_003_600.0, 48_000, 56_000, 4),
    ]
    chart.set_data("AA-12", pts, scrap_value=30_000, range_label="All")
    chart.repaint()
    pos = QPointF(chart.width() * 0.6, chart.height() * 0.5)
    move = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        pos,
        chart.mapToGlobal(pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    chart.mouseMoveEvent(move)
    chart.repaint()
    assert chart.hovered_index is not None
    chart.set_data("AA-12", pts[:1], scrap_value=30_000, range_label="24h")
    chart.repaint()
    chart.clear()
    chart.close()

    dash = DashboardWindow()
    try:
        assert "Market" in DASHBOARD_TAB_NAMES
        selected: list[tuple[str, str]] = []
        dash.market_item_selected.connect(lambda name, rk: selected.append((name, rk)))
        dash.set_market_items(
            [("AA-12", 48_000, "shotgun"), ("12 Gauge Shells", 15, "ammo_shotgun")],
            distinct_history_items=2,
            total_points=4,
        )
        dash.open_market_item("AA-12")
        assert dash.tabs.currentIndex() == DASHBOARD_TAB_NAMES.index("Market")
        assert selected[-1] == ("AA-12", "all")
        dash.update_market_price_history(
            "AA-12",
            pts,
            scrap_value=30_000,
            category="shotgun",
            range_key="all",
        )
        assert dash.market_kpi_labels["min"].text() == "$48,000"
        assert dash.market_kpi_labels["avg"].text() == "$56,000"
        assert dash.market_kpi_labels["scrap"].text() == "$30,000"
        assert dash.market_kpi_labels["change"].text() == "+14.3%"
        dash._set_market_range("7d")
        assert selected[-1] == ("AA-12", "7d")
    finally:
        dash.close()


def test_market_search_filter_clears_stale_selection_and_allows_clicking_result() -> None:
    _ensure_qapp()
    dash = DashboardWindow()
    try:
        selected: list[tuple[str, str]] = []
        dash.market_item_selected.connect(lambda name, rk: selected.append((name, rk)))
        dash.set_market_items(
            [
                ("Chain Revolver", 65_000_000, "pistol"),
                ("Volatile Hide", 1_379_997, "misc"),
            ],
            distinct_history_items=2,
            total_points=4,
        )
        dash.market_items_table.selectRow(0)
        assert selected[-1] == ("Chain Revolver", "all")

        dash.market_search_input.setText("vola")
        assert dash.market_items_table.rowCount() == 1
        assert dash.market_items_table.currentRow() == -1
        assert dash.market_items_table.selectedItems() == []

        dash.market_items_table.cellClicked.emit(0, 0)
        assert selected[-1] == ("Volatile Hide", "all")
        selected.clear()
        dash.market_items_table.cellClicked.emit(0, 0)
        assert selected == [("Volatile Hide", "all")]

        selected.clear()
        dash.market_search_input.returnPressed.emit()
        assert selected == [("Volatile Hide", "all")]
        assert dash.market_items_table.currentRow() == 0
    finally:
        dash.close()


def test_unified_catalog_fuzzy_matching_year_guard_and_session_cache() -> None:
    from df_tracker.core.models import CatalogItem
    from df_tracker.data.item_catalog import ItemCatalog

    catalog = ItemCatalog(
        items=[
            CatalogItem(
                name="Christmas Stocking",
                normalized_name="christmasstocking",
                category="misc",
                scrap_value=0,
            )
        ]
    )
    added = catalog.register_market_names(
        [
            "CHRISTMAS GIFT 2016",
            "Christmas Gift 2016",
            "Christmas Stocking 2024",
            "Christmas Stocking 2025",
        ]
    )
    assert added == 3

    m1 = catalog.match("CHRISTMASG1FT2016")
    assert m1 is not None and m1.item.name == "Christmas Gift 2016"
    m1_cached = catalog.match("CHRISTMASG1FT2016")
    assert m1_cached is not None and m1_cached.item.name == "Christmas Gift 2016"

    m2 = catalog.match("CHRISTMASST0CKlNG2024")
    assert m2 is not None and m2.item.name == "Christmas Stocking 2024"

    m3 = catalog.match("CHRISTMASST0CKING2029")
    assert m3 is None


def test_lookup_market_price_requests_canonical_only_and_loot_fuzzy_indicator(
    tmp_path: Path,
) -> None:
    from df_tracker.app import DFTrackerApp
    from df_tracker.core.models import SessionValuationSummary, ValuatedLootItem, ValuationAction

    _ensure_qapp()
    requested: list[tuple[str, str]] = []

    class _FakeFetcher:
        def request(self, item_name: str, trade_zone: str, force: bool = False) -> None:
            requested.append((item_name, trade_zone))

        def stop(self) -> None:
            return None

    app = DFTrackerApp(
        db_path=tmp_path / "lookup_guard.db",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        app._price_fetcher = _FakeFetcher()
        app.db.upsert_price_cache(
            PriceCacheRecord(
                item_name="Christmas Gift 2016",
                trade_zone="Outpost Zone",
                market_price=30_000,
                min_price=30_000,
                avg_price=35_000,
                sample_count=3,
                updated_at=1.0,
            )
        )
        assert app._lookup_market_price("CHRISTMASGIFT2016") == 30_000
        assert requested == [("Christmas Gift 2016", "Outpost Zone")]

        requested.clear()
        assert app._lookup_market_price("GARBLED_XYZ_999") is None
        assert requested == []

        entry = ValuatedLootItem(
            timestamp=100.0,
            item_name="Christmas Gift 2016",
            quantity=1,
            market_unit_price=30_000,
            market_value=30_000,
            best_value=30_000,
            best_action=ValuationAction.SELL,
            match_type="fuzzy",
            confidence=0.84,
        )
        summary = SessionValuationSummary(
            item_count=1,
            market_sell_total=30_000,
            best_loot_total=30_000,
            best_combined_total=30_000,
        )
        app.dashboard.update_loot_entries([entry], summary, revision=1)
        item = app.dashboard.loot_table.item(0, 2)
        assert "(~84%)" in item.text()
        assert "Fuzzy OCR match" in item.toolTip()
    finally:
        app.shutdown()
