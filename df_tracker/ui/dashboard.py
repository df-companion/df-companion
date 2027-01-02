from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from PySide6.QtCore import QEvent, QModelIndex, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFocusEvent,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from df_tracker import __version__
from df_tracker.capture.win32_window import WindowInfo, virtual_key_code
from df_tracker.core.models import (
    LootEventRecord,
    LootKind,
    PriceHistoryPoint,
    SampleRecord,
    SessionRecord,
    SessionSnapshot,
    SessionValuationSummary,
    TimerPreset,
    TimerState,
    ValuatedLootItem,
    ValuationAction,
)
from df_tracker.core.valuation import money_per_hour_history
from df_tracker.core.perf_monitor import (
    PerfSample,
    PerfSnapshot,
    SpikeEvent,
    VERDICT_APP_SPIKE,
    VERDICT_NOT_APP,
)
from df_tracker.core.tracer import SpanRecord
from df_tracker.data.market_client import TRADE_ZONES
from df_tracker.ui.calibrator import VisualCalibratorWidget
from df_tracker.ui.charts import (
    ChartPoint,
    FlameChartWidget,
    PerfTimelineChart,
    PerformanceChartWidget,
    PriceHistoryChartWidget,
    format_rate_compact,
)
from df_tracker.ui.hotkeys import (
    DEFAULT_HOTKEYS,
    HOTKEY_ACTION_LABELS,
    HOTKEY_ACTION_ORDER,
    parse_hotkey_string,
)
from df_tracker.ui.overlay import (
    OVERLAY_ROW_KEYS,
    format_countdown,
    format_duration_hms,
    format_eta_compact,
    normalize_overlay_status,
)
from df_tracker.ui.themes import (
    DEFAULT_DASHBOARD_OPACITY,
    DEFAULT_OVERLAY_OPACITY,
    DEFAULT_OVERLAY_SCALE,
    DEFAULT_THEME_ID,
    MAX_DASHBOARD_OPACITY,
    MIN_DASHBOARD_OPACITY,
    ThemePalette,
    build_dashboard_qss,
    clamp_opacity,
    get_theme,
    list_themes,
    load_hud_font,
)
from df_tracker.ui.tray import create_app_icon

DASHBOARD_TAB_NAMES: tuple[str, ...] = (
    "Live Run",
    "Loot Log",
    "Market",
    "Timers",
    "History",
    "Performance",
    "Calibrate",
    "Settings",
)

OVERLAY_ROW_LABELS: dict[str, str] = {
    "live_xp_rate": "Live EXP / hr (Short Window)",
    "rolling_xp_rate": "Moving Avg EXP / hr",
    "xp_rate": "Session EXP / hr",
    "base_xp_rate": "Base EXP / hr",
    "eta": "Level-Up ETA",
    "money_rate": "Total $ / hr & Breakdown",
    "session": "Session Duration / Net EXP / Deaths",
    "last_loot": "Current Loot, Value & Take/Skip Verdict",
    "timer": "Next-Expiring Timer",
    "hotkeys": "Shortcut Hints Bar",
}

TRADE_ZONE_DISPLAY_ORDER: tuple[tuple[str, str], ...] = (
    ("Outpost Zone", "Outpost Zone"),
    ("Camp Valcrest", "Camp Valcrest"),
    ("Southeast Zone", "Southeast Zone (SEZ)"),
    ("Wasteland Zone", "Wasteland Zone"),
    ("Global", "Global"),
    ("Northwest Zone", "Northwest Zone"),
    ("North Zone", "North Zone"),
    ("Northeast Zone", "Northeast Zone"),
    ("West Zone", "West Zone"),
    ("Central Zone", "Central Zone"),
    ("East Zone", "East Zone"),
    ("Southwest Zone", "Southwest Zone"),
    ("South Zone", "South Zone"),
)

_TIMER_PRESET_BUTTONS: tuple[tuple[str, str], ...] = (
    (TimerPreset.BOOST_1H.value, "1h Boost"),
    (TimerPreset.BOOST_2H.value, "2h Boost"),
    (TimerPreset.BOOST_3H.value, "3h Boost"),
    (TimerPreset.DRUG_BUFF.value, "Drug / Buff (30m)"),
    (TimerPreset.OUTPOST_ATTACK.value, "Outpost Attack (15m)"),
    (TimerPreset.BOSS_CYCLE.value, "Boss Cycle (:00)"),
)


_CLOCK_TIME_CACHE: dict[int, str] = {}


def _format_clock_time(timestamp: float) -> str:
    sec = int(float(timestamp))
    cached = _CLOCK_TIME_CACHE.get(sec)
    if cached is not None:
        return cached
    try:
        formatted = datetime.fromtimestamp(sec).strftime("%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "--:--:--"
    if len(_CLOCK_TIME_CACHE) >= 128:
        _CLOCK_TIME_CACHE.pop(next(iter(_CLOCK_TIME_CACHE)))
    _CLOCK_TIME_CACHE[sec] = formatted
    return formatted


def _format_session_timestamp(timestamp: float) -> str:
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "--"


class _WheelGuardFilter(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Wheel
            and isinstance(obj, QWidget)
            and not obj.hasFocus()
        ):
            event.ignore()
            return True
        return super().eventFilter(obj, event)


_QT_SPECIAL_KEYS: dict[int, str] = {
    int(Qt.Key.Key_Space): "Space",
    int(Qt.Key.Key_Tab): "Tab",
    int(Qt.Key.Key_Return): "Enter",
    int(Qt.Key.Key_Enter): "Enter",
    int(Qt.Key.Key_Backspace): "Backspace",
}


class HotkeyCaptureEdit(QLineEdit):
    hotkey_recorded = Signal(str)
    validation_error = Signal(str)

    def __init__(
        self,
        initial_text: str = "",
        *,
        require_modifier: bool = True,
        single_key_only: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(initial_text, parent)
        self._require_modifier = bool(require_modifier)
        self._single_key_only = bool(single_key_only)
        self._recording = False
        self._previous_text = initial_text
        self.setReadOnly(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to record a new shortcut (Esc to cancel)")

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start_recording(self) -> None:
        if self._recording:
            return
        self._previous_text = self.text()
        self._recording = True
        self.setProperty("recording", "true")
        self._repolish()
        self.setText("Press key..." if self._single_key_only else "Press shortcut... (Esc to cancel)")

    def cancel_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        self.setProperty("recording", "false")
        self._repolish()
        self.setText(self._previous_text)

    def _repolish(self) -> None:
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self.start_recording()
            event.accept()
            return
        super().mousePressEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        if self._recording:
            self.cancel_recording()
        super().focusOutEvent(event)

    @staticmethod
    def _qt_key_to_token(key: int) -> Optional[str]:
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            return chr(key)
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            return chr(key)
        if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
            return f"F{key - Qt.Key.Key_F1 + 1}"
        return _QT_SPECIAL_KEYS.get(key)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._recording:
            super().keyPressEvent(event)
            return

        key = int(event.key())
        mods = event.modifiers()

        if key == int(Qt.Key.Key_Escape):
            self.cancel_recording()
            event.accept()
            return

        if key in (int(Qt.Key.Key_Backspace), int(Qt.Key.Key_Delete)) and mods == Qt.KeyboardModifier.NoModifier:
            self.cancel_recording()
            self.validation_error.emit("Shortcut cannot be empty (press Esc to cancel).")
            event.accept()
            return

        mod_parts: list[str] = []
        if mods & Qt.KeyboardModifier.ControlModifier:
            mod_parts.append("Ctrl")
        if mods & Qt.KeyboardModifier.AltModifier:
            mod_parts.append("Alt")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            mod_parts.append("Shift")
        if mods & Qt.KeyboardModifier.MetaModifier:
            mod_parts.append("Win")

        if key in (
            int(Qt.Key.Key_Control),
            int(Qt.Key.Key_Alt),
            int(Qt.Key.Key_Shift),
            int(Qt.Key.Key_Meta),
            int(Qt.Key.Key_AltGr),
        ):
            preview = "+".join(mod_parts) + "+..." if mod_parts else "Press shortcut..."
            self.setText(preview)
            event.accept()
            return

        token = self._qt_key_to_token(key)
        if token is None:
            self.validation_error.emit("Unsupported key. Use A–Z, 0–9, F1–F12, Space, Tab, or Enter.")
            event.accept()
            return

        if self._single_key_only:
            try:
                virtual_key_code(token)
            except ValueError as exc:
                self.validation_error.emit(str(exc))
                event.accept()
                return
            self._recording = False
            self.setProperty("recording", "false")
            self._repolish()
            self._previous_text = token
            self.setText(token)
            self.hotkey_recorded.emit(token)
            event.accept()
            return

        is_fn_key = token.startswith("F") and token[1:].isdigit()
        has_primary_mod = any(m in mod_parts for m in ("Ctrl", "Alt", "Win"))
        if self._require_modifier and not has_primary_mod and not is_fn_key:
            self.validation_error.emit(
                "Global hotkeys require Ctrl or Alt (or F1–F12) to avoid blocking typing."
            )
            event.accept()
            return

        combo = "+".join([*mod_parts, token]) if mod_parts else token
        try:
            parse_hotkey_string(combo)
        except ValueError as exc:
            self.validation_error.emit(str(exc))
            event.accept()
            return

        self._recording = False
        self.setProperty("recording", "false")
        self._repolish()
        self._previous_text = combo
        self.setText(combo)
        self.hotkey_recorded.emit(combo)
        event.accept()


class _RoomyCellDelegate(QStyledItemDelegate):
    # Qt's size hint leaves no slack, so the native style elides text that should just fit.
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        hint = super().sizeHint(option, index)
        return QSize(hint.width() + 16, hint.height())


def _make_readonly_item(
    text: str,
    *,
    align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
    user_data: Any = None,
) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    item.setTextAlignment(align)
    if user_data is not None:
        item.setData(Qt.ItemDataRole.UserRole, user_data)
    return item


MAX_VISIBLE_LOOT_ROWS = 50


def _set_if_changed(label: QLabel, text: str) -> None:
    if label.text() != text:
        label.setText(text)


def _badge_style_for_action(action: str, theme: ThemePalette) -> str:
    token = str(action or "").upper()
    if token == ValuationAction.SELL.value:
        bg = theme.accent_boost
        fg = "#08120a"
    elif token == ValuationAction.SCRAP.value:
        bg = theme.accent_warning
        fg = "#120c05"
    elif token == ValuationAction.CASH.value:
        bg = theme.accent_cash
        fg = "#120d05"
    else:
        bg = theme.bg_elevated
        fg = theme.text_muted
    return (
        f"background-color: {bg}; color: {fg}; font-weight: 800; "
        f"border-radius: 3px; padding: 2px 8px; font-size: 11px;"
    )


class LootCorrectionDialog(QDialog):
    def __init__(
        self,
        entry: ValuatedLootItem,
        *,
        catalog_names: Sequence[str] = (),
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Correct Loot Item")
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        if entry.crop_path and Path(entry.crop_path).exists():
            pix = QPixmap(entry.crop_path)
            if not pix.isNull():
                thumb = QLabel(self)
                thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
                thumb.setPixmap(
                    pix.scaled(
                        380,
                        84,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                layout.addWidget(thumb)

        raw_label = QLabel(
            f"Raw OCR: {entry.raw_ocr_text or entry.parsed_item_text or entry.item_name}",
            self,
        )
        raw_label.setProperty("role", "secondary")
        raw_label.setWordWrap(True)
        layout.addWidget(raw_label)

        form = QFormLayout()
        form.setSpacing(8)

        self.item_combo = QComboBox(self)
        self.item_combo.setEditable(True)
        self.item_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        sorted_names = sorted({str(n) for n in catalog_names if str(n).strip()})
        self.item_combo.addItems(sorted_names)
        self.item_combo.setCurrentText(entry.item_name)

        completer = QCompleter(sorted_names, self.item_combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.item_combo.setCompleter(completer)
        form.addRow("Canonical Item:", self.item_combo)

        self.quantity_spin = QSpinBox(self)
        self.quantity_spin.setRange(1, 100_000)
        self.quantity_spin.setValue(max(1, int(entry.quantity)))
        form.addRow("Quantity:", self.quantity_spin)

        layout.addLayout(form)

        self.remember_alias_checkbox = QCheckBox(
            "Remember OCR Alias for future drops", self
        )
        self.remember_alias_checkbox.setChecked(True)
        layout.addWidget(self.remember_alias_checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_item_name(self) -> str:
        return self.item_combo.currentText().strip()

    def selected_quantity(self) -> int:
        return int(self.quantity_spin.value())

    def should_learn_alias(self) -> bool:
        return self.remember_alias_checkbox.isChecked()


class LootImageLightboxDialog(QDialog):
    def __init__(
        self,
        entry: ValuatedLootItem,
        *,
        on_fix: Optional[Callable[[], None]] = None,
        on_chart: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Loot Screenshot — {entry.item_name}")
        self.setMinimumWidth(520)
        self._on_fix = on_fix
        self._on_chart = on_chart

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        image_label = QLabel(self)
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if entry.crop_path and Path(entry.crop_path).exists():
            pix = QPixmap(entry.crop_path)
            if not pix.isNull():
                if pix.width() > 760 or pix.height() > 540:
                    pix = pix.scaled(
                        760,
                        540,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                image_label.setPixmap(pix)
            else:
                image_label.setText("Unable to load screenshot image.")
        else:
            image_label.setText("No saved screenshot for this entry.")
        layout.addWidget(image_label, stretch=1)

        val = (
            entry.cash_value
            if entry.kind == LootKind.CASH.value
            else max(entry.scrap_value, entry.market_value)
        )
        summary = QLabel(
            f"{entry.item_name} x{entry.quantity}  ·  ${val:,} ({entry.best_action.value})",
            self,
        )
        summary.setStyleSheet("font-weight: 700; font-size: 13px;")
        layout.addWidget(summary)

        raw_label = QLabel(
            f"Raw OCR: {entry.raw_ocr_text or entry.parsed_item_text or entry.item_name}",
            self,
        )
        raw_label.setProperty("role", "secondary")
        raw_label.setWordWrap(True)
        layout.addWidget(raw_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        if entry.kind != LootKind.CASH.value and self._on_chart is not None:
            chart_btn = QPushButton("Price History", self)
            chart_btn.clicked.connect(self._handle_chart)
            btn_row.addWidget(chart_btn)
        if entry.kind != LootKind.CASH.value and self._on_fix is not None:
            fix_btn = QPushButton("Fix / Correct Item", self)
            fix_btn.clicked.connect(self._handle_fix)
            btn_row.addWidget(fix_btn)
        close_btn = QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _handle_chart(self) -> None:
        self.accept()
        if self._on_chart is not None:
            self._on_chart()

    def _handle_fix(self) -> None:
        self.accept()
        if self._on_fix is not None:
            self._on_fix()


class DashboardWindow(QMainWindow):
    start_run_requested = Signal()
    pause_toggle_requested = Signal()
    reset_run_requested = Signal()
    save_run_requested = Signal()
    boost_multiplier_changed = Signal(float)
    run_tag_changed = Signal(str)

    loot_correction_requested = Signal(int, str, int, bool)
    refresh_market_prices_requested = Signal()
    market_item_selected = Signal(str, str)
    manual_loot_snapshot_requested = Signal()
    loot_pass_requested = Signal()
    loot_fail_requested = Signal()
    tutorial_requested = Signal()
    log_lag_spike_requested = Signal()
    refresh_trace_requested = Signal()
    export_trace_requested = Signal()

    preset_timer_requested = Signal(str)
    custom_timer_requested = Signal(str, float, str)
    timer_reset_requested = Signal(int)
    timer_remove_requested = Signal(int)
    timer_mute_changed = Signal(bool)
    timer_thresholds_changed = Signal(dict)
    test_audio_requested = Signal()

    history_tag_filter_changed = Signal(str)
    history_session_selected = Signal(int)
    history_refresh_requested = Signal()
    export_sessions_csv_requested = Signal()
    export_loot_csv_requested = Signal(int)
    delete_session_requested = Signal(int)

    detect_window_requested = Signal()
    borderless_requested = Signal()
    restore_borderless_requested = Signal()
    outpost_mode_changed = Signal(bool)
    regions_changed = Signal(dict)

    theme_selected = Signal(str)
    overlay_opacity_changed = Signal(float)
    dashboard_opacity_changed = Signal(float)
    overlay_scale_changed = Signal(float)
    overlay_row_toggled = Signal(str, bool)
    overlay_lock_toggled = Signal(bool)
    auto_hide_changed = Signal(bool)
    auto_session_changed = Signal(bool)
    trade_zone_changed = Signal(str)
    sync_price_snapshot_requested = Signal()
    live_market_lookup_changed = Signal(bool)
    min_loot_take_value_changed = Signal(int)
    poll_interval_changed = Signal(float)
    live_window_changed = Signal(int)
    rolling_window_changed = Signal(int)
    loot_key_changed = Signal(str)
    save_crops_changed = Signal(bool)
    hotkeys_applied = Signal(dict)
    send_bug_report_dialog_requested = Signal()
    export_bug_report_requested = Signal(bool)
    open_bug_issue_requested = Signal()

    minimized_to_tray = Signal()

    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        dashboard_opacity: float = DEFAULT_DASHBOARD_OPACITY,
        icon: Optional[QIcon] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        load_hud_font()
        self._theme: ThemePalette = get_theme(theme)
        self._dashboard_opacity = clamp_opacity(
            dashboard_opacity,
            minimum=MIN_DASHBOARD_OPACITY,
            maximum=MAX_DASHBOARD_OPACITY,
        )
        self._force_quit = False
        self._minimize_to_tray = True
        self._catalog_names: list[str] = []
        self._loot_entries: Sequence[ValuatedLootItem] = ()
        self._rendered_loot_len: int = 0
        self._rendered_loot_revision: Optional[int] = None
        self._rendered_loot_theme_id: str = ""
        self._rendered_loot_offset: int = 0
        self._loot_table_dirty: bool = False
        self._pending_loot_revision: Optional[int] = None
        self._badge_styles_by_action: dict[str, str] = {}
        self._loot_icon_cache: dict[str, QIcon] = {}
        self._loot_gallery_icon_cache: dict[str, QIcon] = {}
        self._loot_thumbs_dirty: bool = False
        self._timer_row_ids: list[int] = []
        self._wheel_guard = _WheelGuardFilter(self)
        self._is_paused = False
        self._loading_settings = False
        self._market_items: list[tuple[str, int, str]] = []
        self._market_filtered_items: list[tuple[str, int, str]] = []
        self._market_selected_item: str = ""
        self._market_range_key: str = "all"
        self._market_populating: bool = False

        self.setWindowTitle("DF Companion — Dead Frontier 1 Companion")
        self.setWindowIcon(icon if icon is not None and not icon.isNull() else create_app_icon())
        self.resize(1120, 760)
        self.setMinimumSize(860, 600)

        self.kpi_value_labels: dict[str, QLabel] = {}
        self.kpi_sub_labels: dict[str, QLabel] = {}
        self.preset_buttons: dict[str, QPushButton] = {}
        self.overlay_row_checkboxes: dict[str, QCheckBox] = {}
        self.hotkey_inputs: dict[str, QLineEdit] = {}

        self._build_ui()
        self._apply_theme_and_opacity()
        self.set_status("waiting")

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(8)

        banner = QFrame(central)
        banner.setProperty("card", True)
        banner_layout = QHBoxLayout(banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        banner_layout.setSpacing(10)

        title_lbl = QLabel("DF COMPANION  //  DEAD FRONTIER 1 COMPANION", banner)
        title_lbl.setProperty("role", "header")
        banner_layout.addWidget(title_lbl)

        banner_layout.addStretch(1)

        self.status_badge_label = QLabel("WAITING", banner)
        self.status_badge_label.setProperty("role", "secondary")
        banner_layout.addWidget(self.status_badge_label)

        root.addWidget(banner)

        self.tabs = QTabWidget(central)
        self.tabs.addTab(self._build_live_run_tab(), DASHBOARD_TAB_NAMES[0])
        self.tabs.addTab(self._build_loot_log_tab(), DASHBOARD_TAB_NAMES[1])
        self.tabs.addTab(self._build_market_tab(), DASHBOARD_TAB_NAMES[2])
        self.tabs.addTab(self._build_timers_tab(), DASHBOARD_TAB_NAMES[3])
        self.tabs.addTab(self._build_history_tab(), DASHBOARD_TAB_NAMES[4])
        self.tabs.addTab(self._build_performance_tab(), DASHBOARD_TAB_NAMES[5])
        self.tabs.addTab(self._build_calibrate_tab(), DASHBOARD_TAB_NAMES[6])
        self.tabs.addTab(self._build_settings_tab(), DASHBOARD_TAB_NAMES[7])
        self.tabs.currentChanged.connect(self._on_tab_changed)

        root.addWidget(self.tabs, stretch=1)

    def _create_kpi_card(
        self,
        parent: QWidget,
        key: str,
        title: str,
        initial_value: str,
        initial_sub: str = "",
        *,
        value_role: str = "kpi",
    ) -> QFrame:
        card = QFrame(parent)
        card.setProperty("card", True)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(3)

        title_lbl = QLabel(title, card)
        title_lbl.setProperty("role", "secondary")
        layout.addWidget(title_lbl)

        val_lbl = QLabel(initial_value, card)
        val_lbl.setProperty("role", value_role)
        layout.addWidget(val_lbl)

        sub_lbl = QLabel(initial_sub, card)
        sub_lbl.setProperty("role", "muted")
        layout.addWidget(sub_lbl)

        self.kpi_value_labels[key] = val_lbl
        self.kpi_sub_labels[key] = sub_lbl
        return card

    def _build_live_run_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        controls_card = QFrame(page)
        controls_card.setProperty("card", True)
        ctrl_layout = QHBoxLayout(controls_card)
        ctrl_layout.setContentsMargins(10, 8, 10, 8)
        ctrl_layout.setSpacing(8)

        ctrl_layout.addWidget(QLabel("Boost:", controls_card))
        self.boost_spinbox = QDoubleSpinBox(controls_card)
        self.boost_spinbox.setRange(0.5, 10.0)
        self.boost_spinbox.setSingleStep(0.25)
        self.boost_spinbox.setDecimals(2)
        self.boost_spinbox.setSuffix("x")
        self.boost_spinbox.setValue(1.0)
        self.boost_spinbox.valueChanged.connect(
            lambda v: self.boost_multiplier_changed.emit(float(v))
        )
        self._guard_wheel(self.boost_spinbox)
        ctrl_layout.addWidget(self.boost_spinbox)

        ctrl_layout.addWidget(QLabel("Run Tag:", controls_card))
        self.run_tag_input = QLineEdit(controls_card)
        self.run_tag_input.setPlaceholderText("e.g. SEZ Grind, Outpost Defense, Boss Hunt")
        self.run_tag_input.setMinimumWidth(190)
        self.run_tag_input.textChanged.connect(self.run_tag_changed.emit)
        ctrl_layout.addWidget(self.run_tag_input, stretch=1)

        self.start_run_button = QPushButton("Start Run", controls_card)
        self.start_run_button.setProperty("variant", "primary")
        self.start_run_button.clicked.connect(self.start_run_requested.emit)
        ctrl_layout.addWidget(self.start_run_button)

        self.pause_run_button = QPushButton("Pause", controls_card)
        self.pause_run_button.clicked.connect(self.pause_toggle_requested.emit)
        ctrl_layout.addWidget(self.pause_run_button)

        self.reset_run_button = QPushButton("Reset", controls_card)
        self.reset_run_button.clicked.connect(self.reset_run_requested.emit)
        ctrl_layout.addWidget(self.reset_run_button)

        self.save_run_button = QPushButton("Save Run", controls_card)
        self.save_run_button.clicked.connect(self.save_run_requested.emit)
        ctrl_layout.addWidget(self.save_run_button)

        layout.addWidget(controls_card)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(8)
        top_cards = (
            ("live_xp_per_hour", "LIVE EXP / HR", "0 /hr", "Last 60s window", "kpi"),
            ("rolling_xp_per_hour", "MOVING AVG EXP / HR", "0 /hr", "Last 5m window", "kpi"),
            ("xp_per_hour", "SESSION EXP / HR", "0 /hr", "Session average", "kpi"),
            ("base_xp_per_hour", "BASE EXP / HR", "0 /hr", "1.0x unboosted", "boost"),
            ("eta", "LEVEL-UP ETA", "--", "Lv. --", "kpi"),
        )
        for col, (key, title, init_val, init_sub, role) in enumerate(top_cards):
            card = self._create_kpi_card(page, key, title, init_val, init_sub, value_role=role)
            if key == "base_xp_per_hour":
                self._base_xp_card = card
                card.setVisible(False)
            kpi_grid.addWidget(card, 0, col)
        layout.addLayout(kpi_grid)

        kpi_grid2 = QGridLayout()
        kpi_grid2.setSpacing(8)
        bottom_cards = (
            ("total_money_per_hour", "TOTAL $ / HR", "$0 /hr", "Cash + best loot", "cash"),
            ("cash_gained", "CASH GAINED", "$0", "On-hand: --", "cash"),
            ("scrap_total", "SCRAP TOTAL", "$0", "Offline Yard value", "kpi"),
            ("market_total", "MARKET SELL TOTAL", "$0", "Cached DFProfiler", "kpi"),
            ("net_xp", "NET EXP", "+0", "0 gained · 0 lost", "kpi"),
            ("deaths", "DEATHS / LVL UPS", "0D · 0 LVL", "Active 00:00:00", "kpi"),
        )
        for col, (key, title, init_val, init_sub, role) in enumerate(bottom_cards):
            card = self._create_kpi_card(page, key, title, init_val, init_sub, value_role=role)
            kpi_grid2.addWidget(card, 0, col)

        layout.addLayout(kpi_grid2)

        chart_bar = QHBoxLayout()
        chart_bar.setSpacing(12)
        self.live_chart_show_xp = QCheckBox("Show EXP/hr", page)
        self.live_chart_show_xp.setChecked(True)
        self.live_chart_show_cash = QCheckBox("Show $/hr", page)
        self.live_chart_show_cash.setChecked(True)
        self.live_chart_show_xp.toggled.connect(self._sync_live_chart_visibility)
        self.live_chart_show_cash.toggled.connect(self._sync_live_chart_visibility)
        chart_bar.addWidget(self.live_chart_show_xp)
        chart_bar.addWidget(self.live_chart_show_cash)
        chart_bar.addStretch(1)

        self.live_loot_feedback_label = QLabel("Last Loot: Ready", page)
        self.live_loot_feedback_label.setProperty("role", "muted")
        chart_bar.addWidget(self.live_loot_feedback_label)

        self.loot_pass_button = QPushButton("Pass", page)
        self.loot_pass_button.setToolTip("Mark last loot item verified (Alt+Shift+Y)")
        self.loot_pass_button.clicked.connect(self.loot_pass_requested.emit)
        chart_bar.addWidget(self.loot_pass_button)

        self.loot_fail_button = QPushButton("Fail", page)
        self.loot_fail_button.setToolTip("Remove last loot item (Alt+Shift+N)")
        self.loot_fail_button.clicked.connect(self.loot_fail_requested.emit)
        chart_bar.addWidget(self.loot_fail_button)

        layout.addLayout(chart_bar)

        self.live_chart = PerformanceChartWidget(
            theme=self._theme,
            title="LIVE SESSION TELEMETRY (EXP/HR & $/HR)",
            parent=page,
        )
        layout.addWidget(self.live_chart, stretch=1)

        self.perf_status_label = QLabel(
            "App CPU: 0.0% | OCR: 0ms (max 0ms) | UI: 0.0ms | Spikes: 0", page
        )
        self.perf_status_label.setProperty("role", "muted")
        self.perf_status_label.setStyleSheet("font-size: 11px;")
        layout.addWidget(self.perf_status_label)
        return page

    def _sync_live_chart_visibility(self) -> None:
        self.live_chart.set_series_visibility(
            show_xp=self.live_chart_show_xp.isChecked(),
            show_cash=self.live_chart_show_cash.isChecked(),
        )

    def _build_loot_log_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        bar = QFrame(page)
        bar.setProperty("card", True)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(10, 8, 10, 8)
        bar_layout.setSpacing(8)

        self.loot_summary_label = QLabel(
            "Items: 0  ·  Cash Drops: $0  ·  Scrap Total: $0  ·  Market Sell: $0  ·  Best Combined: $0",
            bar,
        )
        self.loot_summary_label.setProperty("role", "secondary")
        bar_layout.addWidget(self.loot_summary_label, stretch=1)

        self.loot_snapshot_button = QPushButton("Manual Loot Snapshot (Alt+Shift+F)", bar)
        self.loot_snapshot_button.clicked.connect(self.manual_loot_snapshot_requested.emit)
        bar_layout.addWidget(self.loot_snapshot_button)

        self.refresh_prices_button = QPushButton("Refresh Market Prices", bar)
        self.refresh_prices_button.setProperty("variant", "primary")
        self.refresh_prices_button.clicked.connect(self.refresh_market_prices_requested.emit)
        bar_layout.addWidget(self.refresh_prices_button)

        layout.addWidget(bar)

        self.loot_view_stack = QStackedWidget(page)

        self.loot_table = QTableWidget(0, 8, self.loot_view_stack)
        self.loot_table.setIconSize(QSize(120, 34))
        self.loot_table.setHorizontalHeaderLabels(
            ["Crop", "Time", "Item", "Qty", "Scrap ($)", "Market Sell ($)", "Action", "Fix"]
        )
        self.loot_table.setAlternatingRowColors(True)
        self.loot_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.loot_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.loot_table.verticalHeader().setVisible(False)
        self.loot_table.horizontalHeader().setStretchLastSection(False)
        self.loot_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.loot_table.setColumnWidth(0, 136)
        self.loot_table.setColumnWidth(1, 74)
        self.loot_table.setColumnWidth(3, 52)
        self.loot_table.setColumnWidth(4, 96)
        self.loot_table.setColumnWidth(5, 110)
        self.loot_table.setColumnWidth(6, 86)
        self.loot_table.setColumnWidth(7, 122)
        self.loot_table.cellDoubleClicked.connect(self._on_loot_row_activated)
        self.loot_view_stack.addWidget(self.loot_table)

        self.loot_thumbnail_list = QListWidget(self.loot_view_stack)
        self.loot_thumbnail_list.setViewMode(QListView.ViewMode.IconMode)
        self.loot_thumbnail_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.loot_thumbnail_list.setMovement(QListView.Movement.Static)
        self.loot_thumbnail_list.setIconSize(QSize(260, 180))
        self.loot_thumbnail_list.setGridSize(QSize(290, 236))
        self.loot_thumbnail_list.setWordWrap(True)
        self.loot_thumbnail_list.setSpacing(10)
        self.loot_thumbnail_list.itemDoubleClicked.connect(
            self._on_loot_thumbnail_activated
        )
        self.loot_view_stack.addWidget(self.loot_thumbnail_list)

        layout.addWidget(self.loot_view_stack, stretch=1)

        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(6)

        hint = QLabel(
            "Tip: Double-click any item row or click Fix to correct an OCR misread and save a persistent OCR alias.",
            page,
        )
        hint.setProperty("role", "muted")
        footer_row.addWidget(hint, stretch=1)

        compact_btn_style = "padding: 1px 8px; font-size: 11px;"
        self.loot_view_detailed_button = QPushButton("Detailed", page)
        self.loot_view_detailed_button.setCheckable(True)
        self.loot_view_detailed_button.setChecked(True)
        self.loot_view_detailed_button.setFixedHeight(22)
        self.loot_view_detailed_button.setStyleSheet(compact_btn_style)
        self.loot_view_detailed_button.clicked.connect(
            lambda: self._set_loot_view_mode(0)
        )
        footer_row.addWidget(self.loot_view_detailed_button)

        self.loot_view_thumbnails_button = QPushButton("Thumbnails", page)
        self.loot_view_thumbnails_button.setCheckable(True)
        self.loot_view_thumbnails_button.setFixedHeight(22)
        self.loot_view_thumbnails_button.setStyleSheet(compact_btn_style)
        self.loot_view_thumbnails_button.clicked.connect(
            lambda: self._set_loot_view_mode(1)
        )
        footer_row.addWidget(self.loot_view_thumbnails_button)

        layout.addLayout(footer_row)
        return page

    def _on_loot_row_activated(self, row: int, _column: int) -> None:
        self.open_loot_correction_dialog(row)

    def open_loot_correction_dialog(self, row: int) -> bool:
        if row < 0 or row >= len(self._loot_entries):
            return False
        entry = self._loot_entries[row]
        if entry.kind == LootKind.CASH.value:
            return False

        dialog = LootCorrectionDialog(
            entry,
            catalog_names=self._catalog_names,
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            chosen_name = dialog.selected_item_name()
            if chosen_name:
                self.loot_correction_requested.emit(
                    row,
                    chosen_name,
                    dialog.selected_quantity(),
                    dialog.should_learn_alias(),
                )
                return True
        return False

    def _build_market_tab(self) -> QWidget:
        page = QWidget(self)
        root = QVBoxLayout(page)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Horizontal, page)

        left_pane = QWidget(splitter)
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 6, 0)
        left_layout.setSpacing(6)

        self.market_search_input = QLineEdit(left_pane)
        self.market_search_input.setPlaceholderText("Search items...")
        self.market_search_input.textChanged.connect(self._filter_market_items)
        self.market_search_input.returnPressed.connect(
            self._select_first_filtered_market_item
        )
        left_layout.addWidget(self.market_search_input)

        self.market_category_combo = QComboBox(left_pane)
        self.market_category_combo.addItem("All Categories", "")
        self.market_category_combo.installEventFilter(self._wheel_guard)
        self.market_category_combo.currentIndexChanged.connect(
            self._filter_market_items
        )
        left_layout.addWidget(self.market_category_combo)

        self.market_items_table = QTableWidget(0, 2, left_pane)
        self.market_items_table.setHorizontalHeaderLabels(["Item", "Min ($)"])
        self.market_items_table.setAlternatingRowColors(True)
        self.market_items_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.market_items_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.market_items_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.market_items_table.verticalHeader().setVisible(False)
        self.market_items_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.market_items_table.setColumnWidth(1, 92)
        self.market_items_table.itemSelectionChanged.connect(
            self._on_market_table_selection_changed
        )
        self.market_items_table.cellClicked.connect(
            self._on_market_table_cell_clicked
        )
        left_layout.addWidget(self.market_items_table, stretch=1)

        right_pane = QWidget(splitter)
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)

        header = QFrame(right_pane)
        header.setProperty("card", True)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(10, 8, 10, 8)
        header_layout.setSpacing(8)

        self.market_item_title_label = QLabel("Select an item", header)
        self.market_item_title_label.setProperty("role", "header")
        header_layout.addWidget(self.market_item_title_label)

        self.market_category_badge = QLabel("", header)
        self.market_category_badge.setProperty("role", "muted")
        header_layout.addWidget(self.market_category_badge)

        header_layout.addStretch(1)

        self.market_range_buttons: dict[str, QPushButton] = {}
        for key, label in (("24h", "24h"), ("7d", "7d"), ("30d", "30d"), ("all", "All")):
            btn = QPushButton(label, header)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setFixedWidth(48)
            btn.clicked.connect(
                lambda _checked=False, rk=key: self._set_market_range(rk)
            )
            self.market_range_buttons[key] = btn
            header_layout.addWidget(btn)

        self.market_refresh_button = QPushButton("Refresh Prices", header)
        self.market_refresh_button.clicked.connect(
            self.refresh_market_prices_requested.emit
        )
        header_layout.addWidget(self.market_refresh_button)
        right_layout.addWidget(header)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self.market_kpi_labels: dict[str, QLabel] = {}
        for key, title in (
            ("min", "Current Min"),
            ("avg", "Current Avg"),
            ("scrap", "Scrap Value"),
            ("change", "Period Change"),
        ):
            card = QFrame(right_pane)
            card.setProperty("card", True)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 6, 10, 6)
            card_layout.setSpacing(2)
            t_lbl = QLabel(title, card)
            t_lbl.setProperty("role", "muted")
            v_lbl = QLabel("--", card)
            v_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
            card_layout.addWidget(t_lbl)
            card_layout.addWidget(v_lbl)
            self.market_kpi_labels[key] = v_lbl
            kpi_row.addWidget(card, stretch=1)
        right_layout.addLayout(kpi_row)

        self.price_history_chart = PriceHistoryChartWidget(
            theme=self._theme,
            parent=right_pane,
        )
        right_layout.addWidget(self.price_history_chart, stretch=1)

        self.market_status_label = QLabel(
            "Price history: 0 items · 0 snapshots",
            right_pane,
        )
        self.market_status_label.setProperty("role", "muted")
        right_layout.addWidget(self.market_status_label)

        splitter.addWidget(left_pane)
        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([280, 760])

        root.addWidget(splitter, stretch=1)
        return page

    def set_market_items(
        self,
        items: Sequence[tuple[str, int, str]],
        *,
        distinct_history_items: int = 0,
        total_points: int = 0,
    ) -> None:
        self._market_items = list(items)
        categories = sorted({cat for _name, _min, cat in self._market_items if cat})
        current_cat = self.market_category_combo.currentData() or ""
        self._market_populating = True
        try:
            self.market_category_combo.clear()
            self.market_category_combo.addItem("All Categories", "")
            for cat in categories:
                label = cat.replace("_", " ").title()
                self.market_category_combo.addItem(label, cat)
            restore_idx = self.market_category_combo.findData(current_cat)
            self.market_category_combo.setCurrentIndex(max(0, restore_idx))
        finally:
            self._market_populating = False

        _set_if_changed(
            self.market_status_label,
            f"Price history: {distinct_history_items:,} items  ·  {total_points:,} snapshots",
        )
        self._filter_market_items()

    def _filter_market_items(self) -> None:
        if self._market_populating:
            return
        query = self.market_search_input.text().strip().lower()
        selected_cat = str(self.market_category_combo.currentData() or "").strip()
        filtered = [
            row
            for row in self._market_items
            if (not query or query in row[0].lower())
            and (not selected_cat or row[2] == selected_cat)
        ]
        self._market_filtered_items = filtered

        self._market_populating = True
        try:
            self.market_items_table.clearSelection()
            self.market_items_table.setCurrentCell(-1, -1)
            self.market_items_table.setRowCount(len(filtered))
            selected_row = -1
            for idx, (name, min_price, _cat) in enumerate(filtered):
                name_item = QTableWidgetItem(name)
                price_item = QTableWidgetItem(f"${min_price:,}" if min_price > 0 else "--")
                price_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                self.market_items_table.setItem(idx, 0, name_item)
                self.market_items_table.setItem(idx, 1, price_item)
                if name.lower() == self._market_selected_item.lower():
                    selected_row = idx
            if selected_row >= 0:
                self.market_items_table.selectRow(selected_row)
        finally:
            self._market_populating = False

    def _on_market_table_selection_changed(self) -> None:
        if self._market_populating:
            return
        row = self.market_items_table.currentRow()
        if row < 0 or row >= len(self._market_filtered_items):
            return
        item_name = self._market_filtered_items[row][0]
        self._market_selected_item = item_name
        self.market_item_selected.emit(item_name, self._market_range_key)

    def _on_market_table_cell_clicked(self, row: int, _col: int) -> None:
        if self._market_populating:
            return
        if row < 0 or row >= len(self._market_filtered_items):
            return
        item_name = self._market_filtered_items[row][0]
        self._market_selected_item = item_name
        self.market_item_selected.emit(item_name, self._market_range_key)

    def _select_first_filtered_market_item(self) -> None:
        if not self._market_filtered_items:
            return
        item_name = self._market_filtered_items[0][0]
        self._market_selected_item = item_name
        self._market_populating = True
        try:
            self.market_items_table.selectRow(0)
        finally:
            self._market_populating = False
        self.market_item_selected.emit(item_name, self._market_range_key)

    def _set_market_range(self, range_key: str) -> None:
        self._market_range_key = range_key
        for key, btn in self.market_range_buttons.items():
            btn.setChecked(key == range_key)
        if self._market_selected_item:
            self.market_item_selected.emit(self._market_selected_item, self._market_range_key)

    def open_market_item(self, item_name: str) -> None:
        cleaned = str(item_name or "").strip()
        if not cleaned:
            return
        self.tabs.setCurrentIndex(DASHBOARD_TAB_NAMES.index("Market"))
        self._market_selected_item = cleaned
        if self.market_search_input.text().strip():
            self.market_search_input.clear()
        if self.market_category_combo.currentIndex() != 0:
            self.market_category_combo.setCurrentIndex(0)
        self._filter_market_items()
        self.market_item_selected.emit(cleaned, self._market_range_key)

    def update_market_price_history(
        self,
        item_name: str,
        points: Sequence[PriceHistoryPoint],
        *,
        scrap_value: int = 0,
        category: str = "",
        range_key: str = "all",
    ) -> None:
        range_labels = {"24h": "24h", "7d": "7d", "30d": "30d", "all": "All"}
        r_label = range_labels.get(range_key, "All")
        _set_if_changed(self.market_item_title_label, item_name or "Select an item")
        cat_text = category.replace("_", " ").upper() if category else ""
        _set_if_changed(self.market_category_badge, cat_text)

        if points:
            latest = points[-1]
            first = points[0]
            _set_if_changed(self.market_kpi_labels["min"], f"${latest.min_price:,}")
            avg_txt = (
                f"${latest.avg_price:,}"
                if latest.avg_price is not None and latest.avg_price > 0
                else "--"
            )
            _set_if_changed(self.market_kpi_labels["avg"], avg_txt)
            if first.min_price > 0 and len(points) >= 2:
                pct = ((latest.min_price - first.min_price) / first.min_price) * 100.0
                _set_if_changed(self.market_kpi_labels["change"], f"{pct:+.1f}%")
            else:
                _set_if_changed(self.market_kpi_labels["change"], "--")
        else:
            _set_if_changed(self.market_kpi_labels["min"], "--")
            _set_if_changed(self.market_kpi_labels["avg"], "--")
            _set_if_changed(self.market_kpi_labels["change"], "--")

        _set_if_changed(
            self.market_kpi_labels["scrap"],
            f"${scrap_value:,}" if scrap_value > 0 else "--",
        )
        self.price_history_chart.set_data(
            item_name,
            points,
            scrap_value=scrap_value,
            range_label=r_label,
        )

    def _build_timers_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        presets_group = QGroupBox("1-Click Presets", page)
        presets_layout = QHBoxLayout(presets_group)
        presets_layout.setSpacing(8)
        for preset_key, label in _TIMER_PRESET_BUTTONS:
            btn = QPushButton(label, presets_group)
            btn.clicked.connect(
                lambda _checked=False, pk=preset_key: self.preset_timer_requested.emit(pk)
            )
            self.preset_buttons[preset_key] = btn
            presets_layout.addWidget(btn)
        layout.addWidget(presets_group)

        mid_row = QHBoxLayout()
        mid_row.setSpacing(10)

        custom_group = QGroupBox("Custom Timer Builder", page)
        custom_layout = QHBoxLayout(custom_group)
        custom_layout.setSpacing(8)

        self.custom_timer_name_input = QLineEdit(custom_group)
        self.custom_timer_name_input.setPlaceholderText("Timer name (e.g. Speed Boost)")
        custom_layout.addWidget(self.custom_timer_name_input, stretch=2)

        self.custom_timer_minutes_spin = QSpinBox(custom_group)
        self.custom_timer_minutes_spin.setRange(0, 1440)
        self.custom_timer_minutes_spin.setValue(30)
        self.custom_timer_minutes_spin.setSuffix("m")
        self._guard_wheel(self.custom_timer_minutes_spin)
        custom_layout.addWidget(self.custom_timer_minutes_spin)

        self.custom_timer_seconds_spin = QSpinBox(custom_group)
        self.custom_timer_seconds_spin.setRange(0, 59)
        self.custom_timer_seconds_spin.setValue(0)
        self.custom_timer_seconds_spin.setSuffix("s")
        self._guard_wheel(self.custom_timer_seconds_spin)
        custom_layout.addWidget(self.custom_timer_seconds_spin)

        self.custom_timer_category_combo = QComboBox(custom_group)
        self.custom_timer_category_combo.addItems(
            ["custom", "boost", "buff", "outpost_attack", "boss_cycle"]
        )
        self._guard_wheel(self.custom_timer_category_combo)
        custom_layout.addWidget(self.custom_timer_category_combo)

        self.add_custom_timer_button = QPushButton("Add Timer", custom_group)
        self.add_custom_timer_button.setProperty("variant", "primary")
        self.add_custom_timer_button.clicked.connect(self._on_add_custom_timer)
        custom_layout.addWidget(self.add_custom_timer_button)

        mid_row.addWidget(custom_group, stretch=3)

        alerts_group = QGroupBox("Warning Thresholds && Audio", page)
        alerts_layout = QHBoxLayout(alerts_group)
        alerts_layout.setSpacing(8)

        self.warn_5m_checkbox = QCheckBox("5m", alerts_group)
        self.warn_5m_checkbox.setChecked(True)
        self.warn_1m_checkbox = QCheckBox("1m", alerts_group)
        self.warn_1m_checkbox.setChecked(True)
        self.warn_expired_checkbox = QCheckBox("Expired", alerts_group)
        self.warn_expired_checkbox.setChecked(True)
        for cb in (self.warn_5m_checkbox, self.warn_1m_checkbox, self.warn_expired_checkbox):
            cb.toggled.connect(self._emit_timer_thresholds)
            alerts_layout.addWidget(cb)

        self.mute_audio_checkbox = QCheckBox("Mute Audio", alerts_group)
        self.mute_audio_checkbox.toggled.connect(self._on_mute_toggled)
        alerts_layout.addWidget(self.mute_audio_checkbox)

        self.test_audio_button = QPushButton("Test Chime", alerts_group)
        self.test_audio_button.clicked.connect(self.test_audio_requested.emit)
        alerts_layout.addWidget(self.test_audio_button)

        mid_row.addWidget(alerts_group, stretch=2)
        layout.addLayout(mid_row)

        self.timer_alert_banner = QLabel("Next-expiring timer syncs live to Mini HUD Overlay.", page)
        self.timer_alert_banner.setProperty("role", "secondary")
        layout.addWidget(self.timer_alert_banner)

        self.timers_table = QTableWidget(0, 5, page)
        self.timers_table.setHorizontalHeaderLabels(
            ["Timer", "Category", "Remaining", "Status", "Controls"]
        )
        self.timers_table.setAlternatingRowColors(True)
        self.timers_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.timers_table.verticalHeader().setVisible(False)
        self.timers_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.timers_table.setColumnWidth(1, 120)
        self.timers_table.setColumnWidth(2, 110)
        self.timers_table.setColumnWidth(3, 120)
        self.timers_table.setColumnWidth(4, 170)
        layout.addWidget(self.timers_table, stretch=1)
        return page

    def _on_add_custom_timer(self) -> None:
        name = self.custom_timer_name_input.text().strip() or "Custom Timer"
        total_seconds = (
            self.custom_timer_minutes_spin.value() * 60
            + self.custom_timer_seconds_spin.value()
        )
        if total_seconds <= 0:
            total_seconds = 60
        category = self.custom_timer_category_combo.currentText().strip() or "custom"
        self.custom_timer_requested.emit(name, float(total_seconds), category)
        self.custom_timer_name_input.clear()

    def _on_mute_toggled(self, muted: bool) -> None:
        if not self._loading_settings:
            self.timer_mute_changed.emit(bool(muted))

    def _emit_timer_thresholds(self) -> None:
        if not self._loading_settings:
            self.timer_thresholds_changed.emit(
                {
                    "5m": self.warn_5m_checkbox.isChecked(),
                    "1m": self.warn_1m_checkbox.isChecked(),
                    "expired": self.warn_expired_checkbox.isChecked(),
                }
            )

    def _build_history_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        bar = QFrame(page)
        bar.setProperty("card", True)
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(10, 8, 10, 8)
        bar_layout.setSpacing(8)

        bar_layout.addWidget(QLabel("Tag Filter:", bar))
        self.history_tag_filter = QComboBox(bar)
        self.history_tag_filter.addItem("All Tags", "")
        self.history_tag_filter.setMinimumWidth(160)
        self.history_tag_filter.currentIndexChanged.connect(self._on_history_filter_changed)
        self._guard_wheel(self.history_tag_filter)
        bar_layout.addWidget(self.history_tag_filter)

        self.history_refresh_button = QPushButton("Refresh", bar)
        self.history_refresh_button.clicked.connect(self.history_refresh_requested.emit)
        bar_layout.addWidget(self.history_refresh_button)

        bar_layout.addStretch(1)

        self.export_sessions_csv_button = QPushButton("Export Sessions CSV", bar)
        self.export_sessions_csv_button.setProperty("variant", "primary")
        self.export_sessions_csv_button.clicked.connect(
            self.export_sessions_csv_requested.emit
        )
        bar_layout.addWidget(self.export_sessions_csv_button)

        self.export_loot_csv_button = QPushButton("Export Selected Loot CSV", bar)
        self.export_loot_csv_button.clicked.connect(self._on_export_selected_loot_csv)
        bar_layout.addWidget(self.export_loot_csv_button)

        self.delete_session_button = QPushButton("Delete Session", bar)
        self.delete_session_button.setProperty("variant", "danger")
        self.delete_session_button.clicked.connect(self._on_delete_selected_session)
        bar_layout.addWidget(self.delete_session_button)

        layout.addWidget(bar)

        splitter = QSplitter(Qt.Orientation.Vertical, page)

        self.history_table = QTableWidget(0, 10, splitter)
        self.history_table.setHorizontalHeaderLabels(
            [
                "ID",
                "Started",
                "Duration",
                "Tag",
                "Level",
                "Net EXP",
                "EXP / hr",
                "Cash",
                "Scrap / Market",
                "Deaths",
            ]
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setItemDelegate(_RoomyCellDelegate(self.history_table))
        sessions_header = self.history_table.horizontalHeader()
        sessions_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        sessions_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for col, width in (
            (0, 54),
            (1, 145),
            (2, 86),
            (4, 82),
            (5, 100),
            (6, 96),
            (7, 92),
            (8, 164),
            (9, 64),
        ):
            self.history_table.setColumnWidth(col, width)
        self.history_table.itemSelectionChanged.connect(self._on_history_selection_changed)
        splitter.addWidget(self.history_table)

        detail_widget = QWidget(splitter)
        detail_layout = QVBoxLayout(detail_widget)
        detail_layout.setContentsMargins(0, 4, 0, 0)
        detail_layout.setSpacing(6)

        self.history_detail_label = QLabel("Select a saved session to inspect chart and loot log.", detail_widget)
        self.history_detail_label.setProperty("role", "secondary")
        detail_layout.addWidget(self.history_detail_label)

        detail_split = QSplitter(Qt.Orientation.Horizontal, detail_widget)

        self.history_chart = PerformanceChartWidget(
            theme=self._theme,
            title="HISTORICAL SESSION TELEMETRY",
            parent=detail_split,
        )
        detail_split.addWidget(self.history_chart)

        self.history_loot_table = QTableWidget(0, 5, detail_split)
        self.history_loot_table.setHorizontalHeaderLabels(
            ["Item", "Qty", "Scrap", "Market", "Action"]
        )
        self.history_loot_table.setAlternatingRowColors(True)
        self.history_loot_table.verticalHeader().setVisible(False)
        loot_header = self.history_loot_table.horizontalHeader()
        loot_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        loot_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in (
            (1, 56),
            (2, 96),
            (3, 96),
            (4, 90),
        ):
            self.history_loot_table.setColumnWidth(col, width)
        detail_split.addWidget(self.history_loot_table)
        detail_split.setSizes([540, 480])

        detail_layout.addWidget(detail_split, stretch=1)
        splitter.addWidget(detail_widget)
        splitter.setSizes([260, 320])

        layout.addWidget(splitter, stretch=1)
        return page

    def _on_history_filter_changed(self) -> None:
        tag = str(self.history_tag_filter.currentData() or "")
        self.history_tag_filter_changed.emit(tag)

    def _on_history_selection_changed(self) -> None:
        sid = self.selected_history_session_id()
        if sid is not None:
            self.history_session_selected.emit(sid)

    def _on_export_selected_loot_csv(self) -> None:
        sid = self.selected_history_session_id()
        if sid is not None:
            self.export_loot_csv_requested.emit(sid)

    def _on_delete_selected_session(self) -> None:
        sid = self.selected_history_session_id()
        if sid is not None:
            self.delete_session_requested.emit(sid)

    def _build_calibrate_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)

        status_bar = QHBoxLayout()
        status_bar.setContentsMargins(4, 0, 4, 0)
        status_bar.setSpacing(8)

        self.window_status_label = QLabel("DF1 Window: Waiting for Dead Frontier client...", page)
        self.window_status_label.setProperty("role", "muted")
        status_bar.addWidget(self.window_status_label, stretch=1)

        self.tutorial_button = QPushButton("Tutorial", page)
        self.tutorial_button.setFlat(True)
        self.tutorial_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tutorial_button.clicked.connect(self.tutorial_requested.emit)
        status_bar.addWidget(self.tutorial_button)

        self.calibrate_advanced_toggle = QPushButton("Advanced +", page)
        self.calibrate_advanced_toggle.setCheckable(True)
        self.calibrate_advanced_toggle.setFlat(True)
        self.calibrate_advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.calibrate_advanced_toggle.toggled.connect(self._on_toggle_calibrate_advanced)
        status_bar.addWidget(self.calibrate_advanced_toggle)
        layout.addLayout(status_bar)

        self.calibrator = VisualCalibratorWidget(theme=self._theme, parent=page)
        self.calibrator.regions_changed.connect(self.regions_changed.emit)
        layout.addWidget(self.calibrator, stretch=1)

        self.calibrate_advanced_drawer = QFrame(page)
        self.calibrate_advanced_drawer.setProperty("card", True)
        adv_layout = QVBoxLayout(self.calibrate_advanced_drawer)
        adv_layout.setContentsMargins(10, 8, 10, 8)
        adv_layout.setSpacing(8)

        win_row = QHBoxLayout()
        win_row.setSpacing(8)

        self.outpost_mode_checkbox = QCheckBox("Outpost Sidebar Mode", self.calibrate_advanced_drawer)
        self.outpost_mode_checkbox.toggled.connect(self._on_outpost_mode_toggled)
        win_row.addWidget(self.outpost_mode_checkbox)
        win_row.addStretch(1)

        self.detect_window_button = QPushButton("Detect DF1", self.calibrate_advanced_drawer)
        self.detect_window_button.clicked.connect(self.detect_window_requested.emit)
        win_row.addWidget(self.detect_window_button)

        self.borderless_button = QPushButton("1-Click Borderless", self.calibrate_advanced_drawer)
        self.borderless_button.clicked.connect(self.borderless_requested.emit)
        win_row.addWidget(self.borderless_button)

        self.restore_borderless_button = QPushButton("Restore Window", self.calibrate_advanced_drawer)
        self.restore_borderless_button.clicked.connect(self.restore_borderless_requested.emit)
        win_row.addWidget(self.restore_borderless_button)

        self.calibrate_loot_snapshot_button = QPushButton("Test Loot (Alt+Shift+F)", self.calibrate_advanced_drawer)
        self.calibrate_loot_snapshot_button.clicked.connect(
            self.manual_loot_snapshot_requested.emit
        )
        win_row.addWidget(self.calibrate_loot_snapshot_button)

        self.toggle_ocr_log_button = QPushButton("Show OCR Debug Log", self.calibrate_advanced_drawer)
        self.toggle_ocr_log_button.setCheckable(True)
        self.toggle_ocr_log_button.toggled.connect(self._on_toggle_ocr_log)
        win_row.addWidget(self.toggle_ocr_log_button)
        adv_layout.addLayout(win_row)

        self.ocr_debug_log = QPlainTextEdit(self.calibrate_advanced_drawer)
        self.ocr_debug_log.setReadOnly(True)
        self.ocr_debug_log.setMaximumBlockCount(250)
        self.ocr_debug_log.setMaximumHeight(130)
        self.ocr_debug_log.setPlaceholderText("Raw OCR lines and capture events will appear here...")
        self.ocr_debug_log.setVisible(False)
        adv_layout.addWidget(self.ocr_debug_log)

        self.calibrate_advanced_drawer.setVisible(False)
        layout.addWidget(self.calibrate_advanced_drawer)
        return page

    def _on_toggle_calibrate_advanced(self, expanded: bool) -> None:
        flag = bool(expanded)
        self.calibrate_advanced_drawer.setVisible(flag)
        self.calibrator.advanced_panel.setVisible(flag)
        self.calibrate_advanced_toggle.setText("Advanced -" if flag else "Advanced +")

    def _on_outpost_mode_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.outpost_mode_changed.emit(bool(checked))

    def _on_toggle_ocr_log(self, expanded: bool) -> None:
        self.ocr_debug_log.setVisible(bool(expanded))
        self.toggle_ocr_log_button.setText(
            "Hide OCR Debug Log" if expanded else "Show OCR Debug Log"
        )

    def _build_settings_tab(self) -> QWidget:
        scroll = QScrollArea(self)
        self.settings_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget(scroll)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 12, 12, 16)
        layout.setSpacing(12)

        appearance_group = QGroupBox("Appearance && Opacity", container)
        app_form = QFormLayout(appearance_group)
        app_form.setSpacing(10)

        theme_row = QHBoxLayout()
        self.theme_combo = QComboBox(appearance_group)
        for palette in list_themes():
            self.theme_combo.addItem(palette.display_name, palette.id)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)
        theme_row.addWidget(self.theme_combo)

        self.theme_description_label = QLabel(self._theme.description, appearance_group)
        self.theme_description_label.setProperty("role", "muted")
        self.theme_description_label.setWordWrap(True)
        theme_row.addWidget(self.theme_description_label, stretch=1)
        app_form.addRow("Theme:", theme_row)

        self.overlay_opacity_slider, self.overlay_opacity_value_label, ov_op_row = (
            self._build_percent_slider(
                appearance_group,
                minimum=25,
                maximum=100,
                initial=int(round(DEFAULT_OVERLAY_OPACITY * 100)),
                on_change=self._on_overlay_opacity_slider,
            )
        )
        app_form.addRow("Overlay Opacity (25%–100%):", ov_op_row)

        self.dashboard_opacity_slider, self.dashboard_opacity_value_label, dash_op_row = (
            self._build_percent_slider(
                appearance_group,
                minimum=60,
                maximum=100,
                initial=int(round(DEFAULT_DASHBOARD_OPACITY * 100)),
                on_change=self._on_dashboard_opacity_slider,
            )
        )
        app_form.addRow("Dashboard Opacity (60%–100%):", dash_op_row)

        self.overlay_scale_slider, self.overlay_scale_value_label, scale_row = (
            self._build_percent_slider(
                appearance_group,
                minimum=75,
                maximum=150,
                initial=int(round(DEFAULT_OVERLAY_SCALE * 100)),
                on_change=self._on_overlay_scale_slider,
            )
        )
        app_form.addRow("Overlay Scale (75%–150%):", scale_row)

        layout.addWidget(appearance_group)

        overlay_group = QGroupBox("Mini HUD Overlay Rows && Behavior", container)
        self.overlay_group = overlay_group
        ov_layout = QVBoxLayout(overlay_group)
        ov_layout.setSpacing(8)

        row_grid = QGridLayout()
        row_grid.setSpacing(8)
        for idx, row_key in enumerate(OVERLAY_ROW_KEYS):
            cb = QCheckBox(
                OVERLAY_ROW_LABELS.get(row_key, row_key).replace("&", "&&"), overlay_group
            )
            cb.setChecked(True)
            cb.toggled.connect(
                lambda checked, rk=row_key: self._on_overlay_row_toggled(rk, checked)
            )
            self.overlay_row_checkboxes[row_key] = cb
            row_grid.addWidget(cb, idx // 3, idx % 3)
        ov_layout.addLayout(row_grid)

        behavior_row = QHBoxLayout()
        behavior_row.setSpacing(16)
        self.overlay_lock_checkbox = QCheckBox(
            "Lock Overlay (Click-Through over Dead Frontier)", overlay_group
        )
        self.overlay_lock_checkbox.setChecked(True)
        self.overlay_lock_checkbox.toggled.connect(self._on_overlay_lock_toggled)
        behavior_row.addWidget(self.overlay_lock_checkbox)

        self.auto_hide_checkbox = QCheckBox(
            "Auto-Hide Overlay when DF1 is Unfocused", overlay_group
        )
        self.auto_hide_checkbox.setChecked(False)
        self.auto_hide_checkbox.toggled.connect(self._on_auto_hide_toggled)
        behavior_row.addWidget(self.auto_hide_checkbox)
        behavior_row.addStretch(1)
        ov_layout.addLayout(behavior_row)

        layout.addWidget(overlay_group)

        market_group = QGroupBox("Market Valuation && Capture", container)
        market_form = QFormLayout(market_group)
        market_form.setSpacing(10)

        self.trade_zone_combo = QComboBox(market_group)
        seen_zones: set[str] = set()
        for zone_key, display_label in TRADE_ZONE_DISPLAY_ORDER:
            if zone_key in TRADE_ZONES:
                self.trade_zone_combo.addItem(display_label, zone_key)
                seen_zones.add(zone_key)
        for zone_key in TRADE_ZONES:
            if zone_key not in seen_zones:
                self.trade_zone_combo.addItem(zone_key, zone_key)
        self.trade_zone_combo.currentIndexChanged.connect(self._on_trade_zone_changed)
        market_form.addRow("Trade Zone:", self.trade_zone_combo)

        snapshot_row = QHBoxLayout()
        snapshot_row.setSpacing(8)
        self.snapshot_status_label = QLabel("0 items cached · click Sync Now", market_group)
        self.snapshot_status_label.setProperty("role", "muted")
        self.snapshot_status_label.setWordWrap(True)
        snapshot_row.addWidget(self.snapshot_status_label, 1)
        self.sync_snapshot_button = QPushButton("Sync Now", market_group)
        self.sync_snapshot_button.setFixedWidth(92)
        self.sync_snapshot_button.clicked.connect(self.sync_price_snapshot_requested.emit)
        snapshot_row.addWidget(self.sync_snapshot_button)
        market_form.addRow("Price Snapshot:", snapshot_row)

        self.live_market_checkbox = QCheckBox(
            "Enable Live DFProfiler Market Lookups (cached, >=1.5s throttle, 429 cooldown safe)",
            market_group,
        )
        self.live_market_checkbox.setChecked(True)
        self.live_market_checkbox.toggled.connect(self._on_live_market_toggled)
        market_form.addRow("Live Pricing:", self.live_market_checkbox)

        self.min_loot_take_spin = QSpinBox(market_group)
        self.min_loot_take_spin.setRange(0, 10_000_000)
        self.min_loot_take_spin.setSingleStep(1_000)
        self.min_loot_take_spin.setPrefix("$")
        self.min_loot_take_spin.setValue(10_000)
        self.min_loot_take_spin.valueChanged.connect(
            lambda val: None if self._loading_settings else self.min_loot_take_value_changed.emit(int(val))
        )
        self._guard_wheel(self.min_loot_take_spin)
        market_form.addRow("Min Take Value:", self.min_loot_take_spin)

        self.poll_interval_spinbox = QDoubleSpinBox(market_group)
        self.poll_interval_spinbox.setRange(0.25, 5.0)
        self.poll_interval_spinbox.setSingleStep(0.25)
        self.poll_interval_spinbox.setDecimals(2)
        self.poll_interval_spinbox.setSuffix(" s")
        self.poll_interval_spinbox.setValue(1.0)
        self.poll_interval_spinbox.valueChanged.connect(self._on_poll_interval_changed)
        self._guard_wheel(self.poll_interval_spinbox)
        market_form.addRow("OCR Polling Interval:", self.poll_interval_spinbox)

        exp_win_row = QHBoxLayout()
        exp_win_row.setSpacing(10)
        exp_win_row.addWidget(QLabel("Live (s):", market_group))
        self.live_window_spinbox = QSpinBox(market_group)
        self.live_window_spinbox.setRange(10, 300)
        self.live_window_spinbox.setSingleStep(10)
        self.live_window_spinbox.setSuffix(" s")
        self.live_window_spinbox.setValue(60)
        self.live_window_spinbox.valueChanged.connect(self._on_live_window_changed)
        self._guard_wheel(self.live_window_spinbox)
        exp_win_row.addWidget(self.live_window_spinbox)

        exp_win_row.addWidget(QLabel("Moving Avg (s):", market_group))
        self.rolling_window_spinbox = QSpinBox(market_group)
        self.rolling_window_spinbox.setRange(60, 1800)
        self.rolling_window_spinbox.setSingleStep(30)
        self.rolling_window_spinbox.setSuffix(" s")
        self.rolling_window_spinbox.setValue(300)
        self.rolling_window_spinbox.valueChanged.connect(self._on_rolling_window_changed)
        self._guard_wheel(self.rolling_window_spinbox)
        exp_win_row.addWidget(self.rolling_window_spinbox)
        exp_win_row.addStretch(1)
        market_form.addRow("EXP/hr Windows:", exp_win_row)

        loot_key_row = QHBoxLayout()
        self.loot_key_input = HotkeyCaptureEdit(
            "F", require_modifier=False, single_key_only=True, parent=market_group
        )
        self.loot_key_input.setMaximumWidth(100)
        self.loot_key_input.hotkey_recorded.connect(lambda _k: self._on_loot_key_changed())
        self.loot_key_input.editingFinished.connect(self._on_loot_key_changed)
        self.loot_key_input.validation_error.connect(self._show_hotkey_error)
        loot_key_row.addWidget(self.loot_key_input)

        self.save_crops_checkbox = QCheckBox(
            "Save Loot Popup Crop Thumbnails", market_group
        )
        self.save_crops_checkbox.setChecked(True)
        self.save_crops_checkbox.toggled.connect(self._on_save_crops_toggled)
        loot_key_row.addWidget(self.save_crops_checkbox)
        loot_key_row.addStretch(1)
        market_form.addRow("Loot Search Key:", loot_key_row)

        self.auto_session_checkbox = QCheckBox(
            "Auto-Start New Session on Inner City Entry / Stop in Outpost",
            market_group,
        )
        self.auto_session_checkbox.setChecked(True)
        self.auto_session_checkbox.toggled.connect(self._on_auto_session_toggled)
        market_form.addRow("Session Automation:", self.auto_session_checkbox)

        layout.addWidget(market_group)

        hotkey_group = QGroupBox("Global Hotkeys  (Click any box to record)", container)
        hotkey_form = QFormLayout(hotkey_group)
        hotkey_form.setSpacing(8)
        for action_key in HOTKEY_ACTION_ORDER:
            edit = HotkeyCaptureEdit(
                DEFAULT_HOTKEYS[action_key],
                require_modifier=True,
                single_key_only=False,
                parent=hotkey_group,
            )
            edit.setMaximumWidth(260)
            edit.hotkey_recorded.connect(
                lambda combo, ak=action_key: self._on_hotkey_recorded(ak, combo)
            )
            edit.validation_error.connect(self._show_hotkey_error)
            self.hotkey_inputs[action_key] = edit
            hotkey_form.addRow(f"{HOTKEY_ACTION_LABELS[action_key]}:", edit)

        hk_btn_row = QHBoxLayout()
        self.apply_hotkeys_button = QPushButton("Apply Hotkeys", hotkey_group)
        self.apply_hotkeys_button.setProperty("variant", "primary")
        self.apply_hotkeys_button.clicked.connect(self._on_apply_hotkeys)
        hk_btn_row.addWidget(self.apply_hotkeys_button)

        self.reset_hotkeys_button = QPushButton("Reset Defaults", hotkey_group)
        self.reset_hotkeys_button.clicked.connect(self._on_reset_default_hotkeys)
        hk_btn_row.addWidget(self.reset_hotkeys_button)

        self.hotkey_status_label = QLabel("All hotkeys ready.", hotkey_group)
        self.hotkey_status_label.setProperty("role", "muted")
        hk_btn_row.addWidget(self.hotkey_status_label, stretch=1)
        hotkey_form.addRow("", hk_btn_row)

        layout.addWidget(hotkey_group)

        diag_group = QGroupBox("Diagnostics && Support", container)
        diag_layout = QVBoxLayout(diag_group)
        diag_layout.setSpacing(6)
        diag_note = QLabel(
            f"DF Companion v{__version__} — Exports stay local and automatically scrub your Windows username and file paths.",
            diag_group,
        )
        diag_note.setProperty("role", "muted")
        diag_note.setWordWrap(True)
        diag_layout.addWidget(diag_note)

        self.disclaimer_label = QLabel(
            "Unofficial tool — use at your own risk. Dead Frontier no longer formally "
            "approves player-made scripts/tools; DF Companion only captures screen pixels "
            "with zero automated actions.",
            diag_group,
        )
        self.disclaimer_label.setProperty("role", "muted")
        self.disclaimer_label.setWordWrap(True)
        diag_layout.addWidget(self.disclaimer_label)

        self.bug_report_include_crop_checkbox = QCheckBox(
            "Include last loot popup crop image in bug report", diag_group
        )
        self.bug_report_include_crop_checkbox.setChecked(False)
        diag_layout.addWidget(self.bug_report_include_crop_checkbox)

        diag_btn_row = QHBoxLayout()
        diag_btn_row.setSpacing(8)
        self.send_bug_report_button = QPushButton("Send Bug Report", diag_group)
        self.send_bug_report_button.setProperty("variant", "primary")
        self.send_bug_report_button.clicked.connect(
            self.send_bug_report_dialog_requested.emit
        )
        diag_btn_row.addWidget(self.send_bug_report_button)

        self.export_bug_report_button = QPushButton("Export Bug Report (.zip)", diag_group)
        self.export_bug_report_button.clicked.connect(self._on_export_bug_report_clicked)
        diag_btn_row.addWidget(self.export_bug_report_button)

        self.open_bug_issue_button = QPushButton("Open GitHub Issues", diag_group)
        self.open_bug_issue_button.clicked.connect(self.open_bug_issue_requested.emit)
        diag_btn_row.addWidget(self.open_bug_issue_button)
        diag_btn_row.addStretch(1)
        diag_layout.addLayout(diag_btn_row)

        self.bug_report_status_label = QLabel(
            "Ready to export a sanitized diagnostic bundle.", diag_group
        )
        self.bug_report_status_label.setProperty("role", "muted")
        self.bug_report_status_label.setWordWrap(True)
        diag_layout.addWidget(self.bug_report_status_label)
        layout.addWidget(diag_group)

        layout.addStretch(1)

        for widget in (
            self.theme_combo,
            self.trade_zone_combo,
            self.overlay_opacity_slider,
            self.dashboard_opacity_slider,
            self.overlay_scale_slider,
        ):
            self._guard_wheel(widget)

        scroll.setWidget(container)
        return scroll

    def _on_export_bug_report_clicked(self) -> None:
        checkbox = getattr(self, "bug_report_include_crop_checkbox", None)
        include_crop = checkbox.isChecked() if checkbox is not None else False
        self.export_bug_report_requested.emit(include_crop)

    def ocr_debug_lines(self, limit: int = 200) -> list[str]:
        log_widget = getattr(self, "ocr_debug_log", None)
        if log_widget is None:
            return []
        lines = log_widget.toPlainText().splitlines()
        return lines[-limit:] if limit > 0 else []

    def set_bug_report_status(self, message: str) -> None:
        lbl = getattr(self, "bug_report_status_label", None)
        if lbl is not None:
            lbl.setText(str(message))

    def _guard_wheel(self, widget: QWidget) -> None:
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        widget.installEventFilter(self._wheel_guard)

    @staticmethod
    def _build_percent_slider(
        parent: QWidget,
        *,
        minimum: int,
        maximum: int,
        initial: int,
        on_change,
    ) -> tuple[QSlider, QLabel, QHBoxLayout]:
        row = QHBoxLayout()
        row.setSpacing(10)
        slider = QSlider(Qt.Orientation.Horizontal, parent)
        slider.setRange(minimum, maximum)
        slider.setValue(initial)
        value_label = QLabel(f"{initial}%", parent)
        value_label.setMinimumWidth(46)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        slider.valueChanged.connect(on_change)
        row.addWidget(slider, stretch=1)
        row.addWidget(value_label)
        return slider, value_label, row

    def _on_theme_combo_changed(self, _index: int) -> None:
        theme_id = str(self.theme_combo.currentData() or DEFAULT_THEME_ID)
        palette = get_theme(theme_id)
        self.theme_description_label.setText(palette.description)
        if not self._loading_settings:
            self.theme_selected.emit(theme_id)

    def _on_overlay_opacity_slider(self, value: int) -> None:
        self.overlay_opacity_value_label.setText(f"{value}%")
        if not self._loading_settings:
            self.overlay_opacity_changed.emit(round(value / 100.0, 2))

    def _on_dashboard_opacity_slider(self, value: int) -> None:
        self.dashboard_opacity_value_label.setText(f"{value}%")
        if not self._loading_settings:
            self.dashboard_opacity_changed.emit(round(value / 100.0, 2))

    def _on_overlay_scale_slider(self, value: int) -> None:
        self.overlay_scale_value_label.setText(f"{value}%")
        if not self._loading_settings:
            self.overlay_scale_changed.emit(round(value / 100.0, 2))

    def set_base_xp_visible(self, visible: bool) -> None:
        self._base_xp_card.setVisible(bool(visible))

    def _on_overlay_row_toggled(self, row_key: str, checked: bool) -> None:
        if row_key == "base_xp_rate":
            self.set_base_xp_visible(bool(checked))
        if not self._loading_settings:
            self.overlay_row_toggled.emit(row_key, bool(checked))

    def _on_overlay_lock_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.overlay_lock_toggled.emit(bool(checked))

    def _on_auto_hide_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.auto_hide_changed.emit(bool(checked))

    def _on_auto_session_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.auto_session_changed.emit(bool(checked))

    def _on_trade_zone_changed(self, _index: int) -> None:
        zone = str(self.trade_zone_combo.currentData() or "Outpost Zone")
        if not self._loading_settings:
            self.trade_zone_changed.emit(zone)

    def set_snapshot_status(
        self,
        item_count: int,
        last_updated: Optional[float],
        trade_zone: str,
        *,
        syncing: bool = False,
    ) -> None:
        zone = str(trade_zone or "Outpost Zone").strip() or "Outpost Zone"
        if syncing:
            self.snapshot_status_label.setText(f"Syncing {zone} snapshot...")
            self.sync_snapshot_button.setEnabled(False)
            return
        self.sync_snapshot_button.setEnabled(True)
        count = max(0, int(item_count))
        if count > 0 and last_updated is not None:
            age_s = max(0.0, datetime.now().timestamp() - float(last_updated))
            if age_s < 60:
                age_text = "just now"
            elif age_s < 3600:
                age_text = f"{int(age_s // 60)}m ago"
            elif age_s < 86400:
                age_text = f"{int(age_s // 3600)}h ago"
            else:
                age_text = datetime.fromtimestamp(float(last_updated)).strftime("%Y-%m-%d %H:%M")
            self.snapshot_status_label.setText(
                f"{count:,} items cached ({zone}) · updated {age_text}"
            )
        elif count > 0:
            self.snapshot_status_label.setText(f"{count:,} items cached ({zone})")
        else:
            self.snapshot_status_label.setText(
                f"0 items cached ({zone}) · click Sync Now"
            )

    def _on_live_market_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.live_market_lookup_changed.emit(bool(checked))

    def _on_poll_interval_changed(self, value: float) -> None:
        if not self._loading_settings:
            self.poll_interval_changed.emit(float(value))

    def _on_live_window_changed(self, value: int) -> None:
        if not self._loading_settings:
            self.live_window_changed.emit(int(value))

    def _on_rolling_window_changed(self, value: int) -> None:
        if not self._loading_settings:
            self.rolling_window_changed.emit(int(value))

    def _on_loot_key_changed(self) -> None:
        key = self.loot_key_input.text().strip().upper() or "F"
        self.loot_key_input.setText(key)
        if not self._loading_settings:
            self.loot_key_changed.emit(key)

    def _on_save_crops_toggled(self, checked: bool) -> None:
        if not self._loading_settings:
            self.save_crops_changed.emit(bool(checked))

    def _show_hotkey_error(self, message: str) -> None:
        self.hotkey_status_label.setText(f"Error: {message}")
        self.hotkey_status_label.setStyleSheet(f"color: {self._theme.accent_danger}; font-weight: 700;")

    def _on_hotkey_recorded(self, action_key: str, combo: str) -> None:
        norm = combo.strip().upper()
        for other_key, other_edit in self.hotkey_inputs.items():
            if other_key == action_key:
                continue
            if other_edit.text().strip().upper() == norm:
                self._show_hotkey_error(
                    f"Conflict: {combo} is already assigned to {HOTKEY_ACTION_LABELS[other_key]}."
                )
                return
        self.hotkey_status_label.setStyleSheet(f"color: {self._theme.accent_boost}; font-weight: 600;")
        self.hotkey_status_label.setText(f"Updated {HOTKEY_ACTION_LABELS[action_key]} → {combo}")
        self._on_apply_hotkeys()

    def _on_reset_default_hotkeys(self) -> None:
        for action_key, edit in self.hotkey_inputs.items():
            edit.setText(DEFAULT_HOTKEYS[action_key])
        self._on_apply_hotkeys()

    def _on_apply_hotkeys(self) -> None:
        seen: dict[str, str] = {}
        bindings: dict[str, str] = {}
        for action, edit in self.hotkey_inputs.items():
            combo = edit.text().strip()
            try:
                parse_hotkey_string(combo)
            except ValueError as exc:
                self._show_hotkey_error(f"{HOTKEY_ACTION_LABELS[action]}: {exc}")
                return
            key = combo.upper()
            if key in seen:
                self._show_hotkey_error(
                    f"Duplicate shortcut {combo} ({HOTKEY_ACTION_LABELS[seen[key]]} & {HOTKEY_ACTION_LABELS[action]})."
                )
                return
            seen[key] = action
            bindings[action] = combo
        self.hotkey_status_label.setStyleSheet("")
        self.hotkeys_applied.emit(bindings)

    @property
    def theme_id(self) -> str:
        return self._theme.id

    @property
    def dashboard_opacity(self) -> float:
        return self._dashboard_opacity

    def _apply_theme_and_opacity(self) -> None:
        self._badge_styles_by_action = {
            action.value: _badge_style_for_action(action.value, self._theme)
            for action in ValuationAction
        }
        self.setStyleSheet(
            build_dashboard_qss(self._theme, opacity=self._dashboard_opacity)
        )
        self.setWindowOpacity(self._dashboard_opacity)
        self.live_chart.set_theme(self._theme)
        self.history_chart.set_theme(self._theme)
        self.perf_timeline_chart.set_theme(self._theme)
        self.perf_flame_chart.set_theme(self._theme)
        self.price_history_chart.set_theme(self._theme)
        self.calibrator.set_theme(self._theme)
        self.theme_description_label.setText(self._theme.description)

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self._apply_theme_and_opacity()
        self._loading_settings = True
        try:
            idx = self.theme_combo.findData(self._theme.id)
            if idx >= 0 and self.theme_combo.currentIndex() != idx:
                self.theme_combo.setCurrentIndex(idx)
        finally:
            self._loading_settings = False

    def set_dashboard_opacity(self, opacity: float) -> float:
        self._dashboard_opacity = clamp_opacity(
            opacity,
            minimum=MIN_DASHBOARD_OPACITY,
            maximum=MAX_DASHBOARD_OPACITY,
        )
        self._apply_theme_and_opacity()
        pct = int(round(self._dashboard_opacity * 100))
        self._loading_settings = True
        try:
            if self.dashboard_opacity_slider.value() != pct:
                self.dashboard_opacity_slider.setValue(pct)
            self.dashboard_opacity_value_label.setText(f"{pct}%")
        finally:
            self._loading_settings = False
        return self._dashboard_opacity

    def set_status(self, status: str, message: Optional[str] = None) -> None:
        norm = normalize_overlay_status(status)
        color = getattr(self._theme, f"status_{norm}")
        label_text = (message or norm).upper()
        self.status_badge_label.setText(f"● {label_text}")
        self.status_badge_label.setStyleSheet(
            f"color: {color}; font-weight: 800; padding: 2px 8px;"
        )

    def set_paused_state(self, paused: bool) -> None:
        self._is_paused = bool(paused)
        self.pause_run_button.setText("Resume" if self._is_paused else "Pause")

    def set_boost_multiplier_display(self, multiplier: float) -> None:
        self.boost_spinbox.blockSignals(True)
        try:
            self.boost_spinbox.setValue(max(0.5, min(10.0, float(multiplier))))
        finally:
            self.boost_spinbox.blockSignals(False)

    def update_live_snapshot(
        self,
        snapshot: SessionSnapshot,
        *,
        valuation: Optional[SessionValuationSummary] = None,
    ) -> None:
        if self._is_paused != bool(snapshot.is_paused):
            self.set_paused_state(snapshot.is_paused)
        live_s = int(round(snapshot.live_window_seconds))
        _set_if_changed(
            self.kpi_value_labels["live_xp_per_hour"],
            f"{format_rate_compact(snapshot.live_xp_per_hour)} /hr",
        )
        _set_if_changed(
            self.kpi_sub_labels["live_xp_per_hour"],
            f"Last {live_s}s · Base {format_rate_compact(snapshot.live_base_xp_per_hour)}/hr",
        )

        roll_s = int(round(snapshot.rolling_window_seconds))
        roll_lbl = f"{roll_s // 60}m" if roll_s >= 60 and roll_s % 60 == 0 else f"{roll_s}s"
        _set_if_changed(
            self.kpi_value_labels["rolling_xp_per_hour"],
            f"{format_rate_compact(snapshot.rolling_xp_per_hour)} /hr",
        )
        _set_if_changed(
            self.kpi_sub_labels["rolling_xp_per_hour"],
            f"Last {roll_lbl} · Base {format_rate_compact(snapshot.rolling_base_xp_per_hour)}/hr",
        )

        _set_if_changed(
            self.kpi_value_labels["xp_per_hour"],
            f"{format_rate_compact(snapshot.session_xp_per_hour)} /hr",
        )
        _set_if_changed(
            self.kpi_sub_labels["xp_per_hour"],
            f"Active {format_duration_hms(snapshot.active_seconds)}",
        )

        _set_if_changed(
            self.kpi_value_labels["base_xp_per_hour"],
            f"{format_rate_compact(snapshot.base_xp_per_hour)} /hr",
        )
        _set_if_changed(
            self.kpi_sub_labels["base_xp_per_hour"],
            f"Boost: {snapshot.boost_multiplier:.2g}x",
        )

        _set_if_changed(
            self.kpi_value_labels["eta"],
            format_eta_compact(snapshot.level_up_eta_seconds),
        )
        if snapshot.level is not None and snapshot.current_xp is not None and snapshot.target_xp:
            pct = (snapshot.current_xp / max(1, snapshot.target_xp)) * 100.0
            _set_if_changed(self.kpi_sub_labels["eta"], f"Lv. {snapshot.level} ({pct:.1f}%)")
        else:
            _set_if_changed(self.kpi_sub_labels["eta"], "Lv. --")

        if valuation is not None:
            cash_total = valuation.cash_total
            scrap_total = valuation.scrap_total
            market_total = valuation.market_sell_total
            combined_total = valuation.best_combined_total
        else:
            cash_total = snapshot.cash_gained
            scrap_total = snapshot.loot_scrap_total
            market_total = snapshot.loot_market_total
            combined_total = cash_total + max(scrap_total, market_total)

        total_money_hr = (
            combined_total * 3600.0 / snapshot.active_seconds
            if snapshot.active_seconds > 0.0
            else 0.0
        )
        _set_if_changed(
            self.kpi_value_labels["total_money_per_hour"],
            f"{format_rate_compact(total_money_hr, prefix='$')} /hr",
        )
        _set_if_changed(
            self.kpi_sub_labels["total_money_per_hour"],
            f"Combined: ${combined_total:,}",
        )

        _set_if_changed(self.kpi_value_labels["cash_gained"], f"${cash_total:,}")
        on_hand = (
            f"${snapshot.current_cash:,}" if snapshot.current_cash is not None else "--"
        )
        _set_if_changed(self.kpi_sub_labels["cash_gained"], f"On-hand: {on_hand}")

        _set_if_changed(self.kpi_value_labels["scrap_total"], f"${scrap_total:,}")
        _set_if_changed(self.kpi_sub_labels["scrap_total"], "Offline Yard valuation")

        _set_if_changed(self.kpi_value_labels["market_total"], f"${market_total:,}")
        _set_if_changed(self.kpi_sub_labels["market_total"], "Cached DFProfiler sell")

        sign = "+" if snapshot.net_xp >= 0 else ""
        _set_if_changed(self.kpi_value_labels["net_xp"], f"{sign}{snapshot.net_xp:,}")
        _set_if_changed(
            self.kpi_sub_labels["net_xp"],
            f"+{snapshot.xp_gained:,} / -{snapshot.xp_lost:,}",
        )

        _set_if_changed(
            self.kpi_value_labels["deaths"],
            f"{snapshot.deaths}D · {snapshot.level_ups} LVL",
        )
        _set_if_changed(
            self.kpi_sub_labels["deaths"],
            f"Active {format_duration_hms(snapshot.active_seconds)}",
        )

    def append_live_chart_point(self, point: ChartPoint) -> None:
        self.live_chart.append_point(point)

    def clear_live_chart(self) -> None:
        self.live_chart.clear()

    def set_catalog_item_names(self, names: Sequence[str]) -> None:
        self._catalog_names = sorted({str(n) for n in names if str(n).strip()})

    def _get_loot_icon(self, crop_path: str) -> Optional[QIcon]:
        if not crop_path:
            return None
        cached = self._loot_icon_cache.get(crop_path)
        if cached is not None:
            return cached
        if not Path(crop_path).exists():
            return None
        pix = QPixmap(crop_path)
        if pix.isNull():
            return None
        scaled = pix.scaled(
            126,
            34,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        icon = QIcon(scaled)
        if len(self._loot_icon_cache) >= 200:
            self._loot_icon_cache.pop(next(iter(self._loot_icon_cache)))
        self._loot_icon_cache[crop_path] = icon
        return icon

    def _on_loot_fix_clicked(self) -> None:
        btn = self.sender()
        if btn is not None:
            idx = btn.property("entry_index")
            if idx is not None:
                self.open_loot_correction_dialog(int(idx))

    def _set_loot_cell(
        self,
        row_idx: int,
        col_idx: int,
        text: str,
        *,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
    ) -> QTableWidgetItem:
        item = self.loot_table.item(row_idx, col_idx)
        if item is None:
            item = _make_readonly_item(text, align=align)
            self.loot_table.setItem(row_idx, col_idx, item)
        elif item.text() != text:
            item.setText(text)
        return item

    def _populate_loot_row(
        self, row_idx: int, entry_idx: int, entry: ValuatedLootItem
    ) -> None:
        if self.loot_table.rowHeight(row_idx) != 42:
            self.loot_table.setRowHeight(row_idx, 42)

        icon = self._get_loot_icon(entry.crop_path)
        thumb_item = self._set_loot_cell(
            row_idx,
            0,
            "" if icon is not None else "—",
            align=Qt.AlignmentFlag.AlignCenter,
        )
        if icon is not None:
            thumb_item.setIcon(icon)
        else:
            thumb_item.setIcon(QIcon())

        self._set_loot_cell(
            row_idx,
            1,
            _format_clock_time(entry.timestamp),
            align=Qt.AlignmentFlag.AlignCenter,
        )

        if entry.corrected:
            name_display = f"{entry.item_name} ✓"
            name_tooltip = ""
        elif (
            entry.match_type == "fuzzy"
            and 0.0 < entry.confidence < 0.90
        ):
            pct = int(round(entry.confidence * 100))
            name_display = f"{entry.item_name} (~{pct}%)"
            name_tooltip = "Fuzzy OCR match — click Fix if incorrect"
        else:
            name_display = entry.item_name
            name_tooltip = ""
        name_item = self._set_loot_cell(row_idx, 2, name_display)
        name_item.setToolTip(name_tooltip)
        self._set_loot_cell(
            row_idx,
            3,
            str(entry.quantity),
            align=Qt.AlignmentFlag.AlignCenter,
        )

        is_cash = entry.kind == LootKind.CASH.value
        scrap_text = f"${entry.cash_value:,}" if is_cash else f"${entry.scrap_value:,}"
        market_text = (
            "—"
            if is_cash
            else (
                f"${entry.market_value:,}"
                if entry.market_unit_price is not None
                else "—"
            )
        )
        self._set_loot_cell(
            row_idx,
            4,
            scrap_text,
            align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
        )
        self._set_loot_cell(
            row_idx,
            5,
            market_text,
            align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
        )

        action_val = "SKIPPED" if entry.discarded else entry.best_action.value
        action_theme_key = f"{action_val}:{self._theme.id}"
        badge = self.loot_table.cellWidget(row_idx, 6)
        badge_style = self._badge_styles_by_action.get(action_val) or _badge_style_for_action(
            action_val, self._theme
        )
        if isinstance(badge, QLabel):
            if badge.text() != action_val:
                badge.setText(action_val)
            if badge.property("_action_theme") != action_theme_key:
                badge.setStyleSheet(badge_style)
                badge.setProperty("_action_theme", action_theme_key)
        else:
            badge = QLabel(action_val, self.loot_table)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(badge_style)
            badge.setProperty("_action_theme", action_theme_key)
            self.loot_table.setCellWidget(row_idx, 6, badge)

        existing_fix = self.loot_table.cellWidget(row_idx, 7)
        if not is_cash:
            if isinstance(existing_fix, QWidget) and existing_fix.property("_loot_action_box"):
                existing_fix.setProperty("entry_index", entry_idx)
                for btn in existing_fix.findChildren(QPushButton):
                    btn.setProperty("entry_index", entry_idx)
                    btn.setProperty("item_name", entry.item_name)
            else:
                box = QWidget(self.loot_table)
                box.setProperty("_loot_action_box", True)
                box.setProperty("entry_index", entry_idx)
                box_layout = QHBoxLayout(box)
                box_layout.setContentsMargins(2, 1, 2, 1)
                box_layout.setSpacing(4)
                chart_btn = QPushButton("Chart", box)
                chart_btn.setProperty("entry_index", entry_idx)
                chart_btn.setProperty("item_name", entry.item_name)
                chart_btn.setStyleSheet("padding: 1px 6px; font-size: 11px;")
                chart_btn.clicked.connect(self._on_loot_chart_clicked)
                fix_btn = QPushButton("Fix", box)
                fix_btn.setProperty("entry_index", entry_idx)
                fix_btn.setStyleSheet("padding: 1px 6px; font-size: 11px;")
                fix_btn.clicked.connect(self._on_loot_fix_clicked)
                box_layout.addWidget(chart_btn)
                box_layout.addWidget(fix_btn)
                self.loot_table.setCellWidget(row_idx, 7, box)
        else:
            if existing_fix is not None:
                self.loot_table.removeCellWidget(row_idx, 7)
            self._set_loot_cell(row_idx, 7, "—", align=Qt.AlignmentFlag.AlignCenter)

    def _on_loot_chart_clicked(self) -> None:
        sender = self.sender()
        if sender is None:
            return
        name = str(sender.property("item_name") or "").strip()
        if name:
            self.open_market_item(name)

    def highlight_overlay_settings(self) -> None:
        self.tabs.setCurrentIndex(DASHBOARD_TAB_NAMES.index("Settings"))
        self.settings_scroll.ensureWidgetVisible(self.overlay_group, 0, 40)
        accent = self._theme.accent_boost
        self.overlay_group.setStyleSheet(
            f"QGroupBox {{ border: 2px solid {accent}; border-radius: 6px; margin-top: 6px; }}"
        )
        QTimer.singleShot(4000, self.overlay_group, lambda: self.overlay_group.setStyleSheet(""))

    def _set_loot_view_mode(self, mode: int) -> None:
        idx = 1 if mode == 1 else 0
        self.loot_view_detailed_button.setChecked(idx == 0)
        self.loot_view_thumbnails_button.setChecked(idx == 1)
        self.loot_view_stack.setCurrentIndex(idx)
        if idx == 1 and self._loot_thumbs_dirty:
            self._sync_loot_thumbnails()

    def _on_loot_thumbnail_activated(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if idx is None:
            return
        entry_idx = int(idx)
        if entry_idx < 0 or entry_idx >= len(self._loot_entries):
            return
        entry = self._loot_entries[entry_idx]
        dialog = LootImageLightboxDialog(
            entry,
            on_fix=(
                (lambda i=entry_idx: self.open_loot_correction_dialog(i))
                if entry.kind != LootKind.CASH.value
                else None
            ),
            on_chart=(
                (lambda name=entry.item_name: self.open_market_item(name))
                if entry.kind != LootKind.CASH.value
                else None
            ),
            parent=self,
        )
        dialog.exec()

    def _get_loot_gallery_icon(self, crop_path: str) -> Optional[QIcon]:
        if not crop_path:
            return None
        cached = self._loot_gallery_icon_cache.get(crop_path)
        if cached is not None:
            return cached
        if not Path(crop_path).exists():
            return None
        pix = QPixmap(crop_path)
        if pix.isNull():
            return None
        scaled = pix.scaled(
            260,
            180,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        icon = QIcon(scaled)
        if len(self._loot_gallery_icon_cache) >= 200:
            self._loot_gallery_icon_cache.pop(next(iter(self._loot_gallery_icon_cache)))
        self._loot_gallery_icon_cache[crop_path] = icon
        return icon

    def _sync_loot_thumbnails(self) -> None:
        entries = self._loot_entries
        total = len(entries)
        offset = max(0, total - MAX_VISIBLE_LOOT_ROWS)
        self.loot_thumbnail_list.clear()
        for entry_idx in range(offset, total):
            entry = entries[entry_idx]
            val = (
                entry.cash_value
                if entry.kind == LootKind.CASH.value
                else max(entry.scrap_value, entry.market_value)
            )
            label = f"{entry.item_name} x{entry.quantity}\n${val:,} ({entry.best_action.value})"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry_idx)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            icon = self._get_loot_gallery_icon(entry.crop_path)
            if icon is not None:
                item.setIcon(icon)
            self.loot_thumbnail_list.addItem(item)
        self._loot_thumbs_dirty = False

    def _on_tab_changed(self, index: int) -> None:
        if index == 1:
            if self._loot_table_dirty:
                self._sync_loot_table(self._pending_loot_revision)
            if self.loot_view_stack.currentIndex() == 1 and self._loot_thumbs_dirty:
                self._sync_loot_thumbnails()

    def _sync_loot_table(self, revision: Optional[int] = None) -> None:
        entries = self._loot_entries
        total = len(entries)
        self._loot_table_dirty = False
        self._pending_loot_revision = revision

        if (
            revision is not None
            and revision == self._rendered_loot_revision
            and self._rendered_loot_theme_id == self._theme.id
        ):
            return

        offset = max(0, total - MAX_VISIBLE_LOOT_ROWS)
        visible_count = total - offset

        if (
            offset == 0
            and self._rendered_loot_offset == 0
            and self._rendered_loot_theme_id == self._theme.id
            and self.loot_table.rowCount() == self._rendered_loot_len
            and total >= self._rendered_loot_len
            and (
                revision is None
                or self._rendered_loot_revision is None
                or revision - self._rendered_loot_revision == total - self._rendered_loot_len
            )
        ):
            if total == self._rendered_loot_len:
                return
            start_idx = self._rendered_loot_len
            self.loot_table.setRowCount(total)
            for row_idx in range(start_idx, total):
                self._populate_loot_row(row_idx, row_idx, entries[row_idx])
        else:
            if self.loot_table.rowCount() != visible_count:
                self.loot_table.setRowCount(visible_count)
            for row_idx in range(visible_count):
                entry_idx = offset + row_idx
                self._populate_loot_row(row_idx, entry_idx, entries[entry_idx])

        self._rendered_loot_len = total
        self._rendered_loot_offset = offset
        self._rendered_loot_revision = revision
        self._rendered_loot_theme_id = self._theme.id

    def update_loot_entries(
        self,
        entries: Sequence[ValuatedLootItem],
        summary: SessionValuationSummary,
        *,
        revision: Optional[int] = None,
    ) -> None:
        self._loot_entries = entries
        self._loot_thumbs_dirty = True
        _set_if_changed(
            self.loot_summary_label,
            f"Items: {summary.item_count}  ·  Cash Drops: ${summary.cash_total:,}  ·  "
            f"Scrap Total: ${summary.scrap_total:,}  ·  Market Sell: ${summary.market_sell_total:,}  ·  "
            f"Best Combined: ${summary.best_combined_total:,}",
        )

        # Defer row updates while another tab is active; flush on switch to Loot Log.
        if self.isVisible() and self.tabs.currentIndex() != 1:
            self._loot_table_dirty = True
            self._pending_loot_revision = revision
            return

        self._sync_loot_table(revision)
        if self.loot_view_stack.currentIndex() == 1:
            self._sync_loot_thumbnails()

    def update_timers(self, states: Sequence[TimerState]) -> None:
        incoming_ids = [state.timer.id or 0 for state in states]
        same_layout = (
            incoming_ids == self._timer_row_ids
            and self.timers_table.rowCount() == len(states)
        )
        if same_layout:
            for row_idx, state in enumerate(states):
                remaining_text = (
                    "EXPIRED" if state.is_expired else format_countdown(state.remaining_seconds)
                )
                if state.is_expired:
                    status_text = "EXPIRED"
                elif state.remaining_seconds <= 60.0:
                    status_text = "< 1m ALERT"
                elif state.remaining_seconds <= 300.0:
                    status_text = "< 5m WARN"
                else:
                    status_text = "ACTIVE"
                rem_item = self.timers_table.item(row_idx, 2)
                if rem_item is not None and rem_item.text() != remaining_text:
                    rem_item.setText(remaining_text)
                st_item = self.timers_table.item(row_idx, 3)
                if st_item is not None and st_item.text() != status_text:
                    st_item.setText(status_text)
            return

        self._timer_row_ids = incoming_ids
        self.timers_table.setRowCount(len(states))
        for row_idx, state in enumerate(states):
            timer = state.timer
            tid = timer.id or 0
            self.timers_table.setItem(
                row_idx, 0, _make_readonly_item(timer.name, user_data=tid)
            )
            self.timers_table.setItem(
                row_idx,
                1,
                _make_readonly_item(timer.category, align=Qt.AlignmentFlag.AlignCenter),
            )
            remaining_text = (
                "EXPIRED" if state.is_expired else format_countdown(state.remaining_seconds)
            )
            self.timers_table.setItem(
                row_idx,
                2,
                _make_readonly_item(remaining_text, align=Qt.AlignmentFlag.AlignCenter),
            )

            if state.is_expired:
                status_text = "EXPIRED"
            elif state.remaining_seconds <= 60.0:
                status_text = "< 1m ALERT"
            elif state.remaining_seconds <= 300.0:
                status_text = "< 5m WARN"
            else:
                status_text = "ACTIVE"
            self.timers_table.setItem(
                row_idx,
                3,
                _make_readonly_item(status_text, align=Qt.AlignmentFlag.AlignCenter),
            )

            controls = QWidget(self.timers_table)
            ctrl_layout = QHBoxLayout(controls)
            ctrl_layout.setContentsMargins(4, 2, 4, 2)
            ctrl_layout.setSpacing(4)
            reset_btn = QPushButton("Reset", controls)
            reset_btn.clicked.connect(
                lambda _checked=False, timer_id=tid: self.timer_reset_requested.emit(timer_id)
            )
            remove_btn = QPushButton("Remove", controls)
            remove_btn.clicked.connect(
                lambda _checked=False, timer_id=tid: self.timer_remove_requested.emit(timer_id)
            )
            ctrl_layout.addWidget(reset_btn)
            ctrl_layout.addWidget(remove_btn)
            self.timers_table.setCellWidget(row_idx, 4, controls)
            for button in (reset_btn, remove_btn):
                button.ensurePolished()
                button.setMinimumSize(button.sizeHint())
            needed = controls.sizeHint()
            self.timers_table.setRowHeight(row_idx, max(36, needed.height() + 2))
            self.timers_table.setColumnWidth(
                4, max(self.timers_table.columnWidth(4), needed.width() + 8)
            )

    def show_timer_alert_banner(self, text: str) -> None:
        self.timer_alert_banner.setText(text)

    def update_history_sessions(
        self,
        sessions: Sequence[SessionRecord],
        *,
        available_tags: Optional[Sequence[str]] = None,
    ) -> None:
        if available_tags is not None:
            current_tag = str(self.history_tag_filter.currentData() or "")
            self.history_tag_filter.blockSignals(True)
            try:
                self.history_tag_filter.clear()
                self.history_tag_filter.addItem("All Tags", "")
                for tag in sorted({t.strip() for t in available_tags if t and t.strip()}):
                    self.history_tag_filter.addItem(tag, tag)
                idx = self.history_tag_filter.findData(current_tag)
                self.history_tag_filter.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self.history_tag_filter.blockSignals(False)

        self.history_table.blockSignals(True)
        self.history_table.setUpdatesEnabled(False)
        try:
            self.history_table.setRowCount(len(sessions))
            for row_idx, rec in enumerate(sessions):
                sid = rec.id or 0
                self.history_table.setItem(
                    row_idx,
                    0,
                    _make_readonly_item(
                        str(sid), align=Qt.AlignmentFlag.AlignCenter, user_data=sid
                    ),
                )
                self.history_table.setItem(
                    row_idx, 1, _make_readonly_item(_format_session_timestamp(rec.started_at))
                )
                self.history_table.setItem(
                    row_idx,
                    2,
                    _make_readonly_item(
                        format_duration_hms(rec.active_seconds),
                        align=Qt.AlignmentFlag.AlignCenter,
                    ),
                )
                self.history_table.setItem(row_idx, 3, _make_readonly_item(rec.tag or "—"))

                lvl_str = (
                    f"{rec.start_level}→{rec.end_level}"
                    if rec.start_level is not None and rec.end_level is not None
                    else (str(rec.end_level) if rec.end_level is not None else "—")
                )
                self.history_table.setItem(
                    row_idx, 4, _make_readonly_item(lvl_str, align=Qt.AlignmentFlag.AlignCenter)
                )
                self.history_table.setItem(
                    row_idx,
                    5,
                    _make_readonly_item(
                        f"{rec.net_xp:,}",
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_table.setItem(
                    row_idx,
                    6,
                    _make_readonly_item(
                        format_rate_compact(rec.session_xp_per_hour),
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_table.setItem(
                    row_idx,
                    7,
                    _make_readonly_item(
                        f"${rec.cash_gained:,}",
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_table.setItem(
                    row_idx,
                    8,
                    _make_readonly_item(
                        f"${rec.loot_scrap_total:,} / ${rec.loot_market_total:,}",
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_table.setItem(
                    row_idx,
                    9,
                    _make_readonly_item(
                        str(rec.deaths), align=Qt.AlignmentFlag.AlignCenter
                    ),
                )
            if sessions:
                self.history_table.selectRow(0)
        finally:
            self.history_table.setUpdatesEnabled(True)
            self.history_table.blockSignals(False)

        if sessions and sessions[0].id is not None:
            self.history_session_selected.emit(sessions[0].id)

    def selected_history_session_id(self) -> Optional[int]:
        row = self.history_table.currentRow()
        if row < 0 and self.history_table.rowCount() > 0:
            row = 0
        if row < 0:
            return None
        item = self.history_table.item(row, 0)
        if item is None:
            return None
        sid = item.data(Qt.ItemDataRole.UserRole)
        return int(sid) if sid is not None else None

    def update_history_detail(
        self,
        session: Optional[SessionRecord],
        samples: Sequence[SampleRecord],
        loot_events: Sequence[LootEventRecord],
    ) -> None:
        if session is None:
            self.history_detail_label.setText(
                "Select a saved session to inspect chart and loot log."
            )
            self.history_chart.clear()
            self.history_loot_table.setRowCount(0)
            return

        self.history_detail_label.setText(
            f"Session #{session.id}  ·  Tag: {session.tag or 'Untagged'}  ·  "
            f"Duration: {format_duration_hms(session.active_seconds)}  ·  "
            f"Net EXP: {session.net_xp:,}  ·  Cash: ${session.cash_gained:,}  ·  "
            f"Loot Scrap: ${session.loot_scrap_total:,}  ·  Market: ${session.loot_market_total:,}"
        )
        self.history_chart.set_points(
            [
                ChartPoint(
                    elapsed_seconds=sample.active_seconds,
                    xp_per_hour=sample.session_xp_per_hour,
                    cash_per_hour=money_per_hour,
                    timestamp=sample.timestamp,
                )
                for sample, money_per_hour in zip(
                    samples, money_per_hour_history(samples, loot_events)
                )
            ]
        )

        self.history_loot_table.blockSignals(True)
        self.history_loot_table.setUpdatesEnabled(False)
        try:
            self.history_loot_table.setRowCount(len(loot_events))
            for idx, ev in enumerate(loot_events):
                is_cash = ev.kind == LootKind.CASH.value
                name_item = _make_readonly_item(ev.item_name)
                name_item.setToolTip(ev.item_name)
                self.history_loot_table.setItem(idx, 0, name_item)
                self.history_loot_table.setItem(
                    idx,
                    1,
                    _make_readonly_item(str(ev.quantity), align=Qt.AlignmentFlag.AlignCenter),
                )
                self.history_loot_table.setItem(
                    idx,
                    2,
                    _make_readonly_item(
                        f"${ev.cash_value if is_cash else ev.scrap_value:,}",
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_loot_table.setItem(
                    idx,
                    3,
                    _make_readonly_item(
                        "—" if is_cash else f"${ev.market_value:,}",
                        align=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    ),
                )
                self.history_loot_table.setItem(
                    idx,
                    4,
                    _make_readonly_item(ev.best_action or "—", align=Qt.AlignmentFlag.AlignCenter),
                )
        finally:
            self.history_loot_table.setUpdatesEnabled(True)
            self.history_loot_table.blockSignals(False)

    def update_window_status(
        self,
        info: Optional[WindowInfo],
        *,
        is_borderless: bool = False,
    ) -> None:
        if info is None:
            self.window_status_label.setText(
                "DF1 Window: Not detected — launch Dead Frontier Standalone Client"
            )
            return
        rect = info.client_rect
        mode_tag = " [BORDERLESS]" if is_borderless else ""
        fg_tag = " · Foreground" if info.is_foreground else " · Background"
        self.window_status_label.setText(
            f"DF1 Window: {info.title} ({info.process_name or 'PID ' + str(info.pid)}) "
            f"{rect.width}x{rect.height}{mode_tag}{fg_tag}"
        )

    def set_loot_feedback(self, state: str, message: str) -> None:
        text = str(message or "").strip() or "Ready"
        color = {
            "scanning": self._theme.accent_warning,
            "captured": self._theme.accent_boost,
            "verified": self._theme.accent_boost,
            "missed": self._theme.accent_danger,
            "removed": self._theme.accent_danger,
        }.get(state, self._theme.text_muted)
        _set_if_changed(self.live_loot_feedback_label, f"Last Loot: {text}")
        if self.live_loot_feedback_label.property("_fb_state") != state:
            self.live_loot_feedback_label.setProperty("_fb_state", state)
            self.live_loot_feedback_label.setStyleSheet(f"color: {color}; font-weight: 600;")

    def _build_performance_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        banner = QLabel(
            "Monitors DF Companion's own CPU, RAM, OCR latency, and UI tick time. "
            "Click 'Log Lag Spike Now' right after a game stutter to record proof of whether DF Companion caused it.",
            page,
        )
        banner.setProperty("role", "muted")
        banner.setWordWrap(True)
        layout.addWidget(banner)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self.perf_kpi_labels: dict[str, QLabel] = {}
        for key, title, default in (
            ("cpu", "App CPU %", "0.0%"),
            ("ram", "App RAM", "-- MB"),
            ("ocr", "OCR Latency", "0 ms"),
            ("ui", "UI Tick", "0.0 ms"),
            ("spikes", "App Spikes", "0"),
        ):
            card = QFrame(page)
            card.setProperty("card", True)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 6, 10, 6)
            card_layout.setSpacing(2)
            t_lbl = QLabel(title, card)
            t_lbl.setProperty("role", "muted")
            v_lbl = QLabel(default, card)
            v_lbl.setStyleSheet("font-size: 16px; font-weight: 800;")
            card_layout.addWidget(t_lbl)
            card_layout.addWidget(v_lbl)
            kpi_row.addWidget(card)
            self.perf_kpi_labels[key] = v_lbl
        layout.addLayout(kpi_row)

        self.perf_subtabs = QTabWidget(page)

        flame_page = QWidget(self.perf_subtabs)
        flame_layout = QVBoxLayout(flame_page)
        flame_layout.setContentsMargins(6, 6, 6, 6)
        flame_layout.setSpacing(6)

        flame_bar = QHBoxLayout()
        flame_bar.setSpacing(8)
        self.refresh_trace_button = QPushButton("Refresh Trace", flame_page)
        self.refresh_trace_button.clicked.connect(self.refresh_trace_requested.emit)
        flame_bar.addWidget(self.refresh_trace_button)

        self.export_trace_button = QPushButton("Export Trace JSON", flame_page)
        self.export_trace_button.clicked.connect(self.export_trace_requested.emit)
        flame_bar.addWidget(self.export_trace_button)

        self.perf_bug_report_button = QPushButton("Export Bug Report (.zip)", flame_page)
        self.perf_bug_report_button.clicked.connect(self._on_export_bug_report_clicked)
        flame_bar.addWidget(self.perf_bug_report_button)

        self.perf_bottleneck_label = QLabel("No trace spans recorded yet.", flame_page)
        self.perf_bottleneck_label.setProperty("role", "muted")
        flame_bar.addWidget(self.perf_bottleneck_label, stretch=1)
        flame_layout.addLayout(flame_bar)

        self.perf_flame_chart = FlameChartWidget(flame_page, theme=self._theme)
        flame_layout.addWidget(self.perf_flame_chart, stretch=1)
        self.perf_subtabs.addTab(flame_page, "Flame Chart (Bottlenecks)")

        timeline_page = QWidget(self.perf_subtabs)
        timeline_layout = QVBoxLayout(timeline_page)
        timeline_layout.setContentsMargins(6, 6, 6, 6)
        timeline_layout.setSpacing(6)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.log_lag_spike_button = QPushButton("Log Lag Spike Now", timeline_page)
        self.log_lag_spike_button.clicked.connect(self.log_lag_spike_requested.emit)
        action_row.addWidget(self.log_lag_spike_button)

        self.perf_verdict_label = QLabel("Live Verdict: Not DF Companion", timeline_page)
        self.perf_verdict_label.setStyleSheet("font-weight: 700; padding: 2px 8px;")
        action_row.addWidget(self.perf_verdict_label)
        action_row.addStretch(1)
        timeline_layout.addLayout(action_row)

        self.perf_timeline_chart = PerfTimelineChart(timeline_page, theme=self._theme)
        timeline_layout.addWidget(self.perf_timeline_chart, stretch=2)

        self.perf_spike_table = QTableWidget(0, 7, timeline_page)
        self.perf_spike_table.setHorizontalHeaderLabels(
            ["Session Time", "Trigger", "App CPU", "RAM", "OCR ms", "UI ms", "Verdict"]
        )
        self.perf_spike_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.perf_spike_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.perf_spike_table.verticalHeader().setVisible(False)
        hdr = self.perf_spike_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        timeline_layout.addWidget(self.perf_spike_table, stretch=2)
        self.perf_subtabs.addTab(timeline_page, "Timeline & Spike Verdict")

        layout.addWidget(self.perf_subtabs, stretch=1)
        self._rendered_spike_count = 0
        return page

    def update_flame_chart(self, spans: Sequence[SpanRecord], summary: str) -> None:
        self.perf_flame_chart.set_spans(spans)
        _set_if_changed(self.perf_bottleneck_label, summary)

    def update_performance(
        self,
        snapshot: PerfSnapshot,
        samples: Sequence[PerfSample],
        spikes: Sequence[SpikeEvent],
        *,
        memory_mb: float = 0.0,
    ) -> None:
        _set_if_changed(self.perf_kpi_labels["cpu"], f"{snapshot.cpu_percent:.1f}%")
        _set_if_changed(
            self.perf_kpi_labels["ram"],
            f"{memory_mb:.0f} MB" if memory_mb > 0.0 else "-- MB",
        )
        _set_if_changed(
            self.perf_kpi_labels["ocr"],
            f"{snapshot.last_ocr_ms:.0f} ms (max {snapshot.max_ocr_ms:.0f})",
        )
        _set_if_changed(
            self.perf_kpi_labels["ui"],
            f"{snapshot.last_ui_ms:.1f} ms (max {snapshot.max_ui_ms:.1f})",
        )
        _set_if_changed(self.perf_kpi_labels["spikes"], str(snapshot.spike_count))

        latest_verdict = VERDICT_NOT_APP
        if samples and samples[-1].is_app_spike:
            latest_verdict = VERDICT_APP_SPIKE
        _set_if_changed(self.perf_verdict_label, f"Live Verdict: {latest_verdict}")
        v_color = (
            self._theme.accent_danger
            if latest_verdict == VERDICT_APP_SPIKE
            else self._theme.status_tracking
        )
        if self.perf_verdict_label.property("_verdict") != latest_verdict:
            self.perf_verdict_label.setProperty("_verdict", latest_verdict)
            self.perf_verdict_label.setStyleSheet(
                f"color: {v_color}; font-weight: 800; padding: 2px 8px;"
            )

        self.perf_timeline_chart.set_data(samples, spikes)

        if len(spikes) != self._rendered_spike_count:
            self.perf_spike_table.setRowCount(len(spikes))
            for row_idx, spike in enumerate(reversed(spikes)):
                values = (
                    format_duration_hms(spike.elapsed_seconds),
                    spike.kind,
                    f"{spike.cpu_percent:.1f}%",
                    f"{spike.memory_mb:.0f} MB",
                    f"{spike.ocr_ms:.0f} ms",
                    f"{spike.ui_ms:.1f} ms",
                    spike.verdict,
                )
                for col_idx, val in enumerate(values):
                    item = self.perf_spike_table.item(row_idx, col_idx)
                    if item is None:
                        item = QTableWidgetItem(val)
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.perf_spike_table.setItem(row_idx, col_idx, item)
                    elif item.text() != val:
                        item.setText(val)
                    if col_idx == 6:
                        item.setForeground(
                            QColor(
                                self._theme.accent_danger
                                if spike.verdict == VERDICT_APP_SPIKE
                                else self._theme.status_tracking
                            )
                        )
            self._rendered_spike_count = len(spikes)

    def update_perf_status(self, text: str) -> None:
        _set_if_changed(self.perf_status_label, str(text))

    def append_ocr_debug(self, line: str) -> None:
        self.ocr_debug_log.appendPlainText(line)

    def load_settings_state(self, settings: Mapping[str, Any]) -> None:
        def _safe_float(value: Any, default: float) -> float:
            try:
                parsed = float(value)
            except (TypeError, ValueError, OverflowError):
                return default
            return parsed if math.isfinite(parsed) else default

        def _safe_int(value: Any, default: int) -> int:
            try:
                parsed = float(value)
            except (TypeError, ValueError, OverflowError):
                return default
            return int(round(parsed)) if math.isfinite(parsed) else default

        self._loading_settings = True
        try:
            theme_id = str(settings.get("theme_id") or DEFAULT_THEME_ID)
            idx = self.theme_combo.findData(theme_id)
            if idx >= 0:
                self.theme_combo.setCurrentIndex(idx)

            ov_op = int(round(_safe_float(settings.get("overlay_opacity", DEFAULT_OVERLAY_OPACITY), DEFAULT_OVERLAY_OPACITY) * 100))
            self.overlay_opacity_slider.setValue(max(25, min(100, ov_op)))
            self.overlay_opacity_value_label.setText(f"{self.overlay_opacity_slider.value()}%")

            dash_op = int(round(_safe_float(settings.get("dashboard_opacity", DEFAULT_DASHBOARD_OPACITY), DEFAULT_DASHBOARD_OPACITY) * 100))
            self.dashboard_opacity_slider.setValue(max(60, min(100, dash_op)))
            self.dashboard_opacity_value_label.setText(f"{self.dashboard_opacity_slider.value()}%")

            ov_scale = int(round(_safe_float(settings.get("overlay_scale", DEFAULT_OVERLAY_SCALE), DEFAULT_OVERLAY_SCALE) * 100))
            self.overlay_scale_slider.setValue(max(75, min(150, ov_scale)))
            self.overlay_scale_value_label.setText(f"{self.overlay_scale_slider.value()}%")

            rows_cfg = settings.get("overlay_rows")
            if isinstance(rows_cfg, Mapping):
                for row_key, cb in self.overlay_row_checkboxes.items():
                    if row_key in rows_cfg:
                        cb.setChecked(bool(rows_cfg[row_key]))
                self.set_base_xp_visible(bool(rows_cfg.get("base_xp_rate", False)))

            self.overlay_lock_checkbox.setChecked(bool(settings.get("overlay_locked", True)))
            self.auto_hide_checkbox.setChecked(bool(settings.get("auto_hide_unfocused", False)))
            self.auto_session_checkbox.setChecked(bool(settings.get("auto_session_inner_city", True)))

            zone = str(settings.get("trade_zone") or "Outpost Zone")
            z_idx = self.trade_zone_combo.findData(zone)
            if z_idx >= 0:
                self.trade_zone_combo.setCurrentIndex(z_idx)

            self.live_market_checkbox.setChecked(bool(settings.get("live_market_lookup", True)))
            self.min_loot_take_spin.setValue(
                max(0, _safe_int(settings.get("min_loot_take_value", 10_000), 10_000))
            )
            self.poll_interval_spinbox.setValue(
                max(0.25, min(5.0, _safe_float(settings.get("poll_interval_seconds", 1.0), 1.0)))
            )
            self.live_window_spinbox.setValue(
                max(10, min(300, _safe_int(settings.get("live_window_seconds", 60), 60)))
            )
            self.rolling_window_spinbox.setValue(
                max(60, min(1800, _safe_int(settings.get("rolling_window_seconds", 300), 300)))
            )
            self.loot_key_input.setText(str(settings.get("loot_search_key") or "F").upper())
            self.save_crops_checkbox.setChecked(bool(settings.get("save_crop_thumbnails", True)))
            self.outpost_mode_checkbox.setChecked(bool(settings.get("outpost_mode", False)))

            hotkeys = settings.get("hotkeys")
            if isinstance(hotkeys, Mapping):
                for action_key, edit in self.hotkey_inputs.items():
                    if action_key in hotkeys:
                        edit.setText(str(hotkeys[action_key]))

            self.mute_audio_checkbox.setChecked(bool(settings.get("timer_alerts_muted", False)))
            self.warn_5m_checkbox.setChecked(bool(settings.get("timer_warn_5m", True)))
            self.warn_1m_checkbox.setChecked(bool(settings.get("timer_warn_1m", True)))
            self.warn_expired_checkbox.setChecked(bool(settings.get("timer_warn_expired", True)))
        finally:
            self._loading_settings = False

    def set_overlay_lock_display(self, locked: bool) -> None:
        self._loading_settings = True
        try:
            self.overlay_lock_checkbox.setChecked(bool(locked))
        finally:
            self._loading_settings = False

    def set_hotkey_status(self, failed_actions: Sequence[str]) -> None:
        if not failed_actions:
            self.hotkey_status_label.setText("All global hotkeys active.")
            return
        labels = [HOTKEY_ACTION_LABELS.get(a, a) for a in failed_actions]
        self.hotkey_status_label.setText(
            f"Unavailable / in use: {', '.join(labels)} (tray & UI controls still active)"
        )

    def set_force_quit(self, force: bool) -> None:
        self._force_quit = bool(force)

    def set_minimize_to_tray(self, enabled: bool) -> None:
        self._minimize_to_tray = bool(enabled)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._minimize_to_tray and not self._force_quit:
            event.ignore()
            self.hide()
            self.minimized_to_tray.emit()
            return
        super().closeEvent(event)


class BugReportDialog(QDialog):
    submit_requested = Signal(str, str, str, bool)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
    ) -> None:
        super().__init__(parent)
        self._theme = theme if isinstance(theme, ThemePalette) else get_theme(theme)
        self.setWindowTitle("Send Bug Report")
        self.setMinimumWidth(520)
        self.setStyleSheet(build_dashboard_qss(self._theme, opacity=1.0))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        intro = QLabel(
            "No GitHub account required. Reports are sent anonymously via df-companion-bot "
            "with your Windows username and file paths scrubbed automatically.",
            self,
        )
        intro.setProperty("role", "muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(8)

        self.title_input = QLineEdit(self)
        self.title_input.setPlaceholderText(
            "Short summary (e.g. Loot popup not detected in SEZ)"
        )
        self.title_input.setMaxLength(140)
        form.addRow("Summary:", self.title_input)

        self.description_input = QPlainTextEdit(self)
        self.description_input.setPlaceholderText("What happened? What did you expect?")
        self.description_input.setMaximumHeight(110)
        form.addRow("Details:", self.description_input)

        self.steps_input = QPlainTextEdit(self)
        self.steps_input.setPlaceholderText("Steps to reproduce (optional)")
        self.steps_input.setMaximumHeight(70)
        form.addRow("Steps:", self.steps_input)

        layout.addLayout(form)

        self.include_diag_checkbox = QCheckBox(
            "Attach sanitized diagnostic bundle (.zip: version, OS, traces, OCR logs)",
            self,
        )
        self.include_diag_checkbox.setChecked(True)
        layout.addWidget(self.include_diag_checkbox)

        self.include_last_crop_checkbox = QCheckBox(
            "Also include last loot popup screenshot in the .zip (optional)",
            self,
        )
        self.include_last_crop_checkbox.setChecked(False)
        self.include_diag_checkbox.toggled.connect(
            self.include_last_crop_checkbox.setEnabled
        )
        layout.addWidget(self.include_last_crop_checkbox)

        self.status_label = QLabel("", self)
        self.status_label.setProperty("role", "muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.send_button = QPushButton("Send Report", self)
        self.send_button.setProperty("variant", "primary")
        self.send_button.clicked.connect(self._on_send_clicked)
        btn_row.addWidget(self.send_button)

        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_button)
        layout.addLayout(btn_row)

    def _on_send_clicked(self) -> None:
        title = self.title_input.text().strip()
        description = self.description_input.toPlainText().strip()
        steps = self.steps_input.toPlainText().strip()
        if not title or not description:
            self.status_label.setText("Please enter both a summary and details before sending.")
            return
        self.status_label.setText("Sending report...")
        self.send_button.setEnabled(False)
        self.submit_requested.emit(
            title, description, steps, self.include_diag_checkbox.isChecked()
        )

    def show_submission_result(self, ok: bool, message: str) -> None:
        self.status_label.setText(str(message))
        self.send_button.setEnabled(not ok)
        if ok:
            self.cancel_button.setText("Close")
