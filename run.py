from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Optional, Sequence

from PySide6.QtWidgets import QApplication

from df_tracker.app import DFTrackerApp, default_data_dir, run_smoke_test
from df_tracker.capture.win32_window import enable_dpi_awareness, set_app_user_model_id
from df_tracker.core.crash_guard import install_crash_handlers
from df_tracker.ui.single_instance import SingleInstanceGuard, build_instance_key
from df_tracker.ui.tray import create_app_icon


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="df-tracker",
        description="DF Companion — Dead Frontier 1 OCR Overlay & Session Companion",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run end-to-end verification across all 6 tabs, 4 themes, opacity, loot correction, timers, and CSV export, then exit.",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Optional custom SQLite database file path.",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Disable system tray icon and exit when closing the dashboard window.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"
    if not is_offscreen and not args.smoke_test:
        enable_dpi_awareness()
        set_app_user_model_id()

    qt_app = QApplication.instance()
    if qt_app is None:
        qt_app = QApplication(sys.argv[:1])
    assert isinstance(qt_app, QApplication)
    qt_app.setApplicationName("DF Companion")
    qt_app.setOrganizationName("DFTracker")
    qt_app.setWindowIcon(create_app_icon())

    if args.smoke_test:
        summary = run_smoke_test()
        print(
            "[DF Companion] SMOKE TEST PASSED: "
            f"tabs={summary['tabs_verified']} "
            f"themes={len(summary['themes_verified'])} "
            f"xp_gained={summary['xp_gained']:,} "
            f"loot_entries={summary['loot_entries']} "
            f"timers={summary['active_timers']} "
            f"sessions_csv={summary['sessions_exported']} "
            f"loot_csv={summary['loot_rows_exported']} "
            f"overlay_opacity={int(round(summary['overlay_opacity'] * 100))}% "
            f"dashboard_opacity={int(round(summary['dashboard_opacity'] * 100))}%"
        )
        return 0

    enable_tray = not args.no_tray
    if enable_tray:
        qt_app.setQuitOnLastWindowClosed(False)

    guard: Optional[SingleInstanceGuard] = None
    crash_guard = None
    if not is_offscreen:
        guard = SingleInstanceGuard(build_instance_key(args.db_path), parent=qt_app)
        if not guard.acquire_or_activate():
            return 0
        log_dir = (
            default_data_dir() / "logs"
            if not args.db_path or str(args.db_path) == ":memory:"
            else Path(args.db_path).resolve().parent / "logs"
        )
        error_sink: list = []
        crash_guard = install_crash_handlers(
            log_dir,
            on_error=lambda msg: error_sink[0](msg) if error_sink else None,
        )

    tracker = DFTrackerApp(
        db_path=args.db_path,
        auto_start_worker=True,
        enable_tray=enable_tray,
    )
    if crash_guard is not None:
        error_sink.append(tracker.record_error)
    if guard is not None:
        guard.activate_requested.connect(tracker.bring_to_front)
    if hasattr(qt_app, "commitDataRequest"):
        qt_app.commitDataRequest.connect(lambda _mgr: tracker.shutdown())

    def _cleanup() -> None:
        tracker.shutdown()
        if guard is not None:
            guard.close()
        if crash_guard is not None:
            crash_guard.uninstall()

    qt_app.aboutToQuit.connect(_cleanup)
    tracker.show_windows()
    return int(qt_app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
