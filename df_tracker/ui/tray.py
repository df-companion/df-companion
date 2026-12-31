from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon


def _render_app_icon_pixmap(size: int) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    try:
        border_w = max(1.0, size * (3.0 / 64.0))
        pad = max(1.0, size * (2.0 / 64.0))
        rect = QRectF(pad, pad, size - pad * 2.0, size - pad * 2.0)
        painter.setBrush(QColor("#0b0807"))
        painter.setPen(QPen(QColor("#8a5c32"), border_w))
        painter.drawRoundedRect(rect, size * 0.125, size * 0.125)

        header = QRectF(pad * 2.0, pad * 2.0, size - pad * 4.0, size * 0.24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#9f1717"))
        painter.drawRoundedRect(header, max(1.0, size * 0.06), max(1.0, size * 0.06))

        inner_pad = max(2.0, size * (5.0 / 64.0))
        inner = QRectF(inner_pad, inner_pad, size - inner_pad * 2.0, size - inner_pad * 2.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#a8763e"), max(0.8, size * (1.2 / 64.0))))
        painter.drawRoundedRect(inner, max(1.0, size * 0.09), max(1.0, size * 0.09))

        font = QFont("Segoe UI")
        font.setPixelSize(max(6, int(round(size * 0.44))))
        font.setWeight(QFont.Weight.Black)
        painter.setFont(font)
        painter.setPen(QColor("#e8d8c0"))
        painter.drawText(
            QRectF(pad, size * 0.22, size - pad * 2.0, size * 0.72),
            Qt.AlignmentFlag.AlignCenter,
            "DF",
        )
    finally:
        painter.end()
    return pixmap


def create_app_icon(size: Optional[int] = None) -> QIcon:
    icon = QIcon()
    sizes = (16, 24, 32, 48, 64, 128, 256) if size is None else (int(size),)
    for px in sizes:
        icon.addPixmap(_render_app_icon_pixmap(px))
    return icon


class TrayController(QObject):
    toggle_dashboard_requested = Signal()
    toggle_overlay_requested = Signal()
    toggle_pause_requested = Signal()
    minimize_overlay_requested = Signal()
    toggle_lock_requested = Signal()
    manual_loot_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        *,
        icon: Optional[QIcon] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._icon = icon if icon is not None and not icon.isNull() else create_app_icon()
        self._is_offscreen = QGuiApplication.platformName().lower() == "offscreen"
        self._available = (not self._is_offscreen) and QSystemTrayIcon.isSystemTrayAvailable()

        self.menu = QMenu()
        self.dashboard_action = QAction("Show / Hide Dashboard", self.menu)
        self.overlay_action = QAction("Show / Hide Mini Overlay", self.menu)
        self.minimize_action = QAction("Minimize Mini Overlay", self.menu)
        self.pause_action = QAction("Pause Session", self.menu)
        self.lock_action = QAction("Unlock Overlay (Drag)", self.menu)
        self.manual_loot_action = QAction("Manual Loot Snapshot (Alt+Shift+F)", self.menu)
        self.quit_action = QAction("Quit DF Companion", self.menu)

        self.dashboard_action.triggered.connect(self.toggle_dashboard_requested.emit)
        self.overlay_action.triggered.connect(self.toggle_overlay_requested.emit)
        self.minimize_action.triggered.connect(self.minimize_overlay_requested.emit)
        self.pause_action.triggered.connect(self.toggle_pause_requested.emit)
        self.lock_action.triggered.connect(self.toggle_lock_requested.emit)
        self.manual_loot_action.triggered.connect(self.manual_loot_requested.emit)
        self.quit_action.triggered.connect(self.quit_requested.emit)

        self.menu.addAction(self.dashboard_action)
        self.menu.addAction(self.overlay_action)
        self.menu.addAction(self.minimize_action)
        self.menu.addSeparator()
        self.menu.addAction(self.pause_action)
        self.menu.addAction(self.lock_action)
        self.menu.addAction(self.manual_loot_action)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)

        self._tray_icon: Optional[QSystemTrayIcon] = None
        if self._available:
            tray = QSystemTrayIcon(self._icon, self)
            tray.setToolTip("DF Companion — Dead Frontier 1 Companion")
            tray.setContextMenu(self.menu)
            tray.activated.connect(self._on_activated)
            self._tray_icon = tray

    @property
    def is_available(self) -> bool:
        return self._available and self._tray_icon is not None

    @property
    def icon(self) -> QIcon:
        return self._icon

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_dashboard_requested.emit()

    def show(self) -> None:
        if self._tray_icon is not None:
            self._tray_icon.show()

    def hide(self) -> None:
        if self._tray_icon is not None:
            self._tray_icon.hide()

    def set_paused_state(self, paused: bool) -> None:
        self.pause_action.setText("Resume Session" if paused else "Pause Session")

    def set_minimized_state(self, minimized: bool) -> None:
        self.minimize_action.setText(
            "Expand Mini Overlay" if minimized else "Minimize Mini Overlay"
        )

    def set_locked_state(self, locked: bool) -> None:
        self.lock_action.setText(
            "Unlock Overlay (Drag)" if locked else "Lock Overlay (Click-Through)"
        )

    def set_status_tooltip(self, text: str) -> None:
        if self._tray_icon is not None:
            self._tray_icon.setToolTip(f"DF Companion — {text}")

    def show_notification(
        self,
        title: str,
        message: str,
        *,
        duration_ms: int = 4000,
    ) -> None:
        if self._tray_icon is not None and self._tray_icon.isVisible():
            try:
                self._tray_icon.showMessage(
                    title,
                    message,
                    QSystemTrayIcon.MessageIcon.Information,
                    int(duration_ms),
                )
            except Exception:
                pass
