from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
import sys
import threading
import time
import zipfile

import pytest

from df_tracker.core.crash_guard import (
    LOG_FILENAME,
    MAX_LOG_BYTES,
    install_crash_handlers,
)
from df_tracker.core.diagnostics import (
    build_bug_report_zip_bytes,
    sanitize_text,
)
from df_tracker.core.models import (
    CashReading,
    LootEventRecord,
    SampleRecord,
    SessionRecord,
    TimerRecord,
    XpReading,
)
from df_tracker.core.perf_monitor import PerfMonitor, PerfSnapshot, SpikeEvent
from df_tracker.core.session_engine import SessionEngine
from df_tracker.core.tracer import SpanRecord, SpanTracer
from df_tracker.data.database import Database
from df_tracker.data.item_catalog import ItemCatalog


@pytest.mark.parametrize(
    "bad_value",
    [0.0, -1.0, float("-inf")],
)
def test_session_engine_rejects_non_positive_boost_multiplier_init(
    bad_value: float,
) -> None:
    with pytest.raises(ValueError):
        SessionEngine(boost_multiplier=bad_value)


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf")])
def test_session_engine_init_rejects_non_finite_boost(bad_value: float) -> None:
    with pytest.raises(ValueError):
        SessionEngine(boost_multiplier=bad_value)


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf")])
def test_session_engine_windows_reject_non_finite(bad_value: float) -> None:
    engine = SessionEngine()
    with pytest.raises(ValueError):
        engine.set_live_window_seconds(bad_value)
    with pytest.raises(ValueError):
        engine.set_rolling_window_seconds(bad_value)


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf")])
def test_session_engine_set_boost_multiplier_rejects_non_finite(bad_value: float) -> None:
    engine = SessionEngine()
    with pytest.raises(ValueError):
        engine.set_boost_multiplier(bad_value)


def test_session_engine_observe_boost_ignores_inf() -> None:
    engine = SessionEngine(boost_multiplier=1.0)
    engine.observe_boost(float("inf"))
    assert math.isfinite(engine.boost_multiplier)
    assert engine.boost_multiplier == 1.0


def test_session_engine_observe_boost_ignores_nan_and_non_positive() -> None:
    engine = SessionEngine(boost_multiplier=1.5)
    engine.observe_boost(float("nan"))
    assert engine.boost_multiplier == 1.5
    engine.observe_boost(0.0)
    assert engine.boost_multiplier == 1.5
    engine.observe_boost(-2.0)
    assert engine.boost_multiplier == 1.5


def test_session_engine_rejects_non_positive_windows() -> None:
    engine = SessionEngine()
    for bad in (0.0, -5.0):
        with pytest.raises(ValueError):
            SessionEngine(live_window_seconds=bad)
        with pytest.raises(ValueError):
            SessionEngine(rolling_window_seconds=bad)
        with pytest.raises(ValueError):
            engine.set_live_window_seconds(bad)
        with pytest.raises(ValueError):
            engine.set_rolling_window_seconds(bad)


def test_session_engine_handles_negative_and_backward_timestamps() -> None:
    engine = SessionEngine()
    engine.start(timestamp=-100.0)
    snap = engine.ingest_xp(
        XpReading(level=10, current_xp=100, target_xp=1000, percent=10.0, precision_step=1),
        timestamp=-90.0,
    )
    assert math.isfinite(snap.active_seconds)
    assert snap.active_seconds == 10.0
    snap2 = engine.ingest_xp(
        XpReading(level=10, current_xp=200, target_xp=1000, percent=20.0, precision_step=1),
        timestamp=-120.0,
    )
    assert math.isfinite(snap2.active_seconds)
    assert snap2.active_seconds >= 0.0
    assert math.isfinite(snap2.session_xp_per_hour)
    assert math.isfinite(snap2.rolling_xp_per_hour)
    assert math.isfinite(snap2.live_xp_per_hour)


def test_session_engine_handles_backward_timestamp_event_order() -> None:
    engine = SessionEngine(live_window_seconds=60.0, rolling_window_seconds=60.0)
    engine.start(timestamp=100.0)
    engine.ingest_xp(
        XpReading(level=10, current_xp=100, target_xp=10000, percent=1.0, precision_step=1),
        timestamp=100.0,
    )
    engine.ingest_xp(
        XpReading(level=10, current_xp=200, target_xp=10000, percent=2.0, precision_step=1),
        timestamp=200.0,
    )
    snap = engine.ingest_xp(
        XpReading(level=10, current_xp=300, target_xp=10000, percent=3.0, precision_step=1),
        timestamp=150.0,
    )
    assert math.isfinite(snap.session_xp_per_hour)
    assert math.isfinite(snap.rolling_xp_per_hour)
    assert math.isfinite(snap.live_xp_per_hour)


def test_session_engine_handles_nan_and_inf_timestamps() -> None:
    engine = SessionEngine()
    engine.start(timestamp=100.0)
    engine.ingest_xp(
        XpReading(level=10, current_xp=100, target_xp=1000, percent=10.0, precision_step=1),
        timestamp=100.0,
    )
    for bad_ts in (float("nan"), float("inf"), float("-inf")):
        snap = engine.snapshot(timestamp=bad_ts)
        assert not math.isnan(snap.session_xp_per_hour)
        assert not math.isnan(snap.rolling_xp_per_hour)
        assert not math.isnan(snap.live_xp_per_hour)
        assert math.isfinite(snap.base_xp_per_hour)


def test_session_engine_handles_concurrent_ingest_snapshot_reset() -> None:
    engine = SessionEngine()
    errors: list[BaseException] = []
    stop_event = threading.Event()

    def xp_worker() -> None:
        xp = 0
        try:
            while not stop_event.is_set():
                xp += 50
                engine.ingest_xp(
                    XpReading(
                        level=20,
                        current_xp=xp,
                        target_xp=max(xp + 1000, 100000),
                        percent=1.0,
                        precision_step=1,
                    ),
                    timestamp=time.time(),
                )
        except BaseException as exc:
            errors.append(exc)

    def cash_worker() -> None:
        cash = 0
        try:
            while not stop_event.is_set():
                cash += 100
                engine.ingest_cash(CashReading(amount=cash), timestamp=time.time())
        except BaseException as exc:
            errors.append(exc)

    def reset_worker() -> None:
        try:
            for _ in range(80):
                engine.reset()
                time.sleep(0.001)
        except BaseException as exc:
            errors.append(exc)

    def snapshot_worker() -> None:
        try:
            while not stop_event.is_set():
                snap = engine.snapshot(timestamp=time.time())
                assert snap.active_seconds >= 0.0
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=xp_worker),
        threading.Thread(target=cash_worker),
        threading.Thread(target=reset_worker),
        threading.Thread(target=snapshot_worker),
    ]
    for t in threads:
        t.start()
    time.sleep(0.25)
    stop_event.set()
    for t in threads:
        t.join(timeout=2.0)

    assert not errors, f"Concurrent SessionEngine errors: {errors!r}"


def test_crash_guard_install_uninstall_logs_and_redacts_paths(tmp_path: Path) -> None:
    orig_sys_hook = sys.excepthook
    orig_thread_hook = getattr(threading, "excepthook", None)
    captured: list[str] = []

    handle = install_crash_handlers(
        tmp_path,
        on_error=captured.append,
        enable_faulthandler=False,
    )
    try:
        try:
            prefix = "C:\\" + "Users" + "\\"
            user = "al" + "ice"
            raise RuntimeError(f"boom at {prefix}{user}\\secret\\file.txt")
        except RuntimeError:
            exc_type, exc_val, exc_tb = sys.exc_info()
            sys.excepthook(exc_type, exc_val, exc_tb)
    finally:
        handle.uninstall()

    assert sys.excepthook is orig_sys_hook
    if orig_thread_hook is not None:
        assert threading.excepthook is orig_thread_hook

    log_text = (tmp_path / LOG_FILENAME).read_text(encoding="utf-8")
    assert "RuntimeError" in log_text
    assert "alice" not in log_text
    assert "<redacted>" in log_text
    assert captured and "alice" not in captured[0]


def test_crash_guard_repeated_install_uninstall_and_rotation(tmp_path: Path) -> None:
    orig_sys_hook = sys.excepthook
    for _ in range(5):
        handle = install_crash_handlers(tmp_path, enable_faulthandler=False)
        handle.uninstall()
        handle.uninstall()
    assert sys.excepthook is orig_sys_hook

    handle = install_crash_handlers(tmp_path, enable_faulthandler=False)
    try:
        big_msg = "X" * 150_000
        for i in range(5):
            handle.logger.error("msg %d %s", i, big_msg)
    finally:
        handle.uninstall()

    rotated = tmp_path / f"{LOG_FILENAME}.1"
    assert rotated.exists()
    assert (tmp_path / LOG_FILENAME).stat().st_size <= MAX_LOG_BYTES + 1024


def test_perf_monitor_handles_nan_and_inf_latencies() -> None:
    mon = PerfMonitor()
    mon.record_ocr_ms(float("nan"))
    mon.record_ui_ms(float("nan"))
    snap = mon.snapshot()
    assert math.isfinite(snap.last_ocr_ms)
    assert math.isfinite(snap.last_ui_ms)

    is_ocr_spike = mon.record_ocr_ms(float("inf"))
    is_ui_spike = mon.record_ui_ms(float("inf"))
    assert is_ocr_spike is False
    assert is_ui_spike is False
    snap_inf = mon.snapshot()
    assert math.isfinite(snap_inf.last_ocr_ms)
    assert math.isfinite(snap_inf.last_ui_ms)


def test_perf_monitor_rejects_inf_into_finite_snapshot() -> None:
    mon = PerfMonitor()
    mon.record_ocr_ms(float("inf"))
    mon.record_ui_ms(float("inf"))
    snap = mon.snapshot()
    assert math.isfinite(snap.last_ocr_ms)
    assert math.isfinite(snap.max_ocr_ms)
    assert math.isfinite(snap.last_ui_ms)
    assert math.isfinite(snap.max_ui_ms)


def test_tracer_nested_exception_and_concurrent_spans() -> None:
    tracer = SpanTracer(max_spans=500)
    with pytest.raises(ValueError):
        with tracer.start_span("outer", category="test"):
            with tracer.start_span("inner", category="test"):
                raise ValueError("inner failure")

    spans = tracer.recent_spans(10)
    assert len(spans) == 2
    assert spans[0].name == "inner"
    assert spans[0].status == "ERROR"
    assert spans[1].name == "outer"
    assert spans[1].status == "ERROR"
    assert spans[0].parent_span_id == spans[1].span_id

    errors: list[BaseException] = []

    def span_worker(worker_id: int) -> None:
        try:
            for i in range(25):
                with tracer.start_span(f"w{worker_id}_outer_{i}"):
                    with tracer.start_span(f"w{worker_id}_inner_{i}"):
                        pass
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=span_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)

    assert not errors
    assert len(tracer.recent_spans(500)) >= 200


def test_tracer_load_spans_with_nan_and_inf(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad_spans.json"
    bad_file.write_text(
        json.dumps(
            {
                "spans": [
                    {
                        "trace_id": "t1",
                        "span_id": "s1",
                        "parent_span_id": None,
                        "name": "bad",
                        "category": "test",
                        "start_ns": 1000,
                        "end_ns": 2000,
                        "duration_ms": float("nan"),
                        "thread_name": "main",
                        "attributes": {},
                        "status": "OK",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    tracer = SpanTracer()
    loaded = tracer.load_spans_json(bad_file)
    assert loaded == 1
    summary = tracer.bottleneck_summary()
    assert isinstance(summary, str)


def test_diagnostics_bug_report_zip_with_corrupt_crop_and_non_finite_perf(
    tmp_path: Path,
) -> None:
    crop_file = tmp_path / "corrupt_crop.png"
    raw_bytes = b"\xff\xfe\x00\x80not-a-valid-png-or-utf8\xfa\xfb"
    crop_file.write_bytes(raw_bytes)

    snap = PerfSnapshot(
        cpu_percent=12.5,
        last_ocr_ms=float("inf"),
        max_ocr_ms=float("nan"),
        last_ui_ms=10.0,
        max_ui_ms=20.0,
        spike_count=1,
    )
    spike = SpikeEvent(
        timestamp=100.0,
        elapsed_seconds=5.0,
        kind="OCR",
        cpu_percent=12.5,
        memory_mb=100.0,
        ocr_ms=float("inf"),
        ui_ms=10.0,
        verdict="App Spike",
        detail="inf detail",
    )
    data = build_bug_report_zip_bytes(
        app_version="0.3.2",
        settings={"theme_id": "df_native", "secret_key": "must_not_leak"},
        perf_snapshot=snap,
        spikes=[spike],
        ocr_debug_lines=["C:\\" + "Users" + "\\bob\\debug.log"],
        recent_errors=["/home/bob/err.log"],
        include_last_crop=True,
        last_crop_path=crop_file,
    )
    import io

    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        names = set(zf.namelist())
        assert "last_loot_crop.png" in names
        assert zf.read("last_loot_crop.png") == raw_bytes
        env_text = zf.read("environment.json").decode("utf-8")
        assert "must_not_leak" not in env_text
        assert "bob" not in zf.read("ocr_debug_log.txt").decode("utf-8")
        assert "bob" not in zf.read("unhandled_errors.txt").decode("utf-8")


def test_diagnostics_bug_report_zip_emits_strict_json_for_non_finite_perf() -> None:
    snap = PerfSnapshot(
        cpu_percent=10.0,
        last_ocr_ms=float("inf"),
        max_ocr_ms=float("nan"),
        last_ui_ms=5.0,
        max_ui_ms=10.0,
        spike_count=1,
    )
    data = build_bug_report_zip_bytes(
        app_version="0.3.2",
        settings={},
        perf_snapshot=snap,
    )
    import io

    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        perf_text = zf.read("performance_summary.json").decode("utf-8")
        json.loads(
            perf_text,
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"non-JSON {c}")),
        )


def test_crash_guard_out_of_order_uninstall_restores_original_hook(
    tmp_path: Path,
) -> None:
    orig_sys_hook = sys.excepthook
    handle_a = install_crash_handlers(tmp_path / "a", enable_faulthandler=False)
    handle_b = install_crash_handlers(tmp_path / "b", enable_faulthandler=False)
    try:
        handle_a.uninstall()
        handle_b.uninstall()
        assert sys.excepthook is orig_sys_hook
    finally:
        sys.excepthook = orig_sys_hook


def test_diagnostics_sanitize_text_handles_multiple_path_styles() -> None:
    assert "alice" not in sanitize_text("C:\\" + "Users" + "\\alice\\Documents\\x.txt")
    assert "alice" not in sanitize_text("C:/" + "Users" + "/alice/Documents/x.txt")
    assert "alice" not in sanitize_text("/" + "Users" + "/alice/x.txt")
    assert "alice" not in sanitize_text("/home/alice/x.txt")


def test_item_catalog_aliases_edge_cases_huge_and_unicode() -> None:
    catalog = ItemCatalog()
    with pytest.raises(ValueError):
        catalog.learn_alias("", "Painkillers")
    with pytest.raises(ValueError):
        catalog.learn_alias("   \t\n  ", "Painkillers")
    with pytest.raises(ValueError):
        catalog.learn_alias("PK", "   ")

    assert catalog.match("") is None
    assert catalog.match("   ") is None
    assert catalog.match("12345") is None

    huge_name = "Z" * 20_000
    t0 = time.perf_counter()
    assert catalog.match(huge_name) is None
    assert time.perf_counter() - t0 < 1.0

    assert catalog.match("日本語アイテム\x00🔥") is None
    resolved = catalog.learn_alias("  Café_Item  ", "Custom Unicode 日本語")
    assert resolved == "Custom Unicode 日本語"
    matched = catalog.match("café_item")
    assert matched is not None
    assert matched.match_type == "alias"
    assert matched.item.name == "Custom Unicode 日本語"


def test_database_get_setting_handles_corrupt_json(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt.sqlite"
    with Database(db_path) as db:
        db._conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            ("bad_key", "{not valid json", 1.0),
        )
        db._conn.commit()
        assert db.get_setting("bad_key", default="fallback") == "fallback"


def test_database_list_settings_handles_corrupt_json(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt_list.sqlite"
    with Database(db_path) as db:
        db.set_setting("good", 42)
        db._conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            ("bad_key", "{not valid json", 1.0),
        )
        db._conn.commit()
        settings = db.list_settings()
        assert settings["good"] == 42


def test_database_non_finite_floats_in_records(tmp_path: Path) -> None:
    db_path = tmp_path / "nan.sqlite"
    with Database(db_path) as db:
        sess = db.create_session(
            SessionRecord(
                started_at=100.0,
                active_seconds=float("inf"),
                session_xp_per_hour=float("inf"),
                boost_multiplier=1.0,
            )
        )
        assert sess.id is not None
        loaded_sess = db.get_session(sess.id)
        assert loaded_sess is not None
        assert math.isfinite(loaded_sess.active_seconds)
        assert math.isfinite(loaded_sess.session_xp_per_hour)

        sample = db.add_sample(
            SampleRecord(
                session_id=sess.id,
                timestamp=101.0,
                active_seconds=float("inf"),
                session_xp_per_hour=float("inf"),
            )
        )
        assert sample.id is not None
        loaded_sample = db.get_sample(sample.id)
        assert loaded_sample is not None
        assert math.isfinite(loaded_sample.session_xp_per_hour)
        assert math.isfinite(loaded_sample.active_seconds)

        timer = db.create_timer(
            TimerRecord(
                name="nan_timer",
                duration_seconds=float("inf"),
                started_at=100.0,
                expires_at=float("inf"),
            )
        )
        assert timer.id is not None
        loaded_timer = db.get_timer(timer.id)
        assert loaded_timer is not None
        assert math.isfinite(loaded_timer.duration_seconds)
        assert math.isfinite(loaded_timer.expires_at)


def test_database_preserves_float_type_for_nan_in_records(tmp_path: Path) -> None:
    db_path = tmp_path / "nan_null.sqlite"
    with Database(db_path) as db:
        sess = db.create_session(
            SessionRecord(started_at=100.0, session_xp_per_hour=float("nan"))
        )
        assert sess.id is not None
        loaded_sess = db.get_session(sess.id)
        assert loaded_sess is not None
        assert isinstance(loaded_sess.session_xp_per_hour, float)


def test_database_cascading_deletes_samples_and_loot(tmp_path: Path) -> None:
    db_path = tmp_path / "cascade.sqlite"
    with Database(db_path) as db:
        sess = db.create_session(SessionRecord(started_at=100.0))
        assert sess.id is not None
        db.add_sample(SampleRecord(session_id=sess.id, timestamp=101.0))
        db.add_loot_event(
            LootEventRecord(session_id=sess.id, timestamp=102.0, item_name="Bandages")
        )
        assert len(db.list_samples(sess.id)) == 1
        assert len(db.list_loot_events(sess.id)) == 1
        assert db.delete_session(sess.id) is True
        assert db.list_samples(sess.id) == []
        assert db.list_loot_events(sess.id) == []


def test_database_concurrent_reads_and_writes_with_busy_timeout(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.sqlite"
    with Database(db_path) as init_db:
        sess = init_db.create_session(SessionRecord(started_at=100.0))
        assert sess.id is not None
        session_id = sess.id
        timeout_row = init_db._conn.execute("PRAGMA busy_timeout").fetchone()
        assert timeout_row is not None and int(timeout_row[0]) == 10000

    errors: list[BaseException] = []

    def writer() -> None:
        try:
            with Database(db_path) as wdb:
                for i in range(40):
                    wdb.add_sample(
                        SampleRecord(
                            session_id=session_id,
                            timestamp=100.0 + i,
                            active_seconds=float(i),
                        )
                    )
        except sqlite3.Error as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            with Database(db_path) as rdb:
                for _ in range(40):
                    _ = rdb.list_samples(session_id)
        except sqlite3.Error as exc:
            errors.append(exc)

    t_write = threading.Thread(target=writer)
    t_read = threading.Thread(target=reader)
    t_write.start()
    t_read.start()
    t_write.join(timeout=5.0)
    t_read.join(timeout=5.0)

    assert not errors, f"Concurrent SQLite errors: {errors!r}"
    with Database(db_path) as verify_db:
        assert len(verify_db.list_samples(session_id)) == 40
