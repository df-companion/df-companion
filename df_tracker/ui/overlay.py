from __future__ import annotations

import math
import sys
from typing import Mapping, Optional, Protocol, Union

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from df_tracker.core.models import (
    SessionSnapshot,
    SessionValuationSummary,
    TimerState,
)
from df_tracker.ui.charts import format_rate_compact
from df_tracker.ui.icons import make_vector_icon, make_vector_pixmap
from df_tracker.ui.themes import (
    DEFAULT_OVERLAY_OPACITY,
    DEFAULT_OVERLAY_SCALE,
    DEFAULT_THEME_ID,
    MAX_OVERLAY_OPACITY,
    MAX_OVERLAY_SCALE,
    MIN_OVERLAY_OPACITY,
    MIN_OVERLAY_SCALE,
    THEME_DF_NATIVE,
    ThemePalette,
    build_overlay_qss,
    clamp_opacity,
    clamp_scale,
    get_df_grit_pixmap,
    get_theme,
    load_hud_font,
)

OVERLAY_ROW_KEYS: tuple[str, ...] = (
    "live_xp_rate",
    "rolling_xp_rate",
    "xp_rate",
    "base_xp_rate",
    "eta",
    "money_rate",
    "session",
    "last_loot",
    "timer",
    "hotkeys",
)

DEFAULT_OVERLAY_ROW_VISIBILITY: dict[str, bool] = {
    "live_xp_rate": True,
    "rolling_xp_rate": False,
    "xp_rate": True,
    "base_xp_rate": False,
    "eta": True,
    "money_rate": True,
    "session": True,
    "last_loot": True,
    "timer": True,
    "hotkeys": True,
}

MAX_TIMER_NAME_CHARS = 24

STATUS_KEYS: tuple[str, ...] = ("tracking", "waiting", "paused", "error")

_STATUS_LABELS: dict[str, str] = {
    "tracking": "TRACKING",
    "waiting": "WAITING",
    "paused": "PAUSED",
    "error": "ERROR",
}


class ClickThroughHelperProtocol(Protocol):
    def set_click_through(self, hwnd: int, enabled: bool) -> int: ...


def normalize_overlay_status(raw_status: str) -> str:
    token = str(raw_status or "").strip().lower()
    if token in STATUS_KEYS:
        return token
    if "track" in token or "active" in token:
        return "tracking"
    if "pause" in token:
        return "paused"
    if "err" in token or "fail" in token:
        return "error"
    return "waiting"


def format_duration_hms(seconds: float) -> str:
    val = float(seconds)
    if not math.isfinite(val):
        return "00:00:00"
    total = max(0, int(round(val)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_eta_compact(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--"
    val = float(seconds)
    if not math.isfinite(val):
        return "--"
    if val <= 0.0:
        return "READY"
    total = int(round(val))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_countdown(seconds: float) -> str:
    val = float(seconds)
    if not math.isfinite(val):
        return "00:00"
    total = max(0, int(round(val)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class _GrittyOverlayFrame(QFrame):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._gritty_enabled = False
        self._accent_hex = "#9e7a4e"
        self._shadow_hex = "#21160c"

    def set_gritty(self, enabled: bool, accent_hex: str, shadow_hex: str) -> None:
        self._gritty_enabled = bool(enabled)
        self._accent_hex = accent_hex
        self._shadow_hex = shadow_hex
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self._gritty_enabled:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            rect = QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)
            grit = get_df_grit_pixmap()
            if grit is not None:
                painter.setOpacity(0.55)
                painter.drawTiledPixmap(rect, grit)
                painter.setOpacity(1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(self._shadow_hex), 1.0))
            painter.drawRect(rect)
            painter.setBrush(QColor(self._accent_hex))
            painter.setPen(QPen(QColor("#0a0705"), 0.8))
            for rx, ry in (
                (5.0, 5.0),
                (self.width() - 5.0, 5.0),
                (5.0, self.height() - 5.0),
                (self.width() - 5.0, self.height() - 5.0),
            ):
                painter.drawEllipse(QPointF(rx, ry), 1.9, 1.9)
        finally:
            painter.end()


class MiniHudOverlay(QWidget):
    position_changed = Signal(int, int)
    lock_changed = Signal(bool)
    minimized_changed = Signal(bool)
    pause_toggle_requested = Signal()
    resized = Signal()

    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        opacity: float = DEFAULT_OVERLAY_OPACITY,
        scale: float = DEFAULT_OVERLAY_SCALE,
        locked: bool = True,
        win32_helper: Optional[ClickThroughHelperProtocol] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("overlayRoot")
        load_hud_font()
        self._minimized = False

        self._theme: ThemePalette = get_theme(theme)
        self._opacity: float = clamp_opacity(
            opacity, minimum=MIN_OVERLAY_OPACITY, maximum=MAX_OVERLAY_OPACITY
        )
        self._scale: float = clamp_scale(
            scale, minimum=MIN_OVERLAY_SCALE, maximum=MAX_OVERLAY_SCALE
        )
        self._locked: bool = bool(locked)
        self._win32_helper: Optional[ClickThroughHelperProtocol] = win32_helper
        self._explicit_win32_helper = win32_helper is not None

        self._status_state: str = "waiting"
        self._status_dot_color: str = self._theme.status_waiting
        self._timer_alert_level: str = "none"
        self._timer_flash_on: bool = False
        self._dragging: bool = False
        self._drag_offset: QPoint = QPoint(0, 0)

        self._row_visibility: dict[str, bool] = dict(DEFAULT_OVERLAY_ROW_VISIBILITY)
        self._row_widgets: dict[str, QWidget] = {}
        self._cached_text_labels: list[QLabel] = []
        self._hotkeys: dict[str, str] = {}
        self._paused: bool = False
        self._last_verdict_text: str = "Waiting for loot..."
        self._last_verdict_style: str = ""

        self._flash_timer = QTimer(self)
        self._flash_timer.setInterval(550)
        self._flash_timer.timeout.connect(self.advance_flash_phase)

        self._setup_window_attributes()
        self._build_ui()
        self._apply_style()
        self.set_status("waiting")
        self.set_locked(self._locked)

    def _setup_window_attributes(self) -> None:
        base_flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if self._locked:
            base_flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(base_flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._frame = _GrittyOverlayFrame(self)
        self._frame.setObjectName("overlayFrame")
        frame_layout = QVBoxLayout(self._frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(0)

        header = QFrame(self._frame)
        header.setObjectName("overlayHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(6, 2, 5, 2)
        header_layout.setSpacing(4)

        self._status_dot = QLabel(header)
        self._status_dot.setObjectName("overlayStatusDot")
        self._status_dot.setFixedSize(9, 9)
        header_layout.addWidget(self._status_dot)

        self._title_label = QLabel("DF", header)
        self._title_label.setObjectName("overlayTitle")
        header_layout.addWidget(self._title_label)

        self._minimized_label = QLabel("0 XP/hr | $0/hr", header)
        self._minimized_label.setObjectName("overlayMinimizedText")
        self._minimized_label.setVisible(False)
        header_layout.addWidget(self._minimized_label)

        header_layout.addStretch(1)

        self._status_label = QLabel("WAITING", header)
        self._status_label.setObjectName("overlayStatusText")
        self._status_label.setVisible(False)
        header_layout.addWidget(self._status_label)

        self.pause_button = QPushButton("", header)
        self.pause_button.setObjectName("overlayPauseButton")
        self.pause_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pause_button.setFixedSize(20, 18)
        self.pause_button.setIconSize(QSize(12, 12))
        self.pause_button.setToolTip("Pause / Resume")
        self.pause_button.clicked.connect(self.pause_toggle_requested.emit)
        header_layout.addWidget(self.pause_button)

        self._lock_badge = QLabel("", header)
        self._lock_badge.setObjectName("overlayLockBadge")
        self._lock_badge.setFixedSize(18, 18)
        self._lock_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self._lock_badge)

        self.minimize_button = QPushButton("", header)
        self.minimize_button.setObjectName("overlayMinimizeButton")
        self.minimize_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.minimize_button.setFixedSize(20, 18)
        self.minimize_button.setIconSize(QSize(12, 12))
        self.minimize_button.setToolTip("Minimize / expand")
        self.minimize_button.clicked.connect(
            lambda: self.set_minimized(not self._minimized)
        )
        header_layout.addWidget(self.minimize_button)

        frame_layout.addWidget(header)

        content = QWidget(self._frame)
        self._content = content
        content.setObjectName("overlayContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(5, 3, 5, 4)
        content_layout.setSpacing(2)

        live_xp_row, self._live_xp_value_label, self._live_xp_key_label = self._create_kpi_row(
            content, "LIVE (60S)", "0 /hr", value_role="xp"
        )
        self._row_widgets["live_xp_rate"] = live_xp_row
        content_layout.addWidget(live_xp_row)

        rolling_xp_row, self._rolling_xp_value_label, self._rolling_xp_key_label = self._create_kpi_row(
            content, "AVG (5M)", "0 /hr", value_role="xp"
        )
        self._row_widgets["rolling_xp_rate"] = rolling_xp_row
        content_layout.addWidget(rolling_xp_row)

        xp_row, self._xp_value_label, _ = self._create_kpi_row(
            content, "SESSION EXP", "0 /hr", value_role="xp"
        )
        self._row_widgets["xp_rate"] = xp_row
        content_layout.addWidget(xp_row)

        base_row, self._base_xp_label, _ = self._create_kpi_row(
            content, "BASE EXP", "0 /hr (1.0x)", value_role="boost"
        )
        self._row_widgets["base_xp_rate"] = base_row
        content_layout.addWidget(base_row)

        eta_row, self._eta_label, _ = self._create_kpi_row(
            content, "LEVEL ETA", "--", value_role="value"
        )
        self._row_widgets["eta"] = eta_row
        content_layout.addWidget(eta_row)

        money_row = QFrame(content)
        money_row.setProperty("hudRow", True)
        money_layout = QVBoxLayout(money_row)
        money_layout.setContentsMargins(6, 2, 6, 2)
        money_layout.setSpacing(2)

        money_top = QHBoxLayout()
        money_top.setContentsMargins(0, 0, 0, 0)
        money_top.setSpacing(6)
        money_key = QLabel("TOTAL $ / HR", money_row)
        money_key.setProperty("hudRole", "label")
        self._money_value_label = QLabel("$0 /hr", money_row)
        self._money_value_label.setProperty("hudRole", "cash")
        self._money_value_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        money_top.addWidget(money_key)
        money_top.addStretch(1)
        money_top.addWidget(self._money_value_label)
        money_layout.addLayout(money_top)

        self._money_breakdown_label = QLabel("Cash $0 | Scrap $0 | Sell $0", money_row)
        self._money_breakdown_label.setProperty("hudRole", "sub")
        money_layout.addWidget(self._money_breakdown_label)

        self._row_widgets["money_rate"] = money_row
        content_layout.addWidget(money_row)

        session_row, self._session_label, _ = self._create_kpi_row(
            content, "SESSION", "00:00:00 | +0 XP | 0D", value_role="sub"
        )
        self._row_widgets["session"] = session_row
        content_layout.addWidget(session_row)

        loot_row = QFrame(content)
        loot_row.setProperty("hudRow", True)
        loot_layout = QVBoxLayout(loot_row)
        loot_layout.setContentsMargins(6, 2, 6, 2)
        loot_layout.setSpacing(1)

        loot_top = QHBoxLayout()
        loot_top.setContentsMargins(0, 0, 0, 0)
        loot_top.setSpacing(6)
        loot_key = QLabel("LOOT", loot_row)
        loot_key.setProperty("hudRole", "label")
        self._last_loot_label = QLabel("Ready", loot_row)
        self._last_loot_label.setProperty("hudRole", "sub")
        self._last_loot_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        loot_top.addWidget(loot_key)
        loot_top.addStretch(1)
        loot_top.addWidget(self._last_loot_label)
        loot_layout.addLayout(loot_top)

        self._loot_verdict_label = QLabel("Waiting for loot...", loot_row)
        self._loot_verdict_label.setProperty("hudRole", "sub")
        self._loot_verdict_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        loot_layout.addWidget(self._loot_verdict_label)
        self._current_loot_label = self._last_loot_label

        self._row_widgets["last_loot"] = loot_row
        content_layout.addWidget(loot_row)

        self._timer_strip = QFrame(content)
        self._timer_strip.setObjectName("overlayTimerStrip")
        self._timer_strip.setProperty("alertLevel", "none")
        self._timer_strip.setProperty("flashOn", "false")
        timer_layout = QHBoxLayout(self._timer_strip)
        timer_layout.setContentsMargins(6, 2, 6, 2)
        timer_layout.setSpacing(6)

        timer_tag = QLabel("NEXT TIMER", self._timer_strip)
        timer_tag.setProperty("hudRole", "label")
        self._timer_label = QLabel("No active timers", self._timer_strip)
        self._timer_label.setObjectName("overlayTimerLabel")
        self._timer_label.setProperty("alertActive", "false")
        self._timer_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        timer_layout.addWidget(timer_tag)
        timer_layout.addStretch(1)
        timer_layout.addWidget(self._timer_label)

        self._row_widgets["timer"] = self._timer_strip
        content_layout.addWidget(self._timer_strip)

        self._hotkeys_strip = QLabel("", content)
        self._hotkeys_strip.setObjectName("overlayHotkeysStrip")
        self._hotkeys_strip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._row_widgets["hotkeys"] = self._hotkeys_strip
        content_layout.addWidget(self._hotkeys_strip)

        frame_layout.addWidget(content)
        outer.addWidget(self._frame)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        self._cached_text_labels = [
            w for w in self.findChildren(QLabel) if w is not self._status_dot
        ]
        for key, visible in self._row_visibility.items():
            if key in self._row_widgets:
                self._row_widgets[key].setVisible(visible)
        self._refresh_hotkey_hints()

    @staticmethod
    def _create_kpi_row(
        parent: QWidget,
        title: str,
        initial_value: str,
        *,
        value_role: str = "value",
    ) -> tuple[QFrame, QLabel, QLabel]:
        row = QFrame(parent)
        row.setProperty("hudRow", True)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(8)
        key_label = QLabel(title, row)
        key_label.setProperty("hudRole", "label")
        val_label = QLabel(initial_value, row)
        val_label.setProperty("hudRole", value_role)
        val_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(key_label)
        layout.addStretch(1)
        layout.addWidget(val_label)
        return row, val_label, key_label

    @property
    def theme_id(self) -> str:
        return self._theme.id

    @property
    def overlay_opacity(self) -> float:
        return self._opacity

    @property
    def overlay_scale(self) -> float:
        return self._scale

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def status_state(self) -> str:
        return self._status_state

    @property
    def status_dot_color(self) -> str:
        return self._status_dot_color

    @property
    def timer_alert_level(self) -> str:
        return self._timer_alert_level

    @property
    def timer_flash_on(self) -> bool:
        return self._timer_flash_on

    def kpi_texts(self) -> dict[str, str]:
        return {
            "live_xp_rate": self._live_xp_value_label.text(),
            "rolling_xp_rate": self._rolling_xp_value_label.text(),
            "xp_rate": self._xp_value_label.text(),
            "base_xp_rate": self._base_xp_label.text(),
            "eta": self._eta_label.text(),
            "money_rate": self._money_value_label.text(),
            "money_breakdown": self._money_breakdown_label.text(),
            "session": self._session_label.text(),
            "last_loot": self._last_loot_label.text(),
            "timer": self._timer_label.text(),
            "status": self._status_label.text(),
            "minimized": self._minimized_label.text(),
            "hotkeys": self._hotkeys_strip.text(),
        }

    def set_hotkeys(self, bindings: Mapping[str, str]) -> None:
        self._hotkeys = {str(k): str(v).strip() for k, v in bindings.items() if str(v).strip()}
        self._refresh_hotkey_hints()
        self._grow_to_fit_text()

    def _refresh_header_icons(self) -> None:
        icon_color = self._theme.text_primary
        self._lock_badge.setPixmap(
            make_vector_pixmap("lock" if self._locked else "unlock", icon_color, 13)
        )
        self.pause_button.setIcon(
            make_vector_icon("play" if self._paused else "pause", icon_color, 12)
        )
        self.minimize_button.setIcon(
            make_vector_icon("expand" if self._minimized else "minimize", icon_color, 12)
        )

    def _refresh_hotkey_hints(self) -> None:
        lk = self._hotkeys.get("toggle_lock", "Alt+Shift+L")
        ps = self._hotkeys.get("toggle_pause", "Alt+Shift+P")
        mn = self._hotkeys.get("minimize_overlay", "Alt+Shift+M")
        ft = self._hotkeys.get("manual_loot", "Alt+Shift+F")
        yp = self._hotkeys.get("loot_pass", "Alt+Shift+Y")
        np_ = self._hotkeys.get("loot_fail", "Alt+Shift+N")
        self._hotkeys_strip.setText(f"Loot {ft} | Ok {yp} | Bad {np_} | Lock {lk}")
        lock_state = "Locked (click-through)" if self._locked else "Unlocked (drag)"
        self._lock_badge.setToolTip(f"{lock_state} [{lk}]")
        self.pause_button.setToolTip(f"Pause / Resume [{ps}]")
        self.minimize_button.setToolTip(f"Minimize / Expand [{mn}]")

    def set_current_loot(
        self,
        entry: Optional[Any],
        *,
        min_take_value: int = 10_000,
    ) -> None:
        from df_tracker.core.valuation import evaluate_loot_verdict

        if entry is None:
            self._set_label_text(self._last_loot_label, "Ready")
            self._last_loot_label.setProperty("_fb_state", None)
            self._last_loot_label.setStyleSheet("")
            self._last_verdict_text = "Waiting for loot..."
            self._last_verdict_style = ""
            self._set_label_text(self._loot_verdict_label, self._last_verdict_text)
            self._loot_verdict_label.setStyleSheet("")
            return

        val = (
            entry.cash_value
            if getattr(entry, "kind", "item") == "cash"
            else max(entry.scrap_value, entry.market_value)
        )
        qty = max(1, int(getattr(entry, "quantity", 1)))
        name = str(entry.item_name or "Item")
        if len(name) > 22:
            name = name[:21] + "..."
        qty_sfx = f" x{qty}" if qty > 1 else ""
        _, g1 = self._set_label_text(
            self._last_loot_label,
            f"{name}{qty_sfx} | ${val:,}",
        )
        self._last_loot_label.setProperty("_fb_state", None)
        self._last_loot_label.setStyleSheet("")
        label, state = evaluate_loot_verdict(
            val,
            entry.best_action,
            min_take_value,
            discarded=bool(getattr(entry, "discarded", False)),
        )
        color = {
            "take": self._theme.accent_boost,
            "skip": self._theme.accent_warning,
            "discarded": self._theme.text_muted,
        }.get(state, self._theme.text_secondary)
        _, g2 = self._set_label_text(self._loot_verdict_label, label)
        verdict_style = f"color: {color}; font-weight: 800;"
        self._loot_verdict_label.setStyleSheet(verdict_style)
        self._last_verdict_text = label
        self._last_verdict_style = verdict_style
        if g1 or g2:
            self._grow_to_fit_text()

    def set_loot_feedback(self, state: str, message: str) -> None:
        if state == "idle":
            _, grew = self._set_label_text(self._loot_verdict_label, self._last_verdict_text)
            self._loot_verdict_label.setStyleSheet(self._last_verdict_style)
            if grew:
                self._grow_to_fit_text()
            return
        text = str(message or "").strip() or "Ready"
        if len(text) > 36:
            text = text[:33].rstrip() + "..."
        if state == "scanning":
            _, grew = self._set_label_text(self._loot_verdict_label, "Scanning loot...")
            self._loot_verdict_label.setStyleSheet(
                f"color: {self._theme.accent_warning}; font-weight: 700;"
            )
            if grew:
                self._grow_to_fit_text()
            return
        if state == "verified":
            _, grew = self._set_label_text(self._loot_verdict_label, f"OK: {text}")
            self._loot_verdict_label.setStyleSheet(
                f"color: {self._theme.accent_boost}; font-weight: 700;"
            )
            if grew:
                self._grow_to_fit_text()
            return
        if state in ("missed", "removed"):
            _, grew = self._set_label_text(self._loot_verdict_label, text)
            color = self._theme.accent_danger if state == "missed" else self._theme.text_muted
            self._loot_verdict_label.setStyleSheet(f"color: {color}; font-weight: 700;")
            if grew:
                self._grow_to_fit_text()
            return
        _, grew = self._set_label_text(self._last_loot_label, text)
        color = {
            "captured": self._theme.accent_boost,
        }.get(state, self._theme.text_muted)
        if self._last_loot_label.property("_fb_state") != state:
            self._last_loot_label.setProperty("_fb_state", state)
            self._last_loot_label.setStyleSheet(f"color: {color};")
        if grew:
            self._grow_to_fit_text()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            build_overlay_qss(
                self._theme,
                opacity=self._opacity,
                scale=self._scale,
            )
        )
        self._frame.set_gritty(
            self._theme.id == THEME_DF_NATIVE,
            self._theme.border_accent,
            self._theme.border_shadow,
        )
        self._fit_to_content()
        dot_size = max(7, int(round(9 * self._scale)))
        self._status_dot.setFixedSize(dot_size, dot_size)
        self._refresh_status_dot_style()
        self._refresh_header_icons()
        self._fit_to_content()

    def _refresh_status_dot_style(self) -> None:
        color = getattr(self._theme, f"status_{self._status_state}")
        self._status_dot_color = color
        radius = max(3, self._status_dot.width() // 2)
        self._status_dot.setStyleSheet(
            f"background-color: {color}; border-radius: {radius}px; border: 1px solid rgba(0, 0, 0, 140);"
        )

    def _repolish(self, widget: QWidget) -> None:
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)
        widget.update()

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self._apply_style()

    def set_overlay_opacity(self, opacity: float) -> float:
        self._opacity = clamp_opacity(
            opacity, minimum=MIN_OVERLAY_OPACITY, maximum=MAX_OVERLAY_OPACITY
        )
        self._apply_style()
        return self._opacity

    def set_scale(self, scale: float) -> float:
        self._scale = clamp_scale(
            scale, minimum=MIN_OVERLAY_SCALE, maximum=MAX_OVERLAY_SCALE
        )
        self._apply_style()
        return self._scale

    def set_row_visible(self, row_key: str, visible: bool) -> None:
        if row_key not in self._row_widgets:
            raise KeyError(f"Unknown overlay row key: {row_key!r}")
        flag = bool(visible)
        self._row_visibility[row_key] = flag
        self._row_widgets[row_key].setVisible(flag)
        self._fit_to_content()
        self.resize(self.sizeHint())

    def set_visible_rows(self, rows: Mapping[str, bool]) -> None:
        for key, visible in rows.items():
            if key in self._row_widgets:
                self._row_visibility[key] = bool(visible)
                self._row_widgets[key].setVisible(bool(visible))
        self._fit_to_content()
        self.resize(self.sizeHint())

    def is_row_visible(self, row_key: str) -> bool:
        if row_key not in self._row_visibility:
            raise KeyError(f"Unknown overlay row key: {row_key!r}")
        return self._row_visibility[row_key]

    @property
    def is_minimized(self) -> bool:
        return self._minimized

    def _text_labels(self) -> list[QLabel]:
        return self._cached_text_labels

    def _grow_to_fit_text(self) -> None:
        # Only grow here: shrinking on every tick would make the overlay jitter.
        if any(
            label.isVisibleTo(self) and label.sizeHint().width() > label.minimumWidth()
            for label in self._text_labels()
        ):
            self._fit_to_content()

    def _fit_to_content(self) -> None:
        self.setMinimumWidth(0 if self._minimized else int(round(205 * self._scale)))
        self.setMinimumHeight(0)
        for label in self._text_labels():
            label.ensurePolished()
            label.setMinimumWidth(label.sizeHint().width())
        # Size hints flow inside-out, so nested layouts must refresh before their parents.
        widgets = [self, *self.findChildren(QWidget)]
        for widget in reversed(widgets):
            layout = widget.layout()
            if layout is not None:
                layout.invalidate()
                layout.activate()
                widget.updateGeometry()
        self.adjustSize()

    def set_locked(self, locked: bool) -> None:
        self._locked = bool(locked)
        if self._locked:
            self._dragging = False
        # A locked overlay ignores clicks, so only offer buttons when they can be pressed.
        self.minimize_button.setVisible(not self._locked)
        self.pause_button.setVisible(not self._locked or self._paused)
        self._refresh_header_icons()
        self._refresh_hotkey_hints()
        self._fit_to_content()

        was_visible = self.isVisible()
        flags = self.windowFlags()
        if self._locked:
            flags |= Qt.WindowType.WindowTransparentForInput
        else:
            flags &= ~Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        if was_visible:
            self.show()

        self._apply_native_click_through(self._locked)
        self.lock_changed.emit(self._locked)

    def _apply_native_click_through(self, enabled: bool) -> None:
        if self._explicit_win32_helper and self._win32_helper is not None:
            self._win32_helper.set_click_through(int(self.winId()), enabled)
            return

        if sys.platform != "win32":
            return
        if QGuiApplication.platformName().lower() == "offscreen":
            return

        if self._win32_helper is None:
            from df_tracker.capture.win32_window import Win32WindowHelper

            self._win32_helper = Win32WindowHelper()
        try:
            self._win32_helper.set_click_through(int(self.winId()), enabled)
        except Exception:
            pass

    def set_status(self, status: str, message: Optional[str] = None) -> None:
        self._status_state = normalize_overlay_status(status)
        self._paused = self._status_state == "paused"
        self.pause_button.setVisible(not self._locked or self._paused)
        self._refresh_header_icons()
        self._status_label.setText(
            message.upper() if message else _STATUS_LABELS[self._status_state]
        )
        self._grow_to_fit_text()
        self._refresh_status_dot_style()

    def set_minimized(self, minimized: bool) -> None:
        flag = bool(minimized)
        if flag == self._minimized:
            return
        self._minimized = flag
        self._content.setVisible(not flag)
        self._title_label.setVisible(not flag)
        self._minimized_label.setVisible(flag)
        self._refresh_header_icons()
        self._fit_to_content()
        self.minimized_changed.emit(flag)

    @staticmethod
    def _set_label_text(label: QLabel, text: str) -> tuple[bool, bool]:
        prev = label.text()
        if prev == text:
            return False, False
        label.setText(text)
        return True, len(text) > len(prev)

    def update_snapshot(
        self,
        snapshot: SessionSnapshot,
        *,
        valuation: Optional[SessionValuationSummary] = None,
    ) -> None:
        grew = False
        live_s = int(round(snapshot.live_window_seconds))
        _, g = self._set_label_text(self._live_xp_key_label, f"LIVE ({live_s}S)")
        grew = grew or g
        _, g = self._set_label_text(
            self._live_xp_value_label,
            f"{format_rate_compact(snapshot.live_xp_per_hour)} /hr",
        )
        grew = grew or g

        roll_s = int(round(snapshot.rolling_window_seconds))
        roll_lbl = f"{roll_s // 60}M" if roll_s >= 60 and roll_s % 60 == 0 else f"{roll_s}S"
        _, g = self._set_label_text(self._rolling_xp_key_label, f"AVG ({roll_lbl})")
        grew = grew or g
        _, g = self._set_label_text(
            self._rolling_xp_value_label,
            f"{format_rate_compact(snapshot.rolling_xp_per_hour)} /hr",
        )
        grew = grew or g

        xp_rate_str = f"{format_rate_compact(snapshot.session_xp_per_hour)} /hr"
        _, g = self._set_label_text(self._xp_value_label, xp_rate_str)
        grew = grew or g

        base_str = (
            f"{format_rate_compact(snapshot.base_xp_per_hour)} /hr "
            f"({snapshot.boost_multiplier:.2g}x)"
        )
        _, g = self._set_label_text(self._base_xp_label, base_str)
        grew = grew or g

        _, g = self._set_label_text(
            self._eta_label, format_eta_compact(snapshot.level_up_eta_seconds)
        )
        grew = grew or g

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

        if snapshot.active_seconds > 0.0:
            total_money_per_hr = combined_total * 3600.0 / snapshot.active_seconds
        else:
            total_money_per_hr = 0.0

        _, g = self._set_label_text(
            self._money_value_label,
            f"{format_rate_compact(total_money_per_hr, prefix='$')} /hr",
        )
        grew = grew or g
        _, g = self._set_label_text(
            self._money_breakdown_label,
            f"Cash {format_rate_compact(cash_total, prefix='$')} | "
            f"Scrap {format_rate_compact(scrap_total, prefix='$')} | "
            f"Sell {format_rate_compact(market_total, prefix='$')}",
        )
        grew = grew or g

        _, g = self._set_label_text(
            self._minimized_label,
            f"{format_rate_compact(snapshot.session_xp_per_hour)} XP/hr | "
            f"{format_rate_compact(total_money_per_hr, prefix='$')}/hr",
        )
        grew = grew or g

        net_prefix = "+" if snapshot.net_xp >= 0 else ""
        _, g = self._set_label_text(
            self._session_label,
            f"{format_duration_hms(snapshot.active_seconds)} | "
            f"{net_prefix}{format_rate_compact(snapshot.net_xp)} XP | "
            f"{snapshot.deaths}D",
        )
        grew = grew or g
        if grew:
            self._grow_to_fit_text()

    def update_timer(self, timer_state: Optional[TimerState]) -> None:
        if timer_state is None:
            self._set_label_text(self._timer_label, "No active timers")
            self._set_timer_alert_level("none")
            return

        remaining = max(0.0, float(timer_state.remaining_seconds))
        countdown = "EXPIRED" if timer_state.is_expired else format_countdown(remaining)
        name = timer_state.timer.name
        if len(name) > MAX_TIMER_NAME_CHARS:
            name = name[: MAX_TIMER_NAME_CHARS - 3].rstrip() + "..."
        _, grew = self._set_label_text(self._timer_label, f"{name} | {countdown}")
        if grew:
            self._grow_to_fit_text()

        if timer_state.is_expired or remaining <= 60.0:
            self._set_timer_alert_level("red")
        elif remaining <= 300.0:
            self._set_timer_alert_level("amber")
        else:
            self._set_timer_alert_level("normal")

    def _set_timer_alert_level(self, level: str) -> None:
        if level == self._timer_alert_level:
            return
        self._timer_alert_level = level
        if level in ("amber", "red"):
            self._timer_flash_on = True
            if not self._flash_timer.isActive():
                self._flash_timer.start()
        else:
            self._timer_flash_on = False
            if self._flash_timer.isActive():
                self._flash_timer.stop()

        self._apply_timer_strip_properties()

    def _apply_timer_strip_properties(self) -> None:
        alert_active = self._timer_alert_level in ("amber", "red")
        self._timer_strip.setProperty("alertLevel", self._timer_alert_level)
        self._timer_strip.setProperty("flashOn", "true" if self._timer_flash_on else "false")
        self._timer_label.setProperty("alertActive", "true" if alert_active else "false")
        self._repolish(self._timer_strip)
        self._repolish(self._timer_label)

    def advance_flash_phase(self) -> bool:
        if self._timer_alert_level not in ("amber", "red"):
            self._timer_flash_on = False
            self._apply_timer_strip_properties()
            return False
        self._timer_flash_on = not self._timer_flash_on
        self._apply_timer_strip_properties()
        return self._timer_flash_on

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._locked and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._dragging:
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._locked and self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.position_changed.emit(self.x(), self.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._flash_timer.isActive():
            self._flash_timer.stop()
        super().closeEvent(event)
