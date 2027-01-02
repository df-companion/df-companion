from __future__ import annotations

from collections import deque
import csv
from dataclasses import replace
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Optional, Union

from PIL import Image
from PySide6.QtCore import QCoreApplication, QObject, QPoint, QRect, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog

from df_tracker import __version__

from df_tracker.capture.ocr_engine import (
    CaptureEvent,
    CaptureStatus,
    CaptureWorker,
    RapidOcrEngine,
)
from df_tracker.capture.screen_grabber import (
    DEFAULT_CAPTURE_REGIONS,
    NormalizedRegion,
    PixelRect,
    ScreenGrabber,
)
from df_tracker.capture.win32_window import (
    Win32WindowHelper,
    WindowRect,
    enable_dark_title_bar,
    get_process_memory_mb,
    set_process_below_normal_priority,
    virtual_key_code,
)
from df_tracker.core.diagnostics import (
    BugReportSubmissionResult,
    DEFAULT_BUG_REPORT_ENDPOINT,
    build_bug_report_payload,
    build_bug_report_zip_bytes,
    build_github_issue_url,
    export_bug_report_zip,
    submit_bug_report,
)
from df_tracker.core.perf_monitor import PerfMonitor
from df_tracker.core.tracer import SpanTracer
from df_tracker.core.models import (
    CashReading,
    LootKind,
    LootReading,
    SessionRecord,
    SessionSnapshot,
    SessionValuationSummary,
    TimerAlert,
    TimerPreset,
    XpReading,
)
from df_tracker.core.session_engine import SessionEngine
from df_tracker.core.timers import TimerManager
from df_tracker.core.valuation import ValuationEngine
from df_tracker.data.database import (
    LOOT_CSV_HEADERS,
    SESSION_CSV_HEADERS,
    Database,
)
from df_tracker.data.item_catalog import ItemCatalog
from df_tracker.data.market_client import DFProfilerMarketClient, HttpTransport
from df_tracker.data.price_fetcher import BackgroundPriceFetcher
from df_tracker.data.price_snapshot import (
    BackgroundSnapshotSync,
    DEFAULT_SNAPSHOT_URL_TEMPLATE,
)
from df_tracker.ui.calibrator import ScreenSnipOverlay, load_reference_game_snapshot
from df_tracker.ui.charts import ChartPoint
from df_tracker.ui.dashboard import BugReportDialog, DashboardWindow
from df_tracker.ui.onboarding import OnboardingWizardDialog
from df_tracker.ui.hotkeys import (
    DEFAULT_HOTKEYS,
    AlertAudioPlayer,
    RETIRED_DEFAULT_HOTKEYS,
    GlobalHotkeyManager,
    HotkeyBackend,
)
from df_tracker.ui.overlay import (
    DEFAULT_OVERLAY_ROW_VISIBILITY,
    MiniHudOverlay,
    OVERLAY_ROW_KEYS,
    format_countdown,
)
from df_tracker.ui.themes import (
    DEFAULT_DASHBOARD_OPACITY,
    DEFAULT_OVERLAY_OPACITY,
    DEFAULT_OVERLAY_SCALE,
    DEFAULT_THEME_ID,
    THEME_ORDER,
    ThemeManager,
    normalize_theme_id,
)
from df_tracker.ui.tray import TrayController, create_app_icon

OVERLAY_EDGE_MARGIN = 16
INNER_CITY_ABSENCE_STOP_SECONDS = 12.0


def _to_logical_rect(rect: WindowRect) -> QRect:
    """Convert Win32 physical pixels to Qt coordinates on a scaled display."""
    center_x, center_y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    for screen in QGuiApplication.screens():
        origin, ratio = screen.geometry().topLeft(), screen.devicePixelRatio()
        # Qt keeps each screen's origin in physical pixels and scales only its size.
        if (
            0 <= center_x - origin.x() < screen.geometry().width() * ratio
            and 0 <= center_y - origin.y() < screen.geometry().height() * ratio
        ):
            return QRect(
                origin.x() + round((rect.left - origin.x()) / ratio),
                origin.y() + round((rect.top - origin.y()) / ratio),
                round(rect.width / ratio),
                round(rect.height / ratio),
            )
    return QGuiApplication.primaryScreen().availableGeometry()


def default_data_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "data"
    return Path(__file__).resolve().parent.parent / "data"


def default_settings() -> dict[str, Any]:
    return {
        "theme_id": DEFAULT_THEME_ID,
        "overlay_opacity": DEFAULT_OVERLAY_OPACITY,
        "dashboard_opacity": DEFAULT_DASHBOARD_OPACITY,
        "overlay_scale": DEFAULT_OVERLAY_SCALE,
        "overlay_rows": dict(DEFAULT_OVERLAY_ROW_VISIBILITY),
        "overlay_locked": True,
        "overlay_pos": None,
        "overlay_minimized": False,
        "auto_hide_unfocused": False,
        "auto_session_inner_city": True,
        "trade_zone": "Outpost Zone",
        "live_market_lookup": True,
        "min_loot_take_value": 10_000,
        "price_snapshot_url": DEFAULT_SNAPSHOT_URL_TEMPLATE,
        "bug_report_endpoint": DEFAULT_BUG_REPORT_ENDPOINT,
        "onboarding_completed": False,
        "poll_interval_seconds": 1.0,
        "live_window_seconds": 60,
        "rolling_window_seconds": 300,
        "loot_search_key": "F",
        "save_crop_thumbnails": True,
        "outpost_mode": False,
        "capture_regions": {
            key: reg.to_dict() for key, reg in DEFAULT_CAPTURE_REGIONS.items()
        },
        "hotkeys": dict(DEFAULT_HOTKEYS),
        "timer_alerts_muted": False,
        "timer_warn_5m": True,
        "timer_warn_1m": True,
        "timer_warn_expired": True,
    }


class DFTrackerApp(QObject):
    _capture_event_signal = Signal(object)
    _capture_status_signal = Signal(str)
    _loot_status_signal = Signal(str, str)
    _capture_error_signal = Signal(str)
    _prices_refreshed_signal = Signal()
    _bug_report_finished_signal = Signal(bool, str)

    def __init__(
        self,
        *,
        db_path: Optional[Union[Path, str]] = None,
        crop_dir: Optional[Union[Path, str]] = None,
        enable_network: bool = True,
        auto_start_worker: bool = True,
        enable_tray: bool = True,
        window_helper: Optional[Win32WindowHelper] = None,
        hotkey_backend: Optional[HotkeyBackend] = None,
        clock: Callable[[], float] = time.time,
        beep_fn: Optional[Callable[[int, int], None]] = None,
        async_audio: bool = True,
        market_transport: Optional[HttpTransport] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._clock = clock
        self._enable_network = bool(enable_network)
        self._enable_tray = bool(enable_tray)
        self._shutting_down = False
        self._user_hid_overlay = False
        self._active_snipper: Optional[ScreenSnipOverlay] = None
        self._active_session_id: Optional[int] = None
        self._run_tag: str = ""
        self._history_tag_filter: str = ""
        self._last_sample_persisted_at: float = 0.0
        self._last_live_refresh_at: float = -1.0
        self._last_perf_update_at: float = -1.0
        self._in_inner_city: bool = False
        self._auto_stopped_for_outpost: bool = False
        self._confirmed_outpost: bool = False
        self._paused_for_inventory: bool = False
        self._xp_missing_since: Optional[float] = None
        self._last_detected_hwnd: Optional[int] = None
        self.perf_monitor = PerfMonitor()
        self.tracer = SpanTracer()
        self._last_trace_saved_at: float = 0.0
        if sys.platform == "win32":
            set_process_below_normal_priority()

        data_root = default_data_dir()
        resolved_db = db_path if db_path is not None else (data_root / "df_tracker.db")
        resolved_crops = (
            Path(crop_dir)
            if crop_dir is not None
            else (
                Path(resolved_db).parent / "crops"
                if resolved_db != ":memory:"
                else Path(tempfile.gettempdir()) / "df_tracker_crops"
            )
        )
        self._crop_dir = resolved_crops
        self._db_path = resolved_db
        self._trace_persist_path: Optional[Path] = (
            None
            if str(resolved_db) == ":memory:"
            else Path(resolved_db).parent / "last_slow_traces.json"
        )
        self._recent_errors: deque[str] = deque(maxlen=20)

        self.db = Database(resolved_db)
        self._settings = self._load_settings()

        self.catalog = ItemCatalog(db=self.db)
        self.market_client = DFProfilerMarketClient(
            db=self.db,
            trade_zone=str(self._settings["trade_zone"]),
            clock=self._clock,
        )
        self._price_fetcher: Optional[BackgroundPriceFetcher] = (
            None
            if not self._enable_network or str(resolved_db) == ":memory:"
            else BackgroundPriceFetcher(
                str(resolved_db),
                on_price=self._prices_refreshed_signal.emit,
                transport=market_transport,
                clock=self._clock,
                retry_after_seconds=self.market_client.ttl_seconds,
            )
        )
        snapshot_url = str(self._settings.get("price_snapshot_url") or "").strip()
        self._snapshot_sync: Optional[BackgroundSnapshotSync] = (
            None
            if not self._enable_network or str(resolved_db) == ":memory:" or not snapshot_url
            else BackgroundSnapshotSync(
                str(resolved_db),
                trade_zone_provider=lambda: str(self._settings.get("trade_zone") or "Outpost Zone"),
                on_updated=self._prices_refreshed_signal.emit,
                url_template=snapshot_url,
            )
        )
        self._onboarding_dialog: Optional[OnboardingWizardDialog] = None
        self._bug_report_dialog: Optional[BugReportDialog] = None
        self.session_engine = SessionEngine(
            rolling_window_seconds=float(self._settings["rolling_window_seconds"]),
            live_window_seconds=float(self._settings["live_window_seconds"]),
        )
        self.valuation_engine = ValuationEngine(
            catalog=self.catalog,
            price_lookup=self._lookup_market_price,
            db=self.db,
        )
        self.timer_manager = TimerManager(db=self.db, clock=self._clock)

        self.theme_manager = ThemeManager(
            theme_id=str(self._settings["theme_id"]),
            overlay_opacity=float(self._settings["overlay_opacity"]),
            dashboard_opacity=float(self._settings["dashboard_opacity"]),
            overlay_scale=float(self._settings["overlay_scale"]),
            parent=self,
        )
        self.audio_player = AlertAudioPlayer(
            muted=bool(self._settings["timer_alerts_muted"]),
            beep_fn=beep_fn,
            async_playback=async_audio,
        )

        self._window_helper: Optional[Win32WindowHelper] = window_helper
        if self._window_helper is None and sys.platform == "win32":
            try:
                self._window_helper = Win32WindowHelper()
            except Exception:
                self._window_helper = None

        self._ocr_engine: Optional[RapidOcrEngine] = (
            RapidOcrEngine(on_ocr_timing=self._record_ocr_timing, tracer=self.tracer)
            if self._window_helper is not None
            else None
        )
        self._grabber: Optional[ScreenGrabber] = (
            ScreenGrabber() if self._window_helper is not None else None
        )

        app_icon = create_app_icon()
        qt_app = QGuiApplication.instance()
        if isinstance(qt_app, QGuiApplication):
            qt_app.setWindowIcon(app_icon)
        self.overlay = MiniHudOverlay(
            theme=self.theme_manager.theme_id,
            opacity=self.theme_manager.overlay_opacity,
            scale=self.theme_manager.overlay_scale,
            locked=bool(self._settings["overlay_locked"]),
        )
        self.overlay.setWindowIcon(app_icon)
        self.overlay.set_visible_rows(self._settings["overlay_rows"])
        self.overlay.set_minimized(bool(self._settings["overlay_minimized"]))
        self._game_area: Optional[QRect] = None
        self._restore_overlay_position()
        if qt_app is not None and hasattr(qt_app, "screenRemoved"):
            qt_app.screenRemoved.connect(lambda _screen: self.ensure_windows_on_screen())

        self.dashboard = DashboardWindow(
            theme=self.theme_manager.theme_id,
            dashboard_opacity=self.theme_manager.dashboard_opacity,
            icon=app_icon,
        )
        self.dashboard.set_catalog_item_names(
            [item.name for item in self.catalog.all_items()]
        )
        self.dashboard.calibrator.set_regions(self._load_capture_regions())
        if self._ocr_engine is not None:
            self.dashboard.calibrator.set_ocr_engine(self._ocr_engine)
        self.dashboard.calibrator._snapshot_provider = self._capture_calibrator_snapshot
        self.dashboard.load_settings_state(self._settings)

        self.tray = TrayController(icon=app_icon, parent=self)
        self.tray.set_locked_state(self.overlay.is_locked)
        self.tray.set_minimized_state(self.overlay.is_minimized)
        self.tray.set_paused_state(False)
        if not self._enable_tray:
            self.dashboard.set_minimize_to_tray(False)

        self.hotkeys = GlobalHotkeyManager(
            backend=hotkey_backend,
            install_native_filter=(hotkey_backend is None),
            parent=self,
        )

        self._capture_worker: Optional[CaptureWorker] = None
        self._setup_capture_source()

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(1000)
        self._ui_timer.timeout.connect(self._on_second_tick)

        self._connect_signals()
        self._apply_hotkeys(self._settings["hotkeys"], persist=False)
        self._ensure_active_session()
        self.refresh_history()
        self._refresh_timers_ui()
        self._refresh_live_views()
        self._refresh_snapshot_status()
        if self._trace_persist_path is not None and self._trace_persist_path.exists():
            if self.tracer.load_spans_json(self._trace_persist_path) > 0:
                self._refresh_flame_chart()

        self.detect_game_window()
        self._follow_game_window()

        if auto_start_worker:
            self.start_background_services()

    def _load_settings(self) -> dict[str, Any]:
        merged = default_settings()
        persisted = self.db.list_settings()
        for key, value in persisted.items():
            if key in merged:
                if key == "overlay_rows" and isinstance(value, Mapping):
                    rows = dict(merged["overlay_rows"])
                    for rk in OVERLAY_ROW_KEYS:
                        if rk in value:
                            rows[rk] = bool(value[rk])
                    merged[key] = rows
                elif key == "hotkeys" and isinstance(value, Mapping):
                    hk = dict(merged["hotkeys"])
                    for ak, combo in value.items():
                        if RETIRED_DEFAULT_HOTKEYS.get(str(ak)) != str(combo):
                            hk[str(ak)] = str(combo)
                    merged[key] = hk
                else:
                    merged[key] = value
        merged["theme_id"] = normalize_theme_id(str(merged["theme_id"]))
        try:
            virtual_key_code(str(merged["loot_search_key"]))
        except ValueError:
            merged["loot_search_key"] = "F"
        return merged

    def _save_setting(self, key: str, value: Any) -> None:
        self._settings[key] = value
        self.db.set_setting(key, value, timestamp=self._clock())

    def _load_capture_regions(self) -> dict[str, NormalizedRegion]:
        raw = self._settings.get("capture_regions")
        regions = dict(DEFAULT_CAPTURE_REGIONS)
        if isinstance(raw, Mapping):
            for key, entry in raw.items():
                if isinstance(entry, Mapping):
                    try:
                        regions[str(key)] = NormalizedRegion.from_dict(entry).clamped()
                    except (KeyError, TypeError, ValueError):
                        continue
        return regions

    def _lookup_market_price(self, item_name: str) -> Optional[int]:
        zone = str(self._settings.get("trade_zone") or "Outpost Zone")
        # Called on the Qt thread: answer from cache now and let the fetcher fill gaps.
        record = self.market_client.lookup_price(
            item_name, trade_zone=zone, allow_network=False
        )
        is_stale = (
            record is None
            or self._clock() - record.updated_at > self.market_client.ttl_seconds
        )
        if (
            is_stale
            and self._price_fetcher is not None
            and bool(self._settings.get("live_market_lookup", True))
        ):
            # Only request canonical Market or Catalog names, never raw unmatched OCR strings.
            if record is not None:
                self._price_fetcher.request(record.item_name, zone)
            elif self.catalog.get_item(item_name) is not None:
                self._price_fetcher.request(item_name, zone)
        return record.market_price if record is not None else None

    def _setup_capture_source(self) -> None:
        if self._window_helper is not None and self._grabber is not None:
            self._capture_worker = CaptureWorker(
                window_helper=self._window_helper,
                grabber=self._grabber,
                ocr_engine=self._ocr_engine,
                regions=self._load_capture_regions(),
                poll_interval_seconds=float(self._settings["poll_interval_seconds"]),
                loot_key=str(self._settings["loot_search_key"]),
                require_foreground=True,
                outpost_mode=bool(self._settings["outpost_mode"]),
                save_crop_thumbnails=bool(self._settings["save_crop_thumbnails"]),
                crop_dir=self._crop_dir,
                on_event=self._capture_event_signal.emit,
                on_status_change=self._capture_status_signal.emit,
                on_loot_status=self._loot_status_signal.emit,
                on_error=lambda exc: self._capture_error_signal.emit(str(exc)),
                clock=self._clock,
            )

    def _connect_signals(self) -> None:
        self._capture_event_signal.connect(self.handle_capture_event)
        self._capture_status_signal.connect(self._on_capture_status)
        self._loot_status_signal.connect(self._on_loot_status)
        self._capture_error_signal.connect(
            lambda msg: self.dashboard.append_ocr_debug(f"[ERROR] {msg}")
        )
        self._prices_refreshed_signal.connect(self._on_prices_refreshed)

        self.theme_manager.overlay_style_changed.connect(self._apply_overlay_style)
        self.theme_manager.dashboard_style_changed.connect(self._apply_dashboard_style)

        self.overlay.position_changed.connect(
            lambda x, y: self._save_setting("overlay_pos", [int(x), int(y)])
        )
        self.overlay.lock_changed.connect(self._on_overlay_lock_changed)
        self.overlay.minimized_changed.connect(self._on_overlay_minimized_changed)
        self.overlay.pause_toggle_requested.connect(self.toggle_pause)
        self.overlay.resized.connect(self._auto_place_overlay)

        d = self.dashboard
        d.start_run_requested.connect(self.start_new_session)
        d.pause_toggle_requested.connect(self.toggle_pause)
        d.reset_run_requested.connect(self.reset_current_session)
        d.save_run_requested.connect(self.save_current_session)
        d.boost_multiplier_changed.connect(self._on_boost_changed)
        d.run_tag_changed.connect(self._on_run_tag_changed)

        d.loot_correction_requested.connect(self.apply_loot_correction)
        d.refresh_market_prices_requested.connect(self.refresh_market_prices)
        d.market_item_selected.connect(self._on_market_item_selected)
        d.manual_loot_snapshot_requested.connect(self.trigger_manual_loot_snapshot)
        d.loot_pass_requested.connect(self.mark_last_loot_pass)
        d.loot_fail_requested.connect(self.mark_last_loot_fail)
        d.tutorial_requested.connect(self.open_onboarding_wizard)
        d.log_lag_spike_requested.connect(self.log_lag_spike)
        d.refresh_trace_requested.connect(self._refresh_flame_chart)
        d.export_trace_requested.connect(self.export_performance_trace)
        d.export_bug_report_requested.connect(self._prompt_export_bug_report)
        d.send_bug_report_dialog_requested.connect(self.open_send_bug_report_dialog)
        d.open_bug_issue_requested.connect(self.open_bug_report_issue)
        self._bug_report_finished_signal.connect(self._on_bug_report_finished)

        d.preset_timer_requested.connect(self.start_preset_timer)
        d.custom_timer_requested.connect(self.add_custom_timer)
        d.timer_reset_requested.connect(self.reset_timer)
        d.timer_remove_requested.connect(self.remove_timer)
        d.timer_mute_changed.connect(self.set_timer_muted)
        d.timer_thresholds_changed.connect(self._on_timer_thresholds_changed)
        d.test_audio_requested.connect(lambda: self.audio_player.play_alert("test"))

        d.history_tag_filter_changed.connect(self._on_history_tag_filter_changed)
        d.history_session_selected.connect(self._on_history_session_selected)
        d.history_refresh_requested.connect(self.refresh_history)
        d.export_sessions_csv_requested.connect(self._prompt_export_sessions_csv)
        d.export_loot_csv_requested.connect(self._prompt_export_loot_csv)
        d.delete_session_requested.connect(self.delete_saved_session)

        d.detect_window_requested.connect(self.detect_game_window)
        d.borderless_requested.connect(self.enable_borderless_window)
        d.restore_borderless_requested.connect(self.restore_borderless_window)
        d.outpost_mode_changed.connect(self._on_outpost_mode_changed)
        d.regions_changed.connect(self._on_regions_changed)

        d.theme_selected.connect(self.set_theme)
        d.overlay_opacity_changed.connect(self.set_overlay_opacity)
        d.dashboard_opacity_changed.connect(self.set_dashboard_opacity)
        d.overlay_scale_changed.connect(self.set_overlay_scale)
        d.overlay_row_toggled.connect(self.set_overlay_row_visible)
        d.overlay_lock_toggled.connect(self.set_overlay_locked)
        d.auto_hide_changed.connect(self.set_auto_hide_unfocused)
        d.auto_session_changed.connect(self.set_auto_session_inner_city)
        d.trade_zone_changed.connect(self.set_trade_zone)
        d.sync_price_snapshot_requested.connect(self.sync_price_snapshot_now)
        d.live_market_lookup_changed.connect(self.set_live_market_lookup)
        d.min_loot_take_value_changed.connect(self.set_min_loot_take_value)
        d.poll_interval_changed.connect(self.set_poll_interval)
        d.live_window_changed.connect(self.set_live_window_seconds)
        d.rolling_window_changed.connect(self.set_rolling_window_seconds)
        d.loot_key_changed.connect(self.set_loot_search_key)
        d.save_crops_changed.connect(self.set_save_crop_thumbnails)
        d.hotkeys_applied.connect(lambda bindings: self._apply_hotkeys(bindings, persist=True))
        d.calibrator.snip_requested.connect(self.launch_screen_snipper)

        d.minimized_to_tray.connect(
            lambda: self.tray.show_notification(
                "DF Companion Minimized",
                "Still tracking in the system tray. Double-click tray icon or press Alt+Shift+D to restore.",
            )
        )

        self.tray.toggle_dashboard_requested.connect(self.toggle_dashboard_visibility)
        self.tray.toggle_overlay_requested.connect(self.toggle_overlay_visibility)
        self.tray.minimize_overlay_requested.connect(self.toggle_overlay_minimized)
        self.tray.toggle_pause_requested.connect(self.toggle_pause)
        self.tray.toggle_lock_requested.connect(self.toggle_overlay_lock)
        self.tray.manual_loot_requested.connect(self.trigger_manual_loot_snapshot)
        self.tray.quit_requested.connect(self.request_quit)

        self.hotkeys.hotkey_triggered.connect(self.handle_hotkey_action)

    def _restore_overlay_position(self) -> None:
        self.overlay.adjustSize()
        saved = self._settings.get("overlay_pos")
        try:
            spot = QPoint(int(saved[0]), int(saved[1]))
        except (TypeError, ValueError, IndexError):
            spot = None
        if spot is not None:
            center = spot + self.overlay.rect().center()
            if QGuiApplication.screenAt(center) is not None:
                self.overlay.move(spot)
                return
        self._settings["overlay_pos"] = None
        self._auto_place_overlay()

    def _auto_place_overlay(self) -> None:
        if self._settings["overlay_pos"] is not None:
            return
        area = self._game_area or QGuiApplication.primaryScreen().availableGeometry()
        # Bottom right is the one corner DF1 leaves empty, and it is clear of every OCR region.
        self.overlay.move(
            area.x() + area.width() - self.overlay.width() - OVERLAY_EDGE_MARGIN,
            area.y() + area.height() - self.overlay.height() - OVERLAY_EDGE_MARGIN,
        )

    def _follow_game_window(self) -> None:
        if self._settings["overlay_pos"] is not None or self._window_helper is None:
            return
        info = self._window_helper.find_game_window()
        if info is not None:
            self._game_area = _to_logical_rect(info.client_rect)
            self._auto_place_overlay()

    def _on_overlay_minimized_changed(self, minimized: bool) -> None:
        self._save_setting("overlay_minimized", bool(minimized))
        self.tray.set_minimized_state(bool(minimized))

    def toggle_overlay_minimized(self) -> None:
        self.overlay.set_minimized(not self.overlay.is_minimized)

    def _apply_overlay_style(self, theme_id: str, opacity: float, scale: float) -> None:
        self.overlay.set_theme(theme_id)
        self.overlay.set_overlay_opacity(opacity)
        self.overlay.set_scale(scale)

    def _apply_dashboard_style(self, theme_id: str, opacity: float) -> None:
        self.dashboard.set_theme(theme_id)
        self.dashboard.set_dashboard_opacity(opacity)
        self._refresh_loot_views()

    def _on_overlay_lock_changed(self, locked: bool) -> None:
        self._save_setting("overlay_locked", bool(locked))
        self.dashboard.set_overlay_lock_display(bool(locked))
        self.tray.set_locked_state(bool(locked))

    def set_theme(self, theme_id: str) -> None:
        palette = self.theme_manager.set_theme(theme_id)
        self._save_setting("theme_id", palette.id)

    def set_overlay_opacity(self, opacity: float) -> None:
        clamped = self.theme_manager.set_overlay_opacity(opacity)
        self._save_setting("overlay_opacity", clamped)

    def set_dashboard_opacity(self, opacity: float) -> None:
        clamped = self.theme_manager.set_dashboard_opacity(opacity)
        self._save_setting("dashboard_opacity", clamped)

    def set_overlay_scale(self, scale: float) -> None:
        clamped = self.theme_manager.set_overlay_scale(scale)
        self._save_setting("overlay_scale", clamped)

    def set_overlay_row_visible(self, row_key: str, visible: bool) -> None:
        if row_key not in OVERLAY_ROW_KEYS:
            return
        flag = bool(visible)
        self.overlay.set_row_visible(row_key, flag)
        if row_key == "base_xp_rate":
            self.dashboard.set_base_xp_visible(flag)
        rows = dict(self._settings["overlay_rows"])
        rows[row_key] = flag
        self._save_setting("overlay_rows", rows)

    def set_overlay_locked(self, locked: bool) -> None:
        if self.overlay.is_locked != bool(locked):
            self.overlay.set_locked(bool(locked))
        else:
            self._save_setting("overlay_locked", bool(locked))

    def set_auto_hide_unfocused(self, enabled: bool) -> None:
        self._save_setting("auto_hide_unfocused", bool(enabled))
        if not enabled and not self._user_hid_overlay:
            self.overlay.show()

    def set_auto_session_inner_city(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._save_setting("auto_session_inner_city", flag)
        if not flag:
            self._xp_missing_since = None
            self._auto_stopped_for_outpost = False

    def _handle_inner_city_transition(self, event: CaptureEvent, ts: float) -> None:
        if (
            not bool(self._settings.get("auto_session_inner_city", True))
            or bool(self._settings.get("outpost_mode", False))
            or event.source != "capture"
        ):
            return
        if event.outpost is not None:
            self._in_inner_city = False
            self._confirmed_outpost = True
            self._auto_stopped_for_outpost = True
            self._paused_for_inventory = False
            self._xp_missing_since = None
            self.session_engine.pause(ts)
            if self._active_session_id is not None and self._has_run_data():
                self._write_active_session(self._active_session_id, ts)
                self.refresh_history()
            self.overlay.set_status("paused", "OUTPOST (STOPPED)")
            self.dashboard.set_status("paused", "OUTPOST (STOPPED)")
            self.tray.set_paused_state(True)
            self.dashboard.set_paused_state(True)
            return

        if event.xp is not None:
            self._xp_missing_since = None
            if self._confirmed_outpost:
                self._confirmed_outpost = False
                self._auto_stopped_for_outpost = False
                self._paused_for_inventory = False
                self._in_inner_city = True
                if self._has_run_data():
                    self.start_new_session()
                elif self.session_engine.is_paused:
                    self.session_engine.resume(ts)
                    self._show_running_state()
            elif self._paused_for_inventory:
                self._paused_for_inventory = False
                self._in_inner_city = True
                if self.session_engine.is_paused:
                    self.session_engine.resume(ts)
                    self._show_running_state()
            else:
                self._in_inner_city = True
        elif self._in_inner_city:
            if self._xp_missing_since is None:
                self._xp_missing_since = ts
            elif (ts - self._xp_missing_since) >= INNER_CITY_ABSENCE_STOP_SECONDS:
                self._in_inner_city = False
                self._paused_for_inventory = True
                self._xp_missing_since = None
                self.session_engine.pause(ts)
                self.overlay.set_status("paused", "PAUSED (INVENTORY)")
                self.dashboard.set_status("paused", "PAUSED (INVENTORY)")
                self.tray.set_paused_state(True)
                self.dashboard.set_paused_state(True)

    def set_trade_zone(self, zone: str) -> None:
        cleaned = str(zone or "Outpost Zone").strip() or "Outpost Zone"
        self._save_setting("trade_zone", cleaned)
        self.valuation_engine.recalculate_all()
        self._refresh_loot_views()
        self._refresh_live_views()
        self._refresh_snapshot_status()

    def _refresh_snapshot_status(self) -> None:
        zone = str(self._settings.get("trade_zone") or "Outpost Zone")
        count, last_updated = self.db.get_price_cache_summary(zone)
        self.dashboard.set_snapshot_status(count, last_updated, zone, syncing=False)
        self._refresh_market_browser()

    def _refresh_market_browser(self) -> None:
        zone = str(self._settings.get("trade_zone") or "Outpost Zone")
        cached = self.db.list_price_cache(zone)
        min_by_name = {
            rec.item_name.lower(): (
                rec.item_name,
                int(rec.min_price if rec.min_price is not None else rec.market_price),
            )
            for rec in cached
        }
        history_items = self.db.list_price_history_items(zone)
        names_seen: dict[str, str] = {k: v[0] for k, v in min_by_name.items()}
        for hname in history_items:
            names_seen.setdefault(hname.lower(), hname)

        rows: list[tuple[str, int, str]] = []
        for low_key, display_name in names_seen.items():
            min_price = min_by_name.get(low_key, (display_name, 0))[1]
            item = self.catalog.get_item(display_name)
            cat = item.category if item is not None else ""
            rows.append((display_name, min_price, cat))
        rows.sort(key=lambda r: r[0].lower())

        distinct_items, total_points = self.db.get_price_history_summary(zone)
        self.catalog.register_market_names([r[0] for r in rows])
        self.dashboard.set_market_items(
            rows,
            distinct_history_items=distinct_items,
            total_points=total_points,
        )
        # Merge catalog + market names so seasonal/event items (e.g. Christmas Gift 2016)
        # appear in the Loot Log Fix dropdown even if absent from df_items.json.
        dropdown_by_key: dict[str, str] = {}
        for item in self.catalog.all_items():
            dropdown_by_key[item.name.lower()] = item.name
        for m_name, _m_min, _m_cat in rows:
            lk = m_name.lower()
            prev = dropdown_by_key.get(lk)
            if prev is None or (prev.isupper() and not m_name.isupper()):
                dropdown_by_key[lk] = m_name
        self.dashboard.set_catalog_item_names(sorted(dropdown_by_key.values()))
        selected = getattr(self.dashboard, "_market_selected_item", "")
        if selected:
            self._on_market_item_selected(
                selected,
                getattr(self.dashboard, "_market_range_key", "all"),
            )

    def _on_market_item_selected(self, item_name: str, range_key: str) -> None:
        zone = str(self._settings.get("trade_zone") or "Outpost Zone")
        now = self._clock()
        range_windows = {
            "24h": 86400.0,
            "7d": 7 * 86400.0,
            "30d": 30 * 86400.0,
        }
        window = range_windows.get(range_key)
        since = (now - window) if window is not None else None
        points = self.db.get_price_history(item_name, trade_zone=zone, since=since)
        match = self.catalog.match(item_name)
        scrap_value = match.item.scrap_value if match is not None else 0
        category = match.item.category if match is not None else ""
        self.dashboard.update_market_price_history(
            item_name,
            points,
            scrap_value=scrap_value,
            category=category,
            range_key=range_key,
        )

    def sync_price_snapshot_now(self) -> None:
        zone = str(self._settings.get("trade_zone") or "Outpost Zone")
        if self._snapshot_sync is not None:
            count, last_updated = self.db.get_price_cache_summary(zone)
            self.dashboard.set_snapshot_status(count, last_updated, zone, syncing=True)
            self._snapshot_sync.trigger_now(force=True)
        else:
            self._refresh_snapshot_status()

    def set_live_market_lookup(self, enabled: bool) -> None:
        self._save_setting("live_market_lookup", bool(enabled))

    def set_min_loot_take_value(self, value: int) -> None:
        clamped = max(0, int(value))
        self._save_setting("min_loot_take_value", clamped)
        entries = self.valuation_engine.entries_view
        if entries:
            self.overlay.set_current_loot(entries[-1], min_take_value=clamped)

    def mark_last_loot_discarded(self) -> None:
        entries = self.valuation_engine.entries_view
        if not entries:
            return
        updated = self.valuation_engine.mark_entry_discarded(len(entries) - 1, True)
        if updated is not None:
            self.overlay.set_current_loot(
                updated,
                min_take_value=int(self._settings.get("min_loot_take_value", 10_000)),
            )
            self._on_loot_status("removed", f"DISCARDED: {updated.item_name}")
            self._refresh_loot_views()
            self._refresh_live_views()

    def set_poll_interval(self, seconds: float) -> None:
        clamped = max(0.25, min(5.0, float(seconds)))
        self._save_setting("poll_interval_seconds", clamped)
        if self._capture_worker is not None:
            self._capture_worker.set_poll_interval(clamped)

    def set_live_window_seconds(self, seconds: int) -> None:
        clamped = max(10, min(300, int(seconds)))
        self._save_setting("live_window_seconds", clamped)
        self.session_engine.set_live_window_seconds(float(clamped))
        self._refresh_live_views()

    def set_rolling_window_seconds(self, seconds: int) -> None:
        clamped = max(60, min(1800, int(seconds)))
        self._save_setting("rolling_window_seconds", clamped)
        self.session_engine.set_rolling_window_seconds(float(clamped))
        self._refresh_live_views()

    def set_loot_search_key(self, key: str) -> None:
        cleaned = str(key or "F").strip().upper() or "F"
        try:
            virtual_key_code(cleaned)
        except ValueError:
            self.dashboard.loot_key_input.setText(
                str(self._settings["loot_search_key"])
            )
            return
        self._save_setting("loot_search_key", cleaned)
        if self._capture_worker is not None:
            self._capture_worker.set_loot_key(cleaned)

    def set_save_crop_thumbnails(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._save_setting("save_crop_thumbnails", flag)
        if self._capture_worker is not None:
            self._capture_worker.set_save_crop_thumbnails(flag, self._crop_dir)

    def _on_outpost_mode_changed(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._save_setting("outpost_mode", flag)
        if self._capture_worker is not None:
            self._capture_worker.set_outpost_mode(flag)

    def _on_regions_changed(self, regions: Mapping[str, NormalizedRegion]) -> None:
        merged = self._load_capture_regions()
        for key, reg in regions.items():
            merged[str(key)] = reg.clamped()
        self._save_setting(
            "capture_regions", {key: reg.to_dict() for key, reg in merged.items()}
        )
        if self._capture_worker is not None:
            self._capture_worker.set_regions(merged)

    def _apply_hotkeys(self, bindings: Mapping[str, str], *, persist: bool) -> None:
        clean = {str(k): str(v).strip() for k, v in bindings.items()}
        if persist:
            self._save_setting("hotkeys", clean)
        self.hotkeys.register_bindings(clean)
        self.dashboard.set_hotkey_status(self.hotkeys.failed_actions)
        self.overlay.set_hotkeys(clean)

    def _ensure_active_session(self) -> int:
        if self._active_session_id is not None:
            return self._active_session_id
        now = float(self._clock())
        self.session_engine.start(now)
        self.perf_monitor.clear_history()
        self.tracer.clear()
        self.valuation_engine.clear()
        rec = self.db.create_session(
            self.session_engine.to_session_record(ended_at=None, tag=self._run_tag)
        )
        assert rec.id is not None
        self._active_session_id = rec.id
        self.valuation_engine.set_session_id(rec.id)
        self._last_sample_persisted_at = 0.0
        return rec.id

    def _has_run_data(self) -> bool:
        snap = self.session_engine.snapshot(float(self._clock()))
        return (
            snap.level is not None
            or snap.current_cash is not None
            or bool(self.valuation_engine.entries)
        )

    def _write_active_session(self, session_id: int, now: float) -> None:
        val = self.valuation_engine.summary()
        self.db.update_session(
            replace(
                self.session_engine.to_session_record(
                    ended_at=now, tag=self._run_tag, session_id=session_id
                ),
                loot_scrap_total=val.scrap_total,
                loot_market_total=val.market_sell_total,
            )
        )

    def _close_active_session(self) -> None:
        sid = self._active_session_id
        if sid is None:
            return
        if self._has_run_data():
            self._write_active_session(sid, float(self._clock()))
        else:
            self.db.delete_session(sid)
        self._active_session_id = None

    def start_new_session(self) -> int:
        self._close_active_session()
        now = float(self._clock())
        self.session_engine.start(now)
        self.perf_monitor.clear_history()
        self.tracer.clear()
        self.valuation_engine.clear()
        self.dashboard.clear_live_chart()
        rec = self.db.create_session(
            self.session_engine.to_session_record(ended_at=None, tag=self._run_tag)
        )
        assert rec.id is not None
        self._active_session_id = rec.id
        self.valuation_engine.set_session_id(rec.id)
        self._last_sample_persisted_at = 0.0
        self._auto_stopped_for_outpost = False
        self._confirmed_outpost = False
        self._paused_for_inventory = False
        self._xp_missing_since = None
        self._show_running_state()
        self._refresh_loot_views()
        self._refresh_live_views()
        self.refresh_history()
        return rec.id

    def _show_running_state(self) -> None:
        if self._capture_worker is not None:
            status = text = self._capture_worker.status
        else:
            status = text = "Waiting for Dead Frontier"
        self.overlay.set_status(status, text)
        self.dashboard.set_status(status, text)
        self.tray.set_paused_state(False)
        self.dashboard.set_paused_state(False)

    def reset_current_session(self) -> None:
        self.start_new_session()

    def toggle_pause(self) -> bool:
        now = float(self._clock())
        snap = self.session_engine.snapshot(now)
        if snap.is_paused:
            self.session_engine.resume(now)
            paused = False
            self._show_running_state()
        else:
            self.session_engine.pause(now)
            paused = True
            self.overlay.set_status("paused", "PAUSED")
            self.dashboard.set_status("paused", "PAUSED")
            self.tray.set_paused_state(True)
            self.dashboard.set_paused_state(True)
        self._refresh_live_views()
        return paused

    def _on_boost_changed(self, multiplier: float) -> None:
        if multiplier > 0:
            self.session_engine.set_boost_multiplier(multiplier)
            self._refresh_live_views()

    def _on_run_tag_changed(self, tag: str) -> None:
        self._run_tag = str(tag).strip()

    def _combined_valuation(self, snapshot: SessionSnapshot) -> SessionValuationSummary:
        val = self.valuation_engine.summary()
        cash_total = max(snapshot.cash_gained, val.cash_total)
        return SessionValuationSummary(
            cash_total=cash_total,
            scrap_total=val.scrap_total,
            market_sell_total=val.market_sell_total,
            best_loot_total=val.best_loot_total,
            best_combined_total=cash_total + val.best_loot_total,
            item_count=val.item_count,
            cash_drop_count=val.cash_drop_count,
            unknown_count=val.unknown_count,
        )

    def _refresh_live_views(self) -> None:
        now = float(self._clock())
        snap = self.session_engine.snapshot(now)
        combined = self._combined_valuation(snap)
        self.dashboard.update_live_snapshot(snap, valuation=combined)
        self.overlay.update_snapshot(snap, valuation=combined)
        self._last_live_refresh_at = now

    def _refresh_loot_views(self) -> None:
        self.dashboard.update_loot_entries(
            self.valuation_engine.entries_view,
            self.valuation_engine.summary(),
            revision=self.valuation_engine.revision,
        )

    def handle_capture_event(self, event: CaptureEvent) -> None:
        if self._shutting_down:
            return
        _t_ui0 = time.perf_counter()
        sid = self._ensure_active_session()
        ts = float(event.timestamp)
        self._handle_inner_city_transition(event, ts)
        sid = self._ensure_active_session()
        boost_before = self.session_engine.boost_multiplier

        if event.outpost is not None:
            self.session_engine.ingest_outpost_sidebar(event.outpost, timestamp=ts)
        else:
            if event.xp is not None:
                self.session_engine.ingest_xp(event.xp, timestamp=ts)
            if event.cash is not None:
                self.session_engine.ingest_cash(event.cash, timestamp=ts)
            # A "boost" text entry means the region was polled this frame, even if nothing parsed.
            if "boost" in event.raw_texts:
                self.session_engine.observe_boost(
                    event.exp_boost.boost_multiplier
                    if event.exp_boost is not None
                    else None
                )

        boost_now = self.session_engine.boost_multiplier
        if boost_now != boost_before:
            self.dashboard.set_boost_multiplier_display(boost_now)

        if event.loot_decision == "discarded":
            self.mark_last_loot_discarded()
            return
        if event.loot_decision == "taken":
            return

        if event.loot is not None:
            min_take = int(self._settings.get("min_loot_take_value", 10_000))
            if not self.session_engine.is_paused:
                entry = self.valuation_engine.add_loot_reading(
                    event.loot,
                    timestamp=ts,
                    crop_path=event.loot_crop_path,
                )
                self.session_engine.record_loot(
                    scrap_value=entry.scrap_value,
                    market_value=entry.market_value,
                    timestamp=ts,
                )
                self.overlay.set_current_loot(entry, min_take_value=min_take)
                self._refresh_loot_views()
            else:
                preview_entry = self.valuation_engine.valuate_reading(
                    event.loot,
                    timestamp=ts,
                    crop_path=event.loot_crop_path,
                )
                self.overlay.set_current_loot(preview_entry, min_take_value=min_take)

        if event.raw_texts:
            parts = [f"{k}: {v.splitlines()[0]}" for k, v in event.raw_texts.items() if v]
            if parts:
                self.dashboard.append_ocr_debug(
                    f"[{event.source}] " + " | ".join(parts)
                )

        if event.outpost_under_attack:
            self.dashboard.append_ocr_debug("[ALERT] OUTPOST IS UNDER ATTACK!")

        display_ts = max(ts, self._last_live_refresh_at)
        snap = self.session_engine.snapshot(display_ts)
        combined = self._combined_valuation(snap)
        total_money_hr = (
            combined.best_combined_total * 3600.0 / snap.active_seconds
            if snap.active_seconds > 0.0
            else 0.0
        )

        self.dashboard.update_live_snapshot(snap, valuation=combined)
        self.overlay.update_snapshot(snap, valuation=combined)
        self._last_live_refresh_at = display_ts
        self.dashboard.append_live_chart_point(
            ChartPoint(
                elapsed_seconds=snap.active_seconds,
                xp_per_hour=snap.session_xp_per_hour,
                cash_per_hour=total_money_hr,
                timestamp=display_ts,
            )
        )

        if display_ts - self._last_sample_persisted_at >= 5.0:
            val = self.valuation_engine.summary()
            sample_rec = self.session_engine.to_sample_record(
                sid, timestamp=display_ts, snapshot=snap
            )
            session_rec = replace(
                self.session_engine.to_session_record(
                    ended_at=display_ts, tag=self._run_tag, session_id=sid, snapshot=snap
                ),
                session_cash_per_hour=total_money_hr,
                loot_scrap_total=val.scrap_total,
                loot_market_total=val.market_sell_total,
            )
            self.db.save_sample_and_session(sample_rec, session_rec)
            self._last_sample_persisted_at = display_ts

        ui_ms = (time.perf_counter() - _t_ui0) * 1000.0
        if self.perf_monitor.record_ui_ms(
            ui_ms,
            elapsed_seconds=snap.active_seconds,
            memory_mb=get_process_memory_mb(),
        ):
            self.dashboard.append_ocr_debug(
                f"[PERF] Slow UI tick: {ui_ms:.1f} ms"
            )

    def _record_ocr_timing(self, ms: float) -> None:
        now = float(self._clock())
        elapsed = self.session_engine._active_seconds_at(now)
        self.perf_monitor.record_ocr_ms(
            ms,
            elapsed_seconds=elapsed,
            memory_mb=get_process_memory_mb(),
            timestamp=now,
        )
        if ms >= 500.0 and (now - self._last_trace_saved_at) >= 30.0:
            self._persist_slow_traces()
            self._last_trace_saved_at = now

    def _persist_slow_traces(self) -> None:
        if self._trace_persist_path is not None and self.tracer.recent_spans(1):
            try:
                self.tracer.save_slowest_traces_json(
                    self._trace_persist_path, max_traces=10
                )
            except Exception:
                pass

    def apply_loot_correction(
        self,
        entry_index: int,
        canonical_name: str,
        quantity: int = 1,
        learn_alias: bool = True,
    ) -> None:
        self.valuation_engine.correct_entry(
            entry_index,
            canonical_name,
            learn_alias=learn_alias,
            quantity=quantity,
            timestamp=self._clock(),
        )
        self._refresh_loot_views()
        self._refresh_live_views()

    def refresh_market_prices(self) -> None:
        if not self._enable_network or not bool(self._settings.get("live_market_lookup", True)):
            self.valuation_engine.recalculate_all()
            self._refresh_loot_views()
            self._refresh_live_views()
            return

        unique_items = sorted(
            {
                entry.item_name
                for entry in self.valuation_engine.entries
                if entry.kind != LootKind.CASH.value and entry.item_name
            }
        )
        if not unique_items:
            return

        zone = str(self._settings.get("trade_zone") or "Outpost Zone")

        if self._price_fetcher is not None:
            for name in unique_items:
                self._price_fetcher.request(name, zone, force=True)

    def _on_prices_refreshed(self) -> None:
        if self._shutting_down:
            return
        self.valuation_engine.recalculate_all()
        self._refresh_loot_views()
        self._refresh_live_views()
        self._refresh_snapshot_status()

    def _on_loot_status(self, state: str, message: str) -> None:
        if self._shutting_down:
            return
        self.overlay.set_loot_feedback(state, message)
        self.dashboard.set_loot_feedback(state, message)

    def mark_last_loot_pass(self) -> Optional[str]:
        entries = self.valuation_engine.entries_view
        if not entries:
            self._on_loot_status("missed", "No loot to verify")
            return None
        updated = self.valuation_engine.mark_entry_verified(len(entries) - 1)
        if updated is None:
            return None
        self._refresh_loot_views()
        self._refresh_live_views()
        msg = f"[OK] {updated.item_name} x{updated.quantity}"
        self._on_loot_status("verified", msg)
        return msg

    def mark_last_loot_fail(self) -> Optional[str]:
        entries = self.valuation_engine.entries_view
        if not entries:
            self._on_loot_status("missed", "No loot to remove")
            return None
        removed = self.valuation_engine.remove_entry(len(entries) - 1)
        if removed is None:
            return None
        self._refresh_loot_views()
        self._refresh_live_views()
        msg = f"Removed: {removed.item_name}"
        self._on_loot_status("removed", msg)
        return msg

    def open_onboarding_wizard(self) -> OnboardingWizardDialog:
        if self._onboarding_dialog is not None:
            self._onboarding_dialog.close()
        detected = (
            self._window_helper.find_game_window() is not None
            if self._window_helper is not None
            else False
        )
        dialog = OnboardingWizardDialog(
            theme=self.theme_manager.theme_id,
            hotkeys=self._settings.get("hotkeys"),
            window_detected=detected,
            parent=self.dashboard,
        )
        dialog.calibrate_requested.connect(lambda: self.launch_screen_snipper("all"))
        dialog.customize_overlay_requested.connect(
            self.dashboard.highlight_overlay_settings
        )
        dialog.finished.connect(
            lambda _code: self._save_setting("onboarding_completed", True)
        )
        self._onboarding_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def trigger_manual_loot_snapshot(self) -> None:
        if self._capture_worker is not None:
            self._capture_worker.trigger_loot_snapshot()

    def start_preset_timer(self, preset_key: str) -> None:
        self.timer_manager.start_preset(TimerPreset(preset_key))
        self._refresh_timers_ui()

    def add_custom_timer(
        self, name: str, duration_seconds: float, category: str = "custom"
    ) -> None:
        self.timer_manager.add_custom_timer(
            name, duration_seconds, category=category
        )
        self._refresh_timers_ui()

    def reset_timer(self, timer_id: int) -> None:
        self.timer_manager.reset_timer(timer_id)
        self._refresh_timers_ui()

    def remove_timer(self, timer_id: int) -> None:
        self.timer_manager.remove_timer(timer_id)
        self._refresh_timers_ui()

    def set_timer_muted(self, muted: bool) -> None:
        self.audio_player.set_muted(bool(muted))
        self._save_setting("timer_alerts_muted", bool(muted))

    def _on_timer_thresholds_changed(self, flags: Mapping[str, bool]) -> None:
        self._save_setting("timer_warn_5m", bool(flags.get("5m", True)))
        self._save_setting("timer_warn_1m", bool(flags.get("1m", True)))
        self._save_setting("timer_warn_expired", bool(flags.get("expired", True)))

    def _threshold_enabled(self, label: str) -> bool:
        mapping = {
            "5m": "timer_warn_5m",
            "1m": "timer_warn_1m",
            "expired": "timer_warn_expired",
        }
        key = mapping.get(label)
        return bool(self._settings.get(key, True)) if key else True

    def tick_timers(self) -> list[TimerAlert]:
        now = float(self._clock())
        alerts = self.timer_manager.tick(now=now)
        for alert in alerts:
            if not self._threshold_enabled(alert.label):
                continue
            self.audio_player.play_alert(alert.label)
            banner_msg = (
                f"ALERT: {alert.timer_name} EXPIRED!"
                if alert.label == "expired"
                else f"WARNING: {alert.timer_name} ({alert.label} remaining — {format_countdown(alert.remaining_seconds)})"
            )
            self.dashboard.show_timer_alert_banner(banner_msg)
            self.tray.show_notification("DF Companion Timer", banner_msg)
        self._refresh_timers_ui()
        return alerts

    def _refresh_timers_ui(self) -> None:
        now = float(self._clock())
        states = self.timer_manager.get_active_states(now=now)
        self.dashboard.update_timers(states)
        self.overlay.update_timer(states[0] if states else None)

    def save_current_session(self) -> Optional[SessionRecord]:
        sid = self._ensure_active_session()
        now = float(self._clock())
        self._write_active_session(sid, now)
        self.db.add_sample(self.session_engine.to_sample_record(sid, timestamp=now))
        self.refresh_history()
        return self.db.get_session(sid)

    def refresh_history(self) -> None:
        t0 = time.perf_counter()
        all_sessions = self.db.list_sessions()
        tags = [s.tag for s in all_sessions if s.tag]
        if self._history_tag_filter:
            filtered = [s for s in all_sessions if s.tag == self._history_tag_filter]
        else:
            filtered = all_sessions
        self.dashboard.update_history_sessions(filtered, available_tags=tags)
        if not filtered:
            self.dashboard.update_history_detail(None, [], [])
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if elapsed_ms >= 50.0:
            self.perf_monitor.record_ui_ms(elapsed_ms)
            with self.tracer.start_span(
                "ui.refresh_history",
                category="ui",
                attributes={"sessions": len(filtered), "duration_ms": round(elapsed_ms, 1)},
            ):
                pass

    def _on_history_tag_filter_changed(self, tag: str) -> None:
        self._history_tag_filter = str(tag or "").strip()
        self.refresh_history()

    def _on_history_session_selected(self, session_id: int) -> None:
        session = self.db.get_session(session_id)
        if session is None:
            self.dashboard.update_history_detail(None, [], [])
            return
        samples = self.db.list_samples(session_id)
        loot = self.db.list_loot_events(session_id)
        self.dashboard.update_history_detail(session, samples, loot)

    def delete_saved_session(self, session_id: int) -> bool:
        deleted = self.db.delete_session(session_id)
        if session_id == self._active_session_id:
            self._active_session_id = None
            self.valuation_engine.set_session_id(None)
        self.refresh_history()
        return deleted

    def export_sessions_to_csv(self, output_path: Union[Path, str]) -> Path:
        tag = self._history_tag_filter or None
        return self.db.export_sessions_csv(output_path, tag=tag)

    def export_session_loot_to_csv(
        self, session_id: int, output_path: Union[Path, str]
    ) -> Path:
        return self.db.export_loot_log_csv(session_id, output_path)

    def _prompt_export_sessions_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self.dashboard,
            "Export Sessions CSV",
            "df_tracker_sessions.csv",
            "CSV Files (*.csv)",
        )
        if path:
            self.export_sessions_to_csv(path)

    def _prompt_export_loot_csv(self, session_id: int) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self.dashboard,
            f"Export Session #{session_id} Loot CSV",
            f"df_tracker_session_{session_id}_loot.csv",
            "CSV Files (*.csv)",
        )
        if path:
            self.export_session_loot_to_csv(session_id, path)

    def detect_game_window(self) -> None:
        if self._window_helper is None:
            self.dashboard.update_window_status(None)
            return
        info = self._window_helper.find_game_window()
        self._last_detected_hwnd = info.hwnd if info is not None else None
        is_borderless = (
            self._window_helper.is_borderless(info.hwnd) if info is not None else False
        )
        self.dashboard.update_window_status(info, is_borderless=is_borderless)

    def enable_borderless_window(self) -> bool:
        if self._window_helper is None:
            return False
        info = self._window_helper.find_game_window()
        if info is None:
            self.dashboard.update_window_status(None)
            return False
        ok = self._window_helper.enable_borderless(info.hwnd)
        self._last_detected_hwnd = info.hwnd
        self.detect_game_window()
        return ok

    def restore_borderless_window(self) -> bool:
        if self._window_helper is None:
            return False
        hwnd = self._last_detected_hwnd
        if hwnd is None:
            info = self._window_helper.find_game_window()
            hwnd = info.hwnd if info is not None else None
        if hwnd is None:
            return False
        ok = self._window_helper.restore_borderless(hwnd)
        self.detect_game_window()
        return ok

    def _capture_calibrator_snapshot(self) -> Optional[Image.Image]:
        if self._window_helper is None or self._grabber is None:
            return load_reference_game_snapshot()
        info = self._window_helper.find_game_window()
        if info is None:
            return load_reference_game_snapshot()
        rect = PixelRect(
            left=info.client_rect.left,
            top=info.client_rect.top,
            width=info.client_rect.width,
            height=info.client_rect.height,
        )
        try:
            return self._grabber.grab_rect(rect)
        except Exception:
            return load_reference_game_snapshot()

    def launch_screen_snipper(self, target: str = "all") -> ScreenSnipOverlay:
        if self._active_snipper is not None:
            self._active_snipper.close()
            self._active_snipper = None

        restore_dashboard = self.dashboard.isVisible() and not self.dashboard.isMinimized()
        restore_overlay = self.overlay.isVisible()
        if restore_dashboard:
            self.dashboard.hide()
        if restore_overlay:
            self.overlay.hide()
        if restore_dashboard or restore_overlay:
            QGuiApplication.processEvents()
            if QGuiApplication.platformName() != "offscreen":
                time.sleep(0.18)
                QGuiApplication.processEvents()

        snapshot: Optional[Image.Image] = None
        target_rect: Optional[QRect] = None
        if self._window_helper is not None and self._grabber is not None:
            info = self._window_helper.find_game_window()
            if info is not None:
                target_rect = _to_logical_rect(info.client_rect)
                try:
                    snapshot = self._grabber.grab_rect(
                        PixelRect(
                            left=info.client_rect.left,
                            top=info.client_rect.top,
                            width=info.client_rect.width,
                            height=info.client_rect.height,
                        )
                    )
                except Exception:
                    snapshot = None
        if snapshot is None:
            snapshot = load_reference_game_snapshot()

        steps = ["xp", "cash", "loot"] if target == "all" else [target]
        snipper = ScreenSnipOverlay(
            snapshot,
            steps=steps,
            target_rect=target_rect,
        )
        self._active_snipper = snipper

        def _restore_windows() -> None:
            if restore_overlay and not self._user_hid_overlay:
                self.overlay.show()
            if restore_dashboard:
                self.dashboard.show()
                self.dashboard.raise_()
                self.dashboard.activateWindow()

        def _on_done(captured: dict[str, NormalizedRegion]) -> None:
            self._active_snipper = None
            if captured:
                self.dashboard.calibrator.set_snapshot_image(snapshot, refresh_preview=False)
                merged = dict(self.dashboard.calibrator.regions)
                merged.update(captured)
                self.dashboard.calibrator.set_regions(merged)
            _restore_windows()
            self.dashboard.calibrator.refresh_ocr_previews_async(
                keys=list(captured.keys()) or None
            )

        def _on_cancel() -> None:
            self._active_snipper = None
            _restore_windows()

        snipper.snip_completed.connect(_on_done)
        snipper.snip_cancelled.connect(_on_cancel)
        snipper.show()
        snipper.raise_()
        snipper.activateWindow()
        return snipper

    def _on_capture_status(self, status: str) -> None:
        self._follow_game_window()
        if status == CaptureStatus.WAITING.value and (
            self._in_inner_city or self._paused_for_inventory
        ):
            ts = float(self._clock())
            self._in_inner_city = False
            self._paused_for_inventory = False
            self._confirmed_outpost = True
            self._auto_stopped_for_outpost = True
            self.session_engine.pause(ts)
            if self._active_session_id is not None and self._has_run_data():
                self._write_active_session(self._active_session_id, ts)
                self.refresh_history()
        if self.session_engine.snapshot(self._clock()).is_paused:
            return
        self.overlay.set_status(status, status)
        self.dashboard.set_status(status, status)
        self.tray.set_status_tooltip(status)

    def _on_second_tick(self) -> None:
        if self._shutting_down:
            return
        self.tick_timers()
        now = float(self._clock())
        if self.session_engine.is_paused or abs(now - self._last_live_refresh_at) >= 0.5:
            self._refresh_live_views()
            self._last_live_refresh_at = now
        if abs(now - self._last_perf_update_at) >= 2.0:
            self._refresh_performance_view(now=now, record_sample=True)
            self._last_perf_update_at = now
        self._sync_auto_hide_overlay()

    def _refresh_flame_chart(self) -> None:
        self.dashboard.update_flame_chart(
            self.tracer.recent_spans(80),
            self.tracer.bottleneck_summary(120),
        )

    def record_error(self, message: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(self._clock())))
        self._recent_errors.append(f"[{stamp} UTC] {message}")

    def _collect_display_info(self) -> dict[str, Any]:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return {}
        geom = screen.geometry()
        return {
            "width": geom.width(),
            "height": geom.height(),
            "device_pixel_ratio": round(float(screen.devicePixelRatio()), 2),
        }

    def _collect_diagnostic_settings(self) -> dict[str, Any]:
        diag_settings = dict(self._settings)
        diag_settings["calibration_regions"] = {
            k: v.to_dict() for k, v in self._load_capture_regions().items()
        }
        return diag_settings

    def _prompt_export_bug_report(self, include_last_crop: bool = False) -> Optional[Path]:
        default_name = f"df_companion_bug_report_{int(self._clock())}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self.dashboard,
            "Export Sanitized Bug Report",
            default_name,
            "Zip Archives (*.zip)",
        )
        if not path:
            return None
        return self.export_bug_report(include_last_crop=include_last_crop, path=path)

    def _find_last_loot_crop_path(self) -> Optional[str]:
        for entry in reversed(self.valuation_engine.entries_view):
            if entry.crop_path:
                return entry.crop_path
        return None

    def submit_in_app_bug_report(
        self,
        title: str,
        description: str,
        steps: str = "",
        include_diagnostics: bool = True,
        *,
        include_last_crop: bool = False,
        opener: Optional[Callable[..., Any]] = None,
        update_status: bool = True,
        _precollected: Optional[dict[str, Any]] = None,
    ) -> BugReportSubmissionResult:
        if _precollected is not None:
            diag_settings = _precollected["diag_settings"]
            perf_snap = _precollected["perf_snap"]
            spikes = _precollected["spikes"]
            ocr_lines = _precollected["ocr_lines_80"]
            ocr_lines_200 = _precollected["ocr_lines_200"]
            recent_errs = _precollected["recent_errs"]
            display_info = _precollected["display_info"]
            last_crop_path = _precollected["last_crop_path"]
            endpoint = _precollected["endpoint"]
        else:
            diag_settings = self._collect_diagnostic_settings()
            perf_snap = self.perf_monitor.snapshot()
            spikes = self.perf_monitor.spikes()
            ocr_lines = self.dashboard.ocr_debug_lines(limit=80)
            ocr_lines_200 = self.dashboard.ocr_debug_lines(limit=200)
            recent_errs = list(self._recent_errors)
            display_info = self._collect_display_info()
            last_crop_path = (
                self._find_last_loot_crop_path() if include_last_crop else None
            )
            endpoint = str(
                self._settings.get("bug_report_endpoint") or DEFAULT_BUG_REPORT_ENDPOINT
            ).strip()
        attachment_bytes: Optional[bytes] = None
        attachment_filename = ""
        if include_diagnostics:
            attachment_bytes = build_bug_report_zip_bytes(
                app_version=__version__,
                settings=diag_settings,
                perf_snapshot=perf_snap,
                spikes=spikes,
                tracer=self.tracer,
                ocr_debug_lines=ocr_lines_200,
                recent_errors=recent_errs,
                display_info=display_info,
                include_last_crop=bool(include_last_crop),
                last_crop_path=last_crop_path,
            )
            attachment_filename = f"df_companion_bug_report_{int(self._clock())}.zip"
        payload = build_bug_report_payload(
            title=title,
            description=description,
            steps=steps,
            app_version=__version__,
            settings=diag_settings,
            perf_snapshot=perf_snap,
            spikes=spikes,
            tracer=self.tracer,
            ocr_debug_lines=ocr_lines,
            recent_errors=recent_errs,
            display_info=display_info,
            include_diagnostics=bool(include_diagnostics),
            attachment_zip_bytes=attachment_bytes,
            attachment_filename=attachment_filename,
        )
        result = submit_bug_report(
            endpoint,
            payload,
            app_version=__version__,
            opener=opener,
        )
        if update_status:
            status_msg = (
                f"{result.message} {result.issue_url}".strip()
                if result.ok and result.issue_url
                else result.message
            )
            self.dashboard.set_bug_report_status(status_msg)
        return result

    def _on_bug_report_finished(self, ok: bool, message: str) -> None:
        self.dashboard.set_bug_report_status(message)
        if self._bug_report_dialog is not None:
            self._bug_report_dialog.show_submission_result(ok, message)

    def open_send_bug_report_dialog(self) -> BugReportDialog:
        dlg = BugReportDialog(self.dashboard, theme=self.dashboard._theme)
        self._bug_report_dialog = dlg

        def _clear_dialog(*_args: object) -> None:
            if self._bug_report_dialog is dlg:
                self._bug_report_dialog = None

        dlg.finished.connect(_clear_dialog)

        def _handle_submit(
            title: str, description: str, steps: str, include_diag: bool
        ) -> None:
            include_crop = dlg.include_last_crop_checkbox.isChecked()
            precollected: dict[str, Any] = {
                "diag_settings": self._collect_diagnostic_settings(),
                "perf_snap": self.perf_monitor.snapshot(),
                "spikes": self.perf_monitor.spikes(),
                "ocr_lines_80": self.dashboard.ocr_debug_lines(limit=80),
                "ocr_lines_200": self.dashboard.ocr_debug_lines(limit=200),
                "recent_errs": list(self._recent_errors),
                "display_info": self._collect_display_info(),
                "last_crop_path": (
                    self._find_last_loot_crop_path() if include_crop else None
                ),
                "endpoint": str(
                    self._settings.get("bug_report_endpoint")
                    or DEFAULT_BUG_REPORT_ENDPOINT
                ).strip(),
            }

            def _worker() -> None:
                try:
                    res = self.submit_in_app_bug_report(
                        title,
                        description,
                        steps,
                        include_diagnostics=include_diag,
                        include_last_crop=include_crop,
                        update_status=False,
                        _precollected=precollected,
                    )
                    msg = (
                        f"{res.message} {res.issue_url}".strip()
                        if res.ok and res.issue_url
                        else res.message
                    )
                    self._bug_report_finished_signal.emit(res.ok, msg)
                except Exception as exc:
                    self._bug_report_finished_signal.emit(False, f"Bug report failed: {exc}")

            threading.Thread(
                target=_worker, name="df-bug-report-submit", daemon=True
            ).start()

        dlg.submit_requested.connect(_handle_submit)
        if (
            sys.platform == "win32"
            and QGuiApplication.platformName().lower() != "offscreen"
        ):
            enable_dark_title_bar(int(dlg.winId()))
        dlg.show()
        return dlg

    def export_bug_report(
        self,
        include_last_crop: bool = False,
        path: Optional[Union[str, Path]] = None,
    ) -> Path:
        base_dir = (
            default_data_dir()
            if str(self._db_path) == ":memory:"
            else Path(self._db_path).parent
        )
        out_path = (
            Path(path)
            if path is not None
            else base_dir / f"df_companion_bug_report_{int(self._clock())}.zip"
        )
        last_crop_path = (
            self._find_last_loot_crop_path() if include_last_crop else None
        )

        exported = export_bug_report_zip(
            out_path,
            app_version=__version__,
            settings=self._collect_diagnostic_settings(),
            perf_snapshot=self.perf_monitor.snapshot(),
            spikes=self.perf_monitor.spikes(),
            tracer=self.tracer,
            ocr_debug_lines=self.dashboard.ocr_debug_lines(limit=200),
            recent_errors=list(self._recent_errors),
            display_info=self._collect_display_info(),
            include_last_crop=bool(include_last_crop),
            last_crop_path=last_crop_path,
        )
        self.dashboard.set_bug_report_status(f"Exported sanitized bundle: {exported.name}")
        return exported

    def open_bug_report_issue(self) -> str:
        os_summary = f"{platform.system()} {platform.release()}"
        url = build_github_issue_url(
            __version__,
            os_summary,
            self.tracer.bottleneck_summary(120),
        )
        if QGuiApplication.platformName().lower() != "offscreen":
            QDesktopServices.openUrl(QUrl(url))
        return url

    def export_performance_trace(self, path: Optional[Union[str, Path]] = None) -> Path:
        base_dir = (
            default_data_dir()
            if str(self._db_path) == ":memory:"
            else Path(self._db_path).parent
        )
        out_path = (
            Path(path)
            if path is not None
            else base_dir / f"df_companion_trace_{int(self._clock())}.json"
        )
        return self.tracer.export_chrome_trace_json(out_path)

    def _refresh_performance_view(
        self,
        *,
        now: Optional[float] = None,
        record_sample: bool = False,
    ) -> None:
        ts = float(self._clock()) if now is None else float(now)
        snap = self.session_engine.snapshot(ts)
        mem_mb = get_process_memory_mb()
        if record_sample:
            self.perf_monitor.sample_tick(
                snap.active_seconds, memory_mb=mem_mb, timestamp=ts
            )
        self.dashboard.update_perf_status(self.perf_monitor.format_compact())
        self.dashboard.update_performance(
            self.perf_monitor.snapshot(),
            self.perf_monitor.history(),
            self.perf_monitor.spikes(),
            memory_mb=mem_mb,
        )
        self._refresh_flame_chart()

    def log_lag_spike(self) -> None:
        ts = float(self._clock())
        snap = self.session_engine.snapshot(ts)
        mem_mb = get_process_memory_mb()
        self.perf_monitor.mark_external_lag(
            snap.active_seconds, memory_mb=mem_mb, timestamp=ts
        )
        self._refresh_performance_view(now=ts, record_sample=True)

    def _sync_auto_hide_overlay(self) -> None:
        if self._user_hid_overlay or self._active_snipper is not None:
            return
        if not bool(self._settings.get("auto_hide_unfocused", False)):
            return
        if self._window_helper is None:
            return
        info = self._window_helper.find_game_window()
        should_show = info is not None and info.is_foreground
        if should_show and not self.overlay.isVisible():
            self.overlay.show()
        elif not should_show and self.overlay.isVisible():
            self.overlay.hide()

    def toggle_overlay_visibility(self) -> bool:
        if self.overlay.isVisible():
            self._user_hid_overlay = True
            self.overlay.hide()
            return False
        self._user_hid_overlay = False
        self.overlay.show()
        return True

    def toggle_dashboard_visibility(self) -> bool:
        if self.dashboard.isVisible() and not self.dashboard.isMinimized():
            self.dashboard.hide()
            return False
        self.dashboard.show()
        self.dashboard.raise_()
        self.dashboard.activateWindow()
        return True

    def toggle_overlay_lock(self) -> bool:
        new_locked = not self.overlay.is_locked
        self.overlay.set_locked(new_locked)
        return new_locked

    def handle_hotkey_action(self, action: str) -> None:
        if action == "toggle_overlay":
            self.toggle_overlay_visibility()
        elif action == "minimize_overlay":
            self.toggle_overlay_minimized()
        elif action == "toggle_dashboard":
            self.toggle_dashboard_visibility()
        elif action == "toggle_pause":
            self.toggle_pause()
        elif action == "toggle_lock":
            self.toggle_overlay_lock()
        elif action == "manual_loot":
            self.trigger_manual_loot_snapshot()
        elif action == "loot_pass":
            self.mark_last_loot_pass()
        elif action == "loot_fail":
            self.mark_last_loot_fail()

    def start_background_services(self) -> None:
        if self._enable_tray:
            self.tray.show()
        if self._capture_worker is not None:
            self._capture_worker.start()
        if self._snapshot_sync is not None:
            self._snapshot_sync.start()
        if not self._ui_timer.isActive():
            self._ui_timer.start()

    def ensure_windows_on_screen(self) -> None:
        primary = QGuiApplication.primaryScreen()
        if primary is None:
            return
        avail = primary.availableGeometry()
        saved = self._settings.get("overlay_pos")
        if saved is not None:
            try:
                spot = QPoint(int(saved[0]), int(saved[1]))
            except (TypeError, ValueError, IndexError):
                spot = None
            if spot is None or QGuiApplication.screenAt(spot + self.overlay.rect().center()) is None:
                self._settings["overlay_pos"] = None
                self._auto_place_overlay()
        else:
            overlay_center = self.overlay.pos() + self.overlay.rect().center()
            if QGuiApplication.screenAt(overlay_center) is None:
                self._auto_place_overlay()

        dash_center = self.dashboard.frameGeometry().center()
        if QGuiApplication.screenAt(dash_center) is None:
            target_x = avail.x() + max(0, (avail.width() - self.dashboard.width()) // 2)
            target_y = avail.y() + max(0, (avail.height() - self.dashboard.height()) // 2)
            self.dashboard.move(target_x, target_y)

    def bring_to_front(self) -> None:
        self.ensure_windows_on_screen()
        if self.dashboard.isMinimized():
            self.dashboard.showNormal()
        else:
            self.dashboard.show()
        self.dashboard.raise_()
        self.dashboard.activateWindow()
        if not self._user_hid_overlay and not self.overlay.isVisible():
            self.overlay.show()

    def show_windows(self) -> None:
        self.overlay.show()
        self.dashboard.show()
        self.ensure_windows_on_screen()
        if (
            sys.platform == "win32"
            and QGuiApplication.platformName().lower() != "offscreen"
        ):
            enable_dark_title_bar(int(self.dashboard.winId()))
        if (
            not bool(self._settings.get("onboarding_completed", False))
            and QGuiApplication.platformName().lower() != "offscreen"
        ):
            QTimer.singleShot(250, self.open_onboarding_wizard)

    def request_quit(self) -> None:
        self.shutdown()
        app = QCoreApplication.instance()
        if app is not None:
            app.quit()

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        if self._ui_timer.isActive():
            self._ui_timer.stop()
        if self._active_snipper is not None:
            try:
                self._active_snipper.close()
            except Exception:
                pass
            self._active_snipper = None
        if self._capture_worker is not None:
            self._capture_worker.stop()
        if self._price_fetcher is not None:
            self._price_fetcher.stop()
        if self._snapshot_sync is not None:
            self._snapshot_sync.stop()
        if self._grabber is not None:
            self._grabber.close()
        self._close_active_session()
        self._persist_slow_traces()
        self.hotkeys.close()
        self.tray.hide()
        self.overlay.close()
        self.dashboard.set_force_quit(True)
        self.dashboard.close()
        self.db.close()


def run_smoke_test() -> dict[str, Any]:
    app_instance = QGuiApplication.instance()
    now = [1_700_000_000.0]
    chimes: list[tuple[int, int]] = []

    with tempfile.TemporaryDirectory(prefix="df_tracker_smoke_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        db_path = tmp_root / "smoke.db"
        crop_dir = tmp_root / "crops"

        tracker = DFTrackerApp(
            db_path=db_path,
            crop_dir=crop_dir,
            enable_network=False,
            auto_start_worker=False,
            enable_tray=False,
            clock=lambda: now[0],
            beep_fn=lambda f, d: chimes.append((f, d)),
            async_audio=False,
        )
        try:
            tracker.show_windows()

            for tab_idx in range(tracker.dashboard.tabs.count()):
                tracker.dashboard.tabs.setCurrentIndex(tab_idx)
                assert not tracker.dashboard.grab().isNull()

            for theme_idx, theme_id in enumerate(THEME_ORDER):
                tracker.dashboard.theme_combo.setCurrentIndex(theme_idx)
                assert tracker.dashboard.theme_id == theme_id
                assert tracker.overlay.theme_id == theme_id
                assert not tracker.overlay.grab().isNull()

            tracker.dashboard.overlay_opacity_slider.setValue(60)
            tracker.dashboard.dashboard_opacity_slider.setValue(85)
            tracker.dashboard.overlay_scale_slider.setValue(115)
            tracker.dashboard.overlay_row_checkboxes["eta"].setChecked(False)
            assert tracker.overlay.overlay_opacity == 0.60
            assert tracker.dashboard.dashboard_opacity == 0.85
            assert tracker.overlay.overlay_scale == 1.15
            assert tracker.overlay.is_row_visible("eta") is False

            tracker.dashboard.run_tag_input.setText("Smoke Test Run")
            tracker.dashboard.boost_spinbox.setValue(1.5)
            smoke_loots = {
                1: LootReading(
                    kind=LootKind.ITEM,
                    item_name="5.56mm Rifle Ammo",
                    quantity=40,
                    raw_text="ITEM FOUND\n5.56mm Rifle Ammo (40)",
                ),
                3: LootReading(
                    kind=LootKind.CASH,
                    cash_amount=2_344,
                    raw_text="CASH FOUND\n$2,344",
                ),
            }
            for idx in range(5):
                now[0] += 20.0
                tracker.handle_capture_event(
                    CaptureEvent(
                        timestamp=now[0],
                        xp=XpReading(
                            level=207,
                            current_xp=13_057_000 + idx * 12_500,
                            target_xp=15_000_000,
                            percent=round(((13_057_000 + idx * 12_500) / 15_000_000) * 100.0, 2),
                            precision_step=1_000,
                            raw_text=f"LVL 207: {(13_057_000 + idx * 12_500) // 1000:,}K / 15,000K",
                        ),
                        cash=CashReading(
                            amount=10_000 + idx * 500,
                            raw_text=f"CASH: ${10_000 + idx * 500:,}",
                        ),
                        loot=smoke_loots.get(idx),
                        source="smoke",
                    )
                )

            now[0] += 10.0
            tracker.handle_capture_event(
                CaptureEvent(
                    timestamp=now[0],
                    loot=LootReading(
                        kind=LootKind.ITEM,
                        item_name="Medk1t",
                        quantity=2,
                        raw_text="You found 2 x Medk1t",
                    ),
                    source="smoke",
                )
            )
            misread_idx = len(tracker.valuation_engine.entries) - 1
            tracker.apply_loot_correction(
                misread_idx, "Medkit", quantity=2, learn_alias=True
            )
            assert tracker.db.get_ocr_alias("medk1t") is not None

            tracker.start_preset_timer(TimerPreset.BOOST_1H.value)
            tracker.start_preset_timer(TimerPreset.BOSS_CYCLE.value)
            tracker.add_custom_timer("Smoke Buff", 330.0, category="buff")
            now[0] += 40.0
            tracker.tick_timers()
            assert len(chimes) >= 1

            saved = tracker.save_current_session()
            assert saved is not None and saved.id is not None

            sessions_csv = tmp_root / "sessions.csv"
            loot_csv = tmp_root / "loot.csv"
            tracker.export_sessions_to_csv(sessions_csv)
            tracker.export_session_loot_to_csv(saved.id, loot_csv)

            with sessions_csv.open("r", encoding="utf-8-sig", newline="") as handle:
                session_rows = list(csv.DictReader(handle))
                assert len(session_rows) >= 1
                assert set(SESSION_CSV_HEADERS).issubset(session_rows[0].keys())

            with loot_csv.open("r", encoding="utf-8-sig", newline="") as handle:
                loot_rows = list(csv.DictReader(handle))
                assert len(loot_rows) >= 1
                assert set(LOOT_CSV_HEADERS).issubset(loot_rows[0].keys())

            summary = {
                "tabs_verified": tracker.dashboard.tabs.count(),
                "themes_verified": list(THEME_ORDER),
                "xp_gained": tracker.session_engine.snapshot(now[0]).xp_gained,
                "loot_entries": len(tracker.valuation_engine.entries),
                "active_timers": len(tracker.timer_manager.get_active_states(now=now[0])),
                "sessions_exported": len(session_rows),
                "loot_rows_exported": len(loot_rows),
                "overlay_opacity": tracker.overlay.overlay_opacity,
                "dashboard_opacity": tracker.dashboard.dashboard_opacity,
            }
        finally:
            tracker.shutdown()
            if app_instance is not None:
                app_instance.processEvents()

        return summary
