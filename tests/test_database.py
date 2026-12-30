import ast
import csv
from pathlib import Path
import sqlite3

from df_tracker.core.models import (
    LootEventRecord,
    OcrAliasRecord,
    PriceCacheRecord,
    SampleRecord,
    SessionRecord,
    TimerRecord,
)
from df_tracker.data.database import (
    Database,
    export_loot_log_csv,
    export_sessions_csv,
)


def test_database_initializes_all_required_tables(tmp_path):
    db_path = tmp_path / "tracker.db"
    with Database(db_path) as db:
        assert db.db_path == db_path

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        table_names = {row[0] for row in rows}
    finally:
        conn.close()

    expected = {
        "sessions",
        "samples",
        "loot_events",
        "price_cache",
        "ocr_aliases",
        "timers",
        "settings",
    }
    assert expected.issubset(table_names)


def test_database_sessions_crud_round_trip_and_reload(tmp_path):
    db_path = tmp_path / "tracker.db"
    with Database(db_path) as db:
        created = db.create_session(
            SessionRecord(
                started_at=1_700_000_000.0,
                ended_at=1_700_001_800.0,
                active_seconds=1_500.0,
                tag="SEZ Grind",
                notes="First run",
                start_level=179,
                end_level=180,
                xp_gained=950_000,
                xp_lost=200_000,
                net_xp=750_000,
                deaths=1,
                level_ups=1,
                boost_multiplier=1.5,
                session_xp_per_hour=1_800_000.0,
                base_xp_per_hour=1_200_000.0,
                cash_gained=42_500,
                session_cash_per_hour=102_000.0,
                loot_scrap_total=18_000,
                loot_market_total=64_000,
            )
        )
        assert created.id is not None

        fetched = db.get_session(created.id)
        assert fetched == created

        updated_record = SessionRecord(
            id=created.id,
            started_at=created.started_at,
            ended_at=1_700_002_400.0,
            active_seconds=2_100.0,
            tag="RR Boss",
            notes="Updated notes",
            start_level=179,
            end_level=180,
            xp_gained=1_200_000,
            xp_lost=200_000,
            net_xp=1_000_000,
            deaths=1,
            level_ups=1,
            boost_multiplier=1.5,
            session_xp_per_hour=1_714_285.71,
            base_xp_per_hour=1_142_857.14,
            cash_gained=55_000,
            session_cash_per_hour=94_285.71,
            loot_scrap_total=25_000,
            loot_market_total=80_000,
        )
        assert db.update_session(updated_record) is True
        assert db.get_session(created.id) == updated_record

    with Database(db_path) as db_reloaded:
        sessions = db_reloaded.list_sessions()
        assert len(sessions) == 1
        assert sessions[0] == updated_record
        assert db_reloaded.list_sessions(tag="RR Boss") == [updated_record]
        assert db_reloaded.list_sessions(tag="Other") == []
        assert db_reloaded.delete_session(created.id) is True
        assert db_reloaded.get_session(created.id) is None
        assert db_reloaded.delete_session(created.id) is False


def test_database_samples_and_loot_events_crud_and_cascade(tmp_path):
    db_path = tmp_path / "tracker.db"
    with Database(db_path) as db:
        session = db.create_session(SessionRecord(started_at=1_000.0))
        assert session.id is not None

        s1 = db.add_sample(
            SampleRecord(
                session_id=session.id,
                timestamp=1_060.0,
                active_seconds=60.0,
                level=179,
                current_xp=5_100_000,
                target_xp=7_000_000,
                xp_gained=100_000,
                xp_lost=0,
                net_xp=100_000,
                session_xp_per_hour=6_000_000.0,
                rolling_xp_per_hour=6_000_000.0,
                cash=12_500,
                cash_gained=2_500,
                session_cash_per_hour=150_000.0,
                rolling_cash_per_hour=150_000.0,
            )
        )
        assert s1.id is not None
        assert db.get_sample(s1.id) == s1

        s1_updated = SampleRecord(
            id=s1.id,
            session_id=session.id,
            timestamp=1_060.0,
            active_seconds=60.0,
            level=179,
            current_xp=5_120_000,
            target_xp=7_000_000,
            xp_gained=120_000,
            xp_lost=0,
            net_xp=120_000,
            session_xp_per_hour=7_200_000.0,
            rolling_xp_per_hour=7_200_000.0,
            cash=13_000,
            cash_gained=3_000,
            session_cash_per_hour=180_000.0,
            rolling_cash_per_hour=180_000.0,
        )
        assert db.update_sample(s1_updated) is True
        assert db.list_samples(session.id) == [s1_updated]

        l1 = db.add_loot_event(
            LootEventRecord(
                session_id=session.id,
                timestamp=1_080.0,
                raw_ocr_text="You found AA-l2",
                item_name="AA-12",
                kind="item",
                quantity=1,
                cash_value=0,
                scrap_value=14_000,
                market_value=32_000,
                best_action="SELL",
                confidence=0.91,
                crop_path="crops/loot_001.png",
                corrected=False,
            )
        )
        assert l1.id is not None
        assert db.get_loot_event(l1.id) == l1

        l1_updated = LootEventRecord(
            id=l1.id,
            session_id=session.id,
            timestamp=1_080.0,
            raw_ocr_text="You found AA-l2",
            item_name="AA-12",
            kind="item",
            quantity=1,
            cash_value=0,
            scrap_value=14_000,
            market_value=35_000,
            best_action="SELL",
            confidence=1.0,
            crop_path="crops/loot_001.png",
            corrected=True,
        )
        assert db.update_loot_event(l1_updated) is True
        assert db.list_loot_events(session.id) == [l1_updated]

        assert db.delete_sample(s1.id) is True
        assert db.list_samples(session.id) == []
        assert db.delete_loot_event(l1.id) is True
        assert db.delete_loot_event(l1.id) is False
        assert db.list_loot_events(session.id) == []

        s2 = db.add_sample(
            SampleRecord(session_id=session.id, timestamp=1_120.0, active_seconds=120.0)
        )
        assert s2.id is not None
        l2 = db.add_loot_event(
            LootEventRecord(
                session_id=session.id,
                timestamp=1_130.0,
                item_name="Bandages",
                quantity=2,
            )
        )
        assert l2.id is not None

        assert db.delete_session(session.id) is True
        assert db.list_samples(session.id) == []
        assert db.list_loot_events(session.id) == []


def test_database_price_cache_and_ocr_aliases_crud(tmp_path):
    db_path = tmp_path / "tracker.db"
    with Database(db_path) as db:
        p1 = db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AA-12",
                trade_zone="Secronom Bunker",
                market_price=35_000,
                min_price=30_000,
                avg_price=38_000,
                sample_count=12,
                updated_at=1_700_000_100.0,
            )
        )
        assert db.get_price_cache("AA-12", "Secronom Bunker") == p1
        assert db.get_price_cache("AA-12", "Nastya's Holdout") is None

        p1_updated = db.upsert_price_cache(
            PriceCacheRecord(
                item_name="AA-12",
                trade_zone="Secronom Bunker",
                market_price=40_000,
                min_price=34_000,
                avg_price=42_000,
                sample_count=15,
                updated_at=1_700_000_500.0,
            )
        )
        assert db.get_price_cache("AA-12", "Secronom Bunker") == p1_updated
        assert db.list_price_cache(trade_zone="Secronom Bunker") == [p1_updated]
        assert db.delete_price_cache("AA-12", "Secronom Bunker") is True
        assert db.get_price_cache("AA-12", "Secronom Bunker") is None

        a1 = db.upsert_ocr_alias("AA-l2", "AA-12", timestamp=1_700_000_200.0)
        assert a1 == OcrAliasRecord(
            raw_text="AA-l2",
            canonical_name="AA-12",
            created_at=1_700_000_200.0,
            updated_at=1_700_000_200.0,
        )
        assert db.get_ocr_alias("AA-l2") == a1

        a1_updated = db.upsert_ocr_alias(
            "AA-l2", "AA-12 Shotgun", timestamp=1_700_000_300.0
        )
        assert a1_updated.created_at == 1_700_000_200.0
        assert a1_updated.updated_at == 1_700_000_300.0
        assert a1_updated.canonical_name == "AA-12 Shotgun"
        assert db.list_ocr_aliases() == [a1_updated]
        assert db.delete_ocr_alias("AA-l2") is True
        assert db.get_ocr_alias("AA-l2") is None


def test_database_timers_and_settings_crud(tmp_path):
    db_path = tmp_path / "tracker.db"
    with Database(db_path) as db:
        t1 = db.create_timer(
            TimerRecord(
                name="Damage Boost",
                category="boost",
                duration_seconds=3_600.0,
                started_at=1_700_000_000.0,
                expires_at=1_700_003_600.0,
                is_active=True,
                alerted_5m=False,
                alerted_1m=False,
                alerted_expired=False,
            )
        )
        assert t1.id is not None
        assert db.get_timer(t1.id) == t1

        t1_updated = TimerRecord(
            id=t1.id,
            name="Damage Boost",
            category="boost",
            duration_seconds=3_600.0,
            started_at=1_700_000_000.0,
            expires_at=1_700_003_600.0,
            is_active=False,
            alerted_5m=True,
            alerted_1m=True,
            alerted_expired=True,
        )
        assert db.update_timer(t1_updated) is True
        assert db.get_timer(t1.id) == t1_updated
        assert db.list_timers(active_only=True) == []
        assert db.list_timers(active_only=False) == [t1_updated]
        assert db.delete_timer(t1.id) is True
        assert db.get_timer(t1.id) is None

        db.set_setting("theme", "DF Native (Outpost)", timestamp=1_700_000_000.0)
        db.set_setting("overlay_opacity", 0.85, timestamp=1_700_000_001.0)
        db.set_setting(
            "calibration_regions",
            {"xp": [10, 20, 300, 40], "cash": [10, 65, 160, 30]},
            timestamp=1_700_000_002.0,
        )
        assert db.get_setting("theme") == "DF Native (Outpost)"
        assert db.get_setting("overlay_opacity") == 0.85
        assert db.get_setting("calibration_regions") == {
            "xp": [10, 20, 300, 40],
            "cash": [10, 65, 160, 30],
        }
        assert db.get_setting("missing_key", default="fallback") == "fallback"

        db.set_setting("theme", "Modern Obsidian", timestamp=1_700_000_010.0)
        assert db.get_setting("theme") == "Modern Obsidian"
        assert db.list_settings() == {
            "theme": "Modern Obsidian",
            "overlay_opacity": 0.85,
            "calibration_regions": {
                "xp": [10, 20, 300, 40],
                "cash": [10, 65, 160, 30],
            },
        }
        assert db.delete_setting("overlay_opacity") is True
        assert db.get_setting("overlay_opacity") is None
        assert db.delete_setting("overlay_opacity") is False


def test_csv_exporters_write_utf8_bom_session_summaries_and_loot_logs(tmp_path):
    db_path = tmp_path / "tracker.db"
    sessions_csv = tmp_path / "exports" / "sessions.csv"
    loot_csv = tmp_path / "exports" / "loot.csv"

    with Database(db_path) as db:
        session = db.create_session(
            SessionRecord(
                started_at=1_700_000_000.0,
                ended_at=1_700_001_800.0,
                active_seconds=1_800.0,
                tag="SEZ Run",
                notes="With boost",
                start_level=179,
                end_level=180,
                xp_gained=1_200_000,
                xp_lost=300_000,
                net_xp=900_000,
                deaths=1,
                level_ups=1,
                boost_multiplier=1.5,
                session_xp_per_hour=1_800_000.0,
                base_xp_per_hour=1_200_000.0,
                cash_gained=20_000,
                session_cash_per_hour=40_000.0,
                loot_scrap_total=15_000,
                loot_market_total=50_000,
            )
        )
        assert session.id is not None

        db.add_loot_event(
            LootEventRecord(
                session_id=session.id,
                timestamp=1_700_000_300.0,
                raw_ocr_text="You found $1,500",
                item_name="Cash",
                kind="cash",
                quantity=1,
                cash_value=1_500,
                scrap_value=0,
                market_value=0,
                best_action="CASH",
                confidence=0.99,
            )
        )
        db.add_loot_event(
            LootEventRecord(
                session_id=session.id,
                timestamp=1_700_000_600.0,
                raw_ocr_text="Found: AA-12",
                item_name="AA-12",
                kind="item",
                quantity=1,
                cash_value=0,
                scrap_value=15_000,
                market_value=50_000,
                best_action="SELL",
                confidence=0.95,
                crop_path="crops/aa12.png",
                corrected=True,
            )
        )

        db.export_sessions_csv(sessions_csv)
        db.export_loot_log_csv(session.id, loot_csv)

    raw_sessions = sessions_csv.read_bytes()
    assert raw_sessions.startswith(b"\xef\xbb\xbf")
    with sessions_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    row = rows[0]
    assert row["tag"] == "SEZ Run"
    assert int(row["cash_gained"]) == 20_000
    assert int(row["loot_scrap_total"]) == 15_000
    assert int(row["loot_market_total"]) == 50_000
    assert float(row["session_xp_per_hour"]) == 1_800_000.0
    assert float(row["base_xp_per_hour"]) == 1_200_000.0
    assert float(row["session_cash_per_hour"]) == 40_000.0
    assert float(row["total_scrap_per_hour"]) == 70_000.0
    assert float(row["total_market_per_hour"]) == 140_000.0

    raw_loot = loot_csv.read_bytes()
    assert raw_loot.startswith(b"\xef\xbb\xbf")
    with loot_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        loot_rows = list(csv.DictReader(handle))
    assert len(loot_rows) == 2
    assert loot_rows[0]["kind"] == "cash"
    assert int(loot_rows[0]["cash_value"]) == 1_500
    assert loot_rows[1]["item_name"] == "AA-12"
    assert int(loot_rows[1]["scrap_total"]) == 15_000
    assert int(loot_rows[1]["market_sell_total"]) == 50_000
    assert loot_rows[1]["best_action"] == "SELL"
    assert loot_rows[1]["corrected"] == "True"

    standalone_csv = tmp_path / "standalone_sessions.csv"
    export_sessions_csv(standalone_csv, [])
    assert standalone_csv.read_bytes().startswith(b"\xef\xbb\xbf")

    standalone_loot = tmp_path / "standalone_loot.csv"
    export_loot_log_csv(standalone_loot, [])
    assert standalone_loot.read_bytes().startswith(b"\xef\xbb\xbf")


def test_core_and_data_packages_have_zero_qt_or_win32_imports():
    repo_root = Path(__file__).resolve().parent.parent
    target_dirs = [
        repo_root / "df_tracker" / "core",
        repo_root / "df_tracker" / "data",
    ]
    forbidden_roots = {
        "PySide6",
        "PyQt5",
        "PyQt6",
        "win32api",
        "win32con",
        "win32gui",
        "win32process",
        "pywintypes",
        "ctypes",
    }

    py_files: list[Path] = []
    for target_dir in target_dirs:
        py_files.extend(target_dir.rglob("*.py"))
    assert py_files

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root not in forbidden_roots
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                assert root not in forbidden_roots


