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


def test_capture_worker_caches_outpost_sidebar_and_skips_unfocused_probe() -> None:
    from PIL import Image
    from df_tracker.capture.ocr_engine import CaptureWorker, OcrResult
    from df_tracker.capture.screen_grabber import NormalizedRegion
    from df_tracker.capture.win32_window import KeyReleasePoller, WindowInfo, WindowRect

    class _FakeHelper:
        def __init__(self) -> None:
            self.is_fg = True
            self.backend = self

        def find_game_window(self) -> WindowInfo:
            rect = WindowRect(0, 0, 1920, 1080)
            return WindowInfo(
                hwnd=1,
                title="Dead Frontier",
                process_name="DeadFrontier.exe",
                pid=100,
                client_rect=rect,
                window_rect=rect,
                is_foreground=self.is_fg,
                is_visible=True,
            )

        def is_key_down(self, _vk: int) -> bool:
            return False

        def create_key_poller(self, **_kw) -> KeyReleasePoller:
            return KeyReleasePoller(backend=self)

    class _FakeGrabber:
        def __init__(self) -> None:
            self.img = Image.new("RGB", (320, 320), (20, 20, 20))

        def grab_region(self, _rect: WindowRect, _reg: NormalizedRegion) -> Image.Image:
            return self.img

        def close(self) -> None:
            pass

    class _CountingOcr:
        def __init__(self) -> None:
            self.sidebar_calls = 0

        def read_xp(self, _img: Image.Image):
            return None, OcrResult(text="", confidence=0.0, lines=())

        def read_cash(self, _img: Image.Image):
            return None, OcrResult(text="", confidence=0.0, lines=())

        def read_loot(self, _img: Image.Image):
            return None, OcrResult(text="", confidence=0.0, lines=())

        def read_exp_boost(self, _img: Image.Image):
            return None, OcrResult(text="", confidence=0.0, lines=())

        def read_outpost_sidebar(self, _img: Image.Image):
            self.sidebar_calls += 1
            return None, OcrResult(text="sidebar", confidence=0.5, lines=())

    now = [100.0]
    helper = _FakeHelper()
    grabber = _FakeGrabber()
    ocr = _CountingOcr()
    worker = CaptureWorker(
        window_helper=helper,
        grabber=grabber,
        ocr_engine=ocr,
        regions={
            "xp": NormalizedRegion(0.0, 0.0, 0.1, 0.05),
            "outpost_sidebar": NormalizedRegion(0.0, 0.2, 0.2, 0.4),
        },
        clock=lambda: now[0],
        outpost_mode=True,
    )
    worker.poll_once()
    now[0] += 1.0
    worker.poll_once()
    assert ocr.sidebar_calls == 1

    worker.set_outpost_mode(False)
    worker._reset_ocr_caches()
    worker._next_outpost_probe_at = 0.0
    helper.is_fg = False
    for _ in range(4):
        now[0] += 1.0
        worker.poll_once()
    assert ocr.sidebar_calls == 1

    helper.is_fg = True
    for brightness in (20, 140, 30, 180, 60):
        grabber.img = Image.new("RGB", (320, 320), (brightness, brightness, brightness))
        now[0] += 1.0
        worker.poll_once()
    assert ocr.sidebar_calls == 1

    now[0] += 1.0
    worker.poll_once()
    assert ocr.sidebar_calls == 2
    assert worker._outpost_probe_failures == 1
    assert worker._next_outpost_probe_at == now[0] + 8.0

    grabber.img = Image.new("RGB", (320, 320), (200, 200, 200))
    now[0] += 9.0
    worker.poll_once()
    assert ocr.sidebar_calls == 2
    now[0] += 1.0
    worker.poll_once()
    assert ocr.sidebar_calls == 3
    assert worker._outpost_probe_failures == 2
    assert worker._next_outpost_probe_at == now[0] + 16.0
