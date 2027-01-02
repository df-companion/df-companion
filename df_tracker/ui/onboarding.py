from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional, Union

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from df_tracker.ui.hotkeys import DEFAULT_HOTKEYS
from df_tracker.ui.icons import make_vector_pixmap
from df_tracker.ui.themes import DEFAULT_THEME_ID, ThemePalette, get_theme

_REFERENCE_SCREENSHOT_PATH = (
    Path(__file__).resolve().parent / "assets" / "df1_tutorial_inner_city.jpg"
)


def _build_annotated_df1_pixmap(target_width: int = 520) -> QPixmap:
    base = QPixmap(str(_REFERENCE_SCREENSHOT_PATH))
    if base.isNull():
        base = QPixmap(960, 540)
        base.fill(QColor("#14100d"))
    scaled = base.scaledToWidth(
        target_width, Qt.TransformationMode.SmoothTransformation
    )
    w = scaled.width()
    h = scaled.height()

    painter = QPainter(scaled)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    label_font = QFont("Segoe UI", 8, QFont.Weight.Bold)
    painter.setFont(label_font)

    boxes = (
        ("1. XP", 0.005, 0.174, 0.160, 0.038, QColor("#57d947"), "right"),
        ("2. CASH", 0.005, 0.244, 0.115, 0.036, QColor("#f2c94c"), "right"),
        ("3. LOOT", 0.382, 0.340, 0.236, 0.345, QColor("#e0533c"), "top"),
    )
    for label, rx, ry, rw, rh, color, anchor in boxes:
        rect = QRect(int(rx * w), int(ry * h), int(rw * w), int(rh * h))
        fill = QColor(color)
        fill.setAlpha(32)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.fillRect(rect, fill)
        painter.setPen(QPen(color, 2))
        painter.drawRect(rect)

        pill_w = painter.fontMetrics().horizontalAdvance(label) + 10
        pill_h = painter.fontMetrics().height() + 4
        if anchor == "right":
            px = rect.right() + 6
            py = rect.center().y() - pill_h // 2
        else:
            px = rect.left()
            py = max(4, rect.top() - pill_h - 4)
        pill = QRect(px, py, pill_w, pill_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(pill, 4, 4)
        painter.setPen(QColor("#0f0c0a"))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)

    painter.end()
    return scaled


class OnboardingWizardDialog(QDialog):
    calibrate_requested = Signal()
    customize_overlay_requested = Signal()

    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        hotkeys: Optional[Mapping[str, str]] = None,
        window_detected: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._theme = get_theme(theme)
        self._hotkeys = dict(DEFAULT_HOTKEYS)
        if hotkeys:
            self._hotkeys.update({str(k): str(v) for k, v in hotkeys.items()})
        self._window_detected = bool(window_detected)

        self.setWindowTitle("Welcome to DF Companion")
        self.setMinimumSize(560, 480)
        self.resize(600, 520)
        self.setModal(False)

        self._build_ui()
        self._update_step_ui()

    @property
    def current_step(self) -> int:
        return self.stack.currentIndex()

    @property
    def step_count(self) -> int:
        return self.stack.count()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(12)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_welcome_page())
        self.stack.addWidget(self._build_calibrate_page())
        self.stack.addWidget(self._build_exp_analytics_page())
        self.stack.addWidget(self._build_loot_ocr_page())
        self.stack.addWidget(self._build_timers_themes_page())
        self.stack.addWidget(self._build_shortcuts_page())
        root.addWidget(self.stack, stretch=1)

        footer = QHBoxLayout()
        footer.setSpacing(8)

        self.step_label = QLabel("Step 1 of 6", self)
        self.step_label.setProperty("role", "muted")
        footer.addWidget(self.step_label)
        footer.addStretch(1)

        self.skip_button = QPushButton("Skip", self)
        self.skip_button.setFlat(True)
        self.skip_button.clicked.connect(self.reject)
        footer.addWidget(self.skip_button)

        self.back_button = QPushButton("Back", self)
        self.back_button.clicked.connect(self.go_back)
        footer.addWidget(self.back_button)

        self.next_button = QPushButton("Next", self)
        self.next_button.setProperty("variant", "primary")
        self.next_button.clicked.connect(self._on_next_clicked)
        footer.addWidget(self.next_button)

        root.addLayout(footer)

    def _make_card(self, parent: QWidget, items: tuple[tuple[str, str], ...]) -> QFrame:
        card = QFrame(parent)
        card.setProperty("card", True)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        for heading, desc in items:
            lbl = QLabel(f"<b>{heading}:</b> {desc}", card)
            lbl.setWordWrap(True)
            layout.addWidget(lbl)
        return card

    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(12)

        title = QLabel("Track Dead Frontier in Real Time", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        body = QLabel(
            "DF Companion works just like taking a screenshot — it never touches, "
            "edits, or modifies Dead Frontier's game files or your account. "
            "Everything runs 100% locally on your PC, and your stats stay private "
            "on your computer.",
            page,
        )
        body.setWordWrap(True)
        layout.addWidget(body)

        session_note = QLabel(
            "Sessions auto-start whenever you enter Inner City and auto-stop & "
            "save when you return to Outpost (configurable anytime in Settings).",
            page,
        )
        session_note.setProperty("role", "muted")
        session_note.setWordWrap(True)
        layout.addWidget(session_note)

        disclaimer_card = QFrame(page)
        disclaimer_card.setProperty("card", True)
        disclaimer_card.setStyleSheet(
            "border: 1px solid rgba(217, 90, 61, 150); "
            "background-color: rgba(217, 90, 61, 28); border-radius: 6px;"
        )
        dc_layout = QVBoxLayout(disclaimer_card)
        dc_layout.setContentsMargins(12, 10, 12, 10)
        dc_layout.setSpacing(4)
        disclaimer_lbl = QLabel(
            "<b>Unofficial Tool — Use at Your Own Risk:</b> Dead Frontier no longer "
            "formally approves player-made scripts or tools, and enforcement rules can "
            "be ambiguous. DF Companion only captures pixels like a screenshot and "
            "performs zero in-game actions, but using any third-party tool is strictly "
            "at your own risk.",
            disclaimer_card,
        )
        disclaimer_lbl.setWordWrap(True)
        dc_layout.addWidget(disclaimer_lbl)
        layout.addWidget(disclaimer_card)

        status_card = QFrame(page)
        status_card.setProperty("card", True)
        sc_layout = QVBoxLayout(status_card)
        sc_layout.setContentsMargins(14, 12, 14, 12)
        sc_layout.setSpacing(4)
        status_text = (
            "Dead Frontier client detected — ready to calibrate."
            if self._window_detected
            else "Tip: Launch Dead Frontier in Windowed or Borderless mode before calibrating."
        )
        status_lbl = QLabel(status_text, status_card)
        status_lbl.setWordWrap(True)
        sc_layout.addWidget(status_lbl)
        layout.addWidget(status_card)
        layout.addStretch(1)
        return page

    def _build_calibrate_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(8)

        title = QLabel("Align 3 Simple Boxes", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        body = QLabel(
            "When you calibrate, DF Companion hides itself and lets you draw 3 "
            "boxes over your live game just like Windows Snipping Tool:",
            page,
        )
        body.setWordWrap(True)
        layout.addWidget(body)

        self.screenshot_preview_label = QLabel(page)
        self.screenshot_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screenshot_preview_label.setStyleSheet(
            "border: 1px solid rgba(168, 118, 62, 140); border-radius: 6px; padding: 2px;"
        )
        self.screenshot_preview_label.setPixmap(_build_annotated_df1_pixmap(520))
        layout.addWidget(self.screenshot_preview_label, alignment=Qt.AlignmentFlag.AlignCenter)

        hint = QLabel(
            "1. XP Line (top-left)  ·  2. Cash Line (press S to skip)  ·  3. Center Loot Popup",
            page,
        )
        hint.setProperty("role", "muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)

        self.calibrate_button = QPushButton("Calibrate from Game", page)
        self.calibrate_button.setProperty("variant", "primary")
        self.calibrate_button.setMinimumHeight(34)
        self.calibrate_button.clicked.connect(self._on_calibrate_clicked)
        layout.addWidget(self.calibrate_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return page

    def _build_exp_analytics_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(12)

        title = QLabel("EXP/hr & Session Analytics", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        body = QLabel(
            "See exactly how fast you're leveling and earning — live and across past runs.",
            page,
        )
        body.setWordWrap(True)
        layout.addWidget(body)

        layout.addWidget(
            self._make_card(
                page,
                (
                    ("Live EXP/hr", "Tracks your pace over the last 60s (configurable in Settings) so you feel spot changes immediately."),
                    ("Moving Avg & Session EXP/hr", "Smooths out spikes across a 5-minute window or your entire run."),
                    ("Level-Up ETA & Boosts", "Shows estimated time to next level and lets you toggle EXP boost multipliers."),
                    ("History & CSV Export", "Every session saves automatically with charts, tags, and 1-click CSV export."),
                ),
            )
        )
        layout.addStretch(1)
        return page

    def _build_loot_ocr_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(12)

        title = QLabel("Auto Loot OCR & Smart Valuation", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        body = QLabel(
            "Loot popups are captured and valued automatically in the background "
            "even if you dismiss them in under a second.",
            page,
        )
        body.setWordWrap(True)
        layout.addWidget(body)

        layout.addWidget(
            self._make_card(
                page,
                (
                    ("Market vs Yard Scrap", "Compares cached DFProfiler prices against offline Yard Scrap and highlights whether to SELL or SCRAP."),
                    ("Mastercraft & Godcraft Tiers", "Automatically applies 2x, 2.5x, and 3x Yard scrap multipliers based on stat rolls and +slot bonuses."),
                    ("Detailed & Thumbnail Views", "Inspect saved loot popup crops right inside the Loot Log using the compact footer toggle."),
                    ("Fix & Learn Aliases", "Double-click any misread row (or click Fix) to correct it once and teach DF Companion permanently."),
                ),
            )
        )
        layout.addStretch(1)
        return page

    def _build_timers_themes_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(12)

        title = QLabel("Timers, Themes & Performance", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        body = QLabel(
            "Built to stay out of your way and keep Dead Frontier running smoothly.",
            page,
        )
        body.setWordWrap(True)
        layout.addWidget(body)

        layout.addWidget(
            self._make_card(
                page,
                (
                    ("Timers & Audio Alerts", "1-click presets for 1h/2h/3h Boosts, Drugs/Buffs, Outpost Attacks, and UTC top-of-hour Boss Cycles."),
                    ("4 Visual Themes", "Switch live between DF Native (Outpost), Modern Obsidian, Tactical Slate, and Clean Light."),
                    ("Opacity & Scale", "Tune overlay transparency, size, and visible rows anytime from Settings."),
                    ("Low-Priority Background Mode", "Runs below normal Windows priority with live perf monitoring to prevent game lag spikes."),
                ),
            )
        )
        layout.addStretch(1)
        return page

    def _build_shortcuts_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(10)

        title = QLabel("Overlay Icons & Shortcuts", page)
        title.setStyleSheet("font-size: 20px; font-weight: 800;")
        layout.addWidget(title)

        card = QFrame(page)
        card.setProperty("card", True)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(8)

        hk = self._hotkeys
        rows = (
            ("lock", f"Locked / Click-through  ({hk.get('toggle_lock', 'Alt+Shift+L')})"),
            ("unlock", "Unlocked / Drag overlay anywhere"),
            ("pause", f"Pause / Resume tracking  ({hk.get('toggle_pause', 'Alt+Shift+P')})"),
            ("minimize", f"Minimize / Expand overlay  ({hk.get('minimize_overlay', 'Alt+Shift+M')})"),
            ("loot", f"Manual Loot Scan  ({hk.get('manual_loot', 'Alt+Shift+F')})"),
            ("check", f"Mark Last Loot Pass  ({hk.get('loot_pass', 'Alt+Shift+Y')})"),
            ("cross", f"Mark Last Loot Fail / Remove  ({hk.get('loot_fail', 'Alt+Shift+N')})"),
        )
        for icon_name, text in rows:
            row = QHBoxLayout()
            row.setSpacing(10)
            icon_lbl = QLabel(card)
            icon_lbl.setFixedSize(18, 18)
            icon_lbl.setPixmap(make_vector_pixmap(icon_name, self._theme.text_primary, 16))
            row.addWidget(icon_lbl)
            desc = QLabel(text, card)
            row.addWidget(desc, stretch=1)
            cl.addLayout(row)

        layout.addWidget(card)

        self.customize_overlay_button = QPushButton("Customize Overlay in Settings", page)
        self.customize_overlay_button.clicked.connect(self._on_customize_overlay_clicked)
        layout.addWidget(self.customize_overlay_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return page

    def go_next(self) -> None:
        if self.stack.currentIndex() < self.stack.count() - 1:
            self.stack.setCurrentIndex(self.stack.currentIndex() + 1)
            self._update_step_ui()

    def go_back(self) -> None:
        if self.stack.currentIndex() > 0:
            self.stack.setCurrentIndex(self.stack.currentIndex() - 1)
            self._update_step_ui()

    def _on_next_clicked(self) -> None:
        if self.stack.currentIndex() >= self.stack.count() - 1:
            self.accept()
        else:
            self.go_next()

    def _on_calibrate_clicked(self) -> None:
        self.calibrate_requested.emit()
        self.go_next()

    def _on_customize_overlay_clicked(self) -> None:
        self.customize_overlay_requested.emit()
        self.accept()

    def _update_step_ui(self) -> None:
        idx = self.stack.currentIndex()
        total = self.stack.count()
        self.step_label.setText(f"Step {idx + 1} of {total}")
        self.back_button.setEnabled(idx > 0)
        self.next_button.setText("Start Tracking" if idx == total - 1 else "Next")
