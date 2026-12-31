from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from df_tracker.app import DFTrackerApp
from df_tracker.capture.win32_window import (
    WindowsSingleInstanceMutex,
    enable_dark_title_bar,
)
from df_tracker.core.crash_guard import install_crash_handlers
from df_tracker.data.database import Database
from df_tracker.ui.single_instance import SingleInstanceGuard, build_instance_key


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_build_instance_key_isolates_custom_db_paths(tmp_path: Path) -> None:
    default_key = build_instance_key(None)
    k1 = build_instance_key(str(tmp_path / "a.db"))
    k2 = build_instance_key(str(tmp_path / "b.db"))
    assert default_key == "DFCompanion.SingleInstance"
    assert k1 != default_key
    assert k2 != default_key
    assert k1 != k2


def test_single_instance_guard_blocks_second_and_signals_first() -> None:
    _ensure_qapp()
    key = f"DFCompanion.Test.{uuid.uuid4().hex[:12]}"
    first = SingleInstanceGuard(key, use_win32_mutex=True)
    second = SingleInstanceGuard(key, use_win32_mutex=True)
    activated: list[bool] = []
    first.activate_requested.connect(lambda: activated.append(True))

    try:
        assert first.acquire_or_activate() is True
        assert first.is_primary is True
        assert second.acquire_or_activate() is False
        assert second.is_primary is False

        for _ in range(20):
            QCoreApplication.processEvents()
            if activated:
                break
        assert activated == [True]
    finally:
        second.close()
        first.close()

    third = SingleInstanceGuard(key, use_win32_mutex=True)
    try:
        assert third.acquire_or_activate() is True
    finally:
        third.close()


def test_windows_single_instance_mutex_and_dark_title_bar() -> None:
    assert enable_dark_title_bar(0) is False
    name = f"Local\\DFCompanion.MutexTest.{uuid.uuid4().hex[:10]}"
    m1 = WindowsSingleInstanceMutex(name)
    m2 = WindowsSingleInstanceMutex(name)
    try:
        assert m1.acquired is True
        if sys.platform == "win32":
            assert m2.acquired is False
    finally:
        m2.release()
        m1.release()


def test_crash_guard_logs_sanitized_traceback_and_restores_hooks(
    tmp_path: Path,
) -> None:
    recorded: list[str] = []
    prev_hook = sys.excepthook
    handle = install_crash_handlers(
        tmp_path / "logs",
        on_error=recorded.append,
        enable_faulthandler=False,
    )
    try:
        win_path = "C:" + "\\Users\\sampleuser\\boom.py"
        try:
            raise RuntimeError(f"failed reading {win_path}")
        except RuntimeError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
        log_text = handle.log_path.read_text(encoding="utf-8")
        assert "RuntimeError" in log_text
        assert "sampleuser" not in log_text
        assert len(recorded) == 1
        assert "sampleuser" not in recorded[0]
    finally:
        handle.uninstall()
    assert sys.excepthook is prev_hook


def test_database_sets_busy_timeout_for_file_backed_db(tmp_path: Path) -> None:
    db_file = tmp_path / "busy.db"
    db = Database(db_file)
    try:
        row = db._conn.execute("PRAGMA busy_timeout").fetchone()
        assert row is not None
        assert int(row[0]) >= 10000
    finally:
        db.close()

    assert db_file.exists()
    conn = sqlite3.connect(str(db_file))
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_app_bring_to_front_and_ensure_windows_on_screen() -> None:
    _ensure_qapp()
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        tracker.show_windows()
        tracker.dashboard.move(50_000, 50_000)
        tracker.overlay.move(50_000, 50_000)
        tracker._settings["overlay_pos"] = [50_000, 50_000]
        tracker.bring_to_front()
        assert tracker.dashboard.x() < 10_000
        assert tracker.dashboard.y() < 10_000
        assert tracker.overlay.x() < 10_000
        assert tracker.overlay.y() < 10_000
        assert tracker._settings["overlay_pos"] is None
    finally:
        tracker.shutdown()
