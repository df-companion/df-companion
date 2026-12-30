from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import random
from typing import Optional, Union

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QFontDatabase, QGuiApplication, QPainter, QPixmap

THEME_DF_NATIVE = "df_native"
THEME_MODERN_OBSIDIAN = "modern_obsidian"
THEME_TACTICAL_SLATE = "tactical_slate"
THEME_CLEAN_LIGHT = "clean_light"

DEFAULT_THEME_ID = THEME_DF_NATIVE
THEME_ORDER: tuple[str, ...] = (
    THEME_DF_NATIVE,
    THEME_MODERN_OBSIDIAN,
    THEME_TACTICAL_SLATE,
    THEME_CLEAN_LIGHT,
)

MIN_OVERLAY_OPACITY = 0.25
MAX_OVERLAY_OPACITY = 1.0
DEFAULT_OVERLAY_OPACITY = 0.88

MIN_DASHBOARD_OPACITY = 0.60
MAX_DASHBOARD_OPACITY = 1.0
DEFAULT_DASHBOARD_OPACITY = 1.0

MIN_OVERLAY_SCALE = 0.75
MAX_OVERLAY_SCALE = 1.50
DEFAULT_OVERLAY_SCALE = 1.0


@dataclass(frozen=True)
class ThemePalette:
    id: str
    display_name: str
    description: str
    is_dark: bool
    bg_primary: str
    bg_secondary: str
    bg_elevated: str
    bg_input: str
    border_primary: str
    border_accent: str
    border_subtle: str
    border_shadow: str
    header_bg: str
    header_bg_alt: str
    header_text: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent_primary: str
    accent_secondary: str
    accent_boost: str
    accent_cash: str
    accent_xp: str
    accent_danger: str
    accent_warning: str
    status_tracking: str
    status_waiting: str
    status_paused: str
    status_error: str
    chart_bg: str
    chart_grid: str
    chart_axis: str
    chart_xp_line: str
    chart_cash_line: str
    font_family: str
    mono_font_family: str
    border_radius: int
    border_width: int


THEMES: dict[str, ThemePalette] = {
    THEME_DF_NATIVE: ThemePalette(
        id=THEME_DF_NATIVE,
        display_name="DF Native (Outpost)",
        description="Gritty weathered bronze/olive steel bezels, corner rivets, deep pitch-black panels, distressed blood-crimson headers, and bone-white text.",
        is_dark=True,
        bg_primary="#0b0807",
        bg_secondary="#140f0c",
        bg_elevated="#1d1510",
        bg_input="#090605",
        border_primary="#8a5c32",
        border_accent="#a8763e",
        border_subtle="#4d321b",
        border_shadow="#21160c",
        header_bg="#2b0807",
        header_bg_alt="#120403",
        header_text="#c81d1d",
        text_primary="#e8d8c0",
        text_secondary="#c8a86b",
        text_muted="#8e775c",
        accent_primary="#c81d1d",
        accent_secondary="#a8763e",
        accent_boost="#57d947",
        accent_cash="#e0bc6f",
        accent_xp="#e8d8c0",
        accent_danger="#dc2626",
        accent_warning="#d97706",
        status_tracking="#57d947",
        status_waiting="#d97706",
        status_paused="#c8a86b",
        status_error="#dc2626",
        chart_bg="#070504",
        chart_grid="#332214",
        chart_axis="#c8a86b",
        chart_xp_line="#57d947",
        chart_cash_line="#e0bc6f",
        font_family='"Segoe UI", "Trebuchet MS", sans-serif',
        mono_font_family='"Consolas", "Cascadia Mono", monospace',
        border_radius=2,
        border_width=2,
    ),
    THEME_MODERN_OBSIDIAN: ThemePalette(
        id=THEME_MODERN_OBSIDIAN,
        display_name="Modern Obsidian",
        description="Sleek obsidian charcoal surfaces with luminous cyan telemetry and emerald earnings highlights.",
        is_dark=True,
        bg_primary="#0f1117",
        bg_secondary="#181b23",
        bg_elevated="#212633",
        bg_input="#12151e",
        border_primary="#2c3345",
        border_accent="#38bdf8",
        border_subtle="#222736",
        border_shadow="#0a0c10",
        header_bg="#141822",
        header_bg_alt="#10131b",
        header_text="#f8fafc",
        text_primary="#f1f5f9",
        text_secondary="#94a3b8",
        text_muted="#64748b",
        accent_primary="#38bdf8",
        accent_secondary="#22c55e",
        accent_boost="#22c55e",
        accent_cash="#22c55e",
        accent_xp="#38bdf8",
        accent_danger="#ef4444",
        accent_warning="#f59e0b",
        status_tracking="#22c55e",
        status_waiting="#f59e0b",
        status_paused="#94a3b8",
        status_error="#ef4444",
        chart_bg="#11141c",
        chart_grid="#232938",
        chart_axis="#94a3b8",
        chart_xp_line="#38bdf8",
        chart_cash_line="#22c55e",
        font_family='"Segoe UI Variable", "Segoe UI", sans-serif',
        mono_font_family='"Cascadia Mono", "Consolas", monospace',
        border_radius=8,
        border_width=1,
    ),
    THEME_TACTICAL_SLATE: ThemePalette(
        id=THEME_TACTICAL_SLATE,
        display_name="Tactical Slate",
        description="Stealth military slate panels with high-contrast amber readouts and emerald status cues.",
        is_dark=True,
        bg_primary="#11161d",
        bg_secondary="#1a222d",
        bg_elevated="#232e3d",
        bg_input="#0d1218",
        border_primary="#334155",
        border_accent="#f59e0b",
        border_subtle="#253040",
        border_shadow="#0a0e13",
        header_bg="#161f2a",
        header_bg_alt="#111821",
        header_text="#f59e0b",
        text_primary="#e2e8f0",
        text_secondary="#94a3b8",
        text_muted="#64748b",
        accent_primary="#f59e0b",
        accent_secondary="#10b981",
        accent_boost="#10b981",
        accent_cash="#10b981",
        accent_xp="#f59e0b",
        accent_danger="#ef4444",
        accent_warning="#f59e0b",
        status_tracking="#10b981",
        status_waiting="#f59e0b",
        status_paused="#94a3b8",
        status_error="#ef4444",
        chart_bg="#121820",
        chart_grid="#273242",
        chart_axis="#94a3b8",
        chart_xp_line="#f59e0b",
        chart_cash_line="#10b981",
        font_family='"Segoe UI", "Bahnschrift", sans-serif',
        mono_font_family='"Consolas", "Cascadia Mono", monospace',
        border_radius=4,
        border_width=1,
    ),
    THEME_CLEAN_LIGHT: ThemePalette(
        id=THEME_CLEAN_LIGHT,
        display_name="Clean Light",
        description="Crisp daylight workspace with white cards, deep slate typography, cobalt blue and emerald accents.",
        is_dark=False,
        bg_primary="#f6f7f9",
        bg_secondary="#ffffff",
        bg_elevated="#eef1f6",
        bg_input="#ffffff",
        border_primary="#d1d5db",
        border_accent="#2563eb",
        border_subtle="#e5e7eb",
        border_shadow="#cbd5e1",
        header_bg="#ffffff",
        header_bg_alt="#f1f5f9",
        header_text="#111827",
        text_primary="#111827",
        text_secondary="#4b5563",
        text_muted="#6b7280",
        accent_primary="#2563eb",
        accent_secondary="#16a34a",
        accent_boost="#16a34a",
        accent_cash="#16a34a",
        accent_xp="#2563eb",
        accent_danger="#dc2626",
        accent_warning="#d97706",
        status_tracking="#16a34a",
        status_waiting="#d97706",
        status_paused="#6b7280",
        status_error="#dc2626",
        chart_bg="#ffffff",
        chart_grid="#e5e7eb",
        chart_axis="#4b5563",
        chart_xp_line="#2563eb",
        chart_cash_line="#16a34a",
        font_family='"Segoe UI Variable", "Segoe UI", sans-serif',
        mono_font_family='"Cascadia Mono", "Consolas", monospace',
        border_radius=8,
        border_width=1,
    ),
}


def clamp_opacity(
    value: float,
    *,
    minimum: float = MIN_OVERLAY_OPACITY,
    maximum: float = MAX_OVERLAY_OPACITY,
) -> float:
    return max(float(minimum), min(float(maximum), float(value)))


def clamp_scale(
    value: float,
    *,
    minimum: float = MIN_OVERLAY_SCALE,
    maximum: float = MAX_OVERLAY_SCALE,
) -> float:
    return max(float(minimum), min(float(maximum), float(value)))


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def hex_to_rgba(hex_color: str, alpha: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    # Qt QSS reliably parses integer 0..255 alpha in rgba() across all Qt6 styles.
    a = int(round(max(0.0, min(1.0, float(alpha))) * 255))
    return f"rgba({r}, {g}, {b}, {a})"


def normalize_theme_id(theme_id: str) -> str:
    cleaned = str(theme_id or "").strip().lower()
    return cleaned if cleaned in THEMES else DEFAULT_THEME_ID


def get_theme(theme_id: Union[str, ThemePalette]) -> ThemePalette:
    if isinstance(theme_id, ThemePalette):
        return theme_id
    cleaned = str(theme_id).strip().lower()
    if cleaned not in THEMES:
        raise KeyError(f"Unknown theme id: {theme_id!r}")
    return THEMES[cleaned]


def list_themes() -> list[ThemePalette]:
    return [THEMES[tid] for tid in THEME_ORDER]


def build_dashboard_qss(
    theme: Union[str, ThemePalette],
    *,
    opacity: float = DEFAULT_DASHBOARD_OPACITY,
) -> str:
    p = get_theme(theme)
    clamped_op = clamp_opacity(
        opacity, minimum=MIN_DASHBOARD_OPACITY, maximum=MAX_DASHBOARD_OPACITY
    )
    is_df = p.id == THEME_DF_NATIVE

    panel_bg = hex_to_rgba(p.bg_secondary, clamped_op)
    card_border = (
        f"border: {p.border_width}px solid {p.border_primary};"
        f" border-top-color: {p.border_accent};"
        f" border-left-color: {p.border_accent};"
        f" border-right-color: {p.border_shadow};"
        f" border-bottom-color: {p.border_shadow};"
        if is_df
        else f"border: {p.border_width}px solid {p.border_primary};"
    )
    button_bg = (
        "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3a2a1b, stop:0.45 #1d140c, stop:1 #0d0805)"
        if is_df
        else p.bg_elevated
    )
    primary_btn_bg = (
        "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #9c1616, stop:0.5 #630c0c, stop:1 #2b0404)"
        if is_df
        else p.accent_primary
    )
    primary_btn_text = "#f5ead8" if is_df else ("#0b1120" if p.is_dark else "#ffffff")
    header_grad = (
        "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5a452c, stop:0.18 #382818, stop:0.75 #1c130b, stop:1 #4a3620)"
        if is_df
        else p.header_bg
    )
    header_font_css = f"font-family: {HUD_FONT_FAMILY};" if is_df else ""
    header_size_css = "20px" if is_df else "15px"
    kpi_font_css = f"font-family: {HUD_FONT_FAMILY};" if is_df else f"font-family: {p.mono_font_family};"
    kpi_size_css = "26px" if is_df else "20px"
    group_title_css = f"font-family: {HUD_FONT_FAMILY}; font-size: 16px; letter-spacing: 1px;" if is_df else ""
    tab_font_css = f"font-family: {HUD_FONT_FAMILY}; font-size: 16px; letter-spacing: 0.9px;" if is_df else "font-weight: 600;"

    return f"""
QWidget {{
    background-color: {p.bg_primary};
    color: {p.text_primary};
    font-family: {p.font_family};
    font-size: 13px;
}}

QMainWindow, QDialog {{
    background-color: {p.bg_primary};
}}

QFrame[card="true"], QGroupBox {{
    background-color: {panel_bg};
    {card_border}
    border-radius: {p.border_radius}px;
}}

QGroupBox {{
    margin-top: 14px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
}}

QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 2px 8px;
    background-color: {header_grad};
    color: {p.header_text};
    border: 1px solid {p.border_primary};
    border-radius: {p.border_radius}px;
    {group_title_css}
}}

QLabel {{
    background-color: transparent;
    color: {p.text_primary};
}}

QLabel[role="header"] {{
    background-color: {header_grad};
    color: {p.header_text};
    {header_font_css}
    font-size: {header_size_css};
    font-weight: {"400" if is_df else "800"};
    letter-spacing: {"1.6px" if is_df else "0.3px"};
    padding: 6px 10px;
    border-bottom: {p.border_width}px solid {p.border_primary};
}}

QLabel[role="secondary"] {{
    color: {p.text_secondary};
    font-size: 12px;
    font-weight: 600;
}}

QLabel[role="muted"] {{
    color: {p.text_muted};
    font-size: 11px;
}}

QLabel[role="kpi"] {{
    color: {p.text_primary};
    {kpi_font_css}
    font-size: {kpi_size_css};
    font-weight: {"400" if is_df else "700"};
}}

QLabel[role="boost"] {{
    color: {p.accent_boost};
    font-family: {p.mono_font_family};
    font-weight: 700;
}}

QLabel[role="cash"] {{
    color: {p.accent_cash};
    font-family: {p.mono_font_family};
    font-weight: 700;
}}

QLabel[role="danger"] {{
    color: {p.accent_danger};
    font-weight: 700;
}}

QPushButton {{
    background-color: {button_bg};
    color: {p.text_primary};
    {card_border}
    border-radius: {p.border_radius}px;
    padding: 6px 12px;
    font-weight: 600;
}}

QPushButton:hover {{
    border-color: {p.border_accent};
    background-color: {p.bg_elevated};
}}

QPushButton:pressed {{
    background-color: {p.bg_input};
}}

QPushButton[variant="primary"] {{
    background-color: {primary_btn_bg};
    color: {primary_btn_text};
    border: {p.border_width}px solid {p.border_accent};
}}

QPushButton[variant="danger"] {{
    background-color: {p.accent_danger};
    color: #ffffff;
    border: 1px solid {p.accent_danger};
}}

QTabWidget::pane {{
    background-color: {panel_bg};
    {card_border}
    border-radius: {p.border_radius}px;
    top: -1px;
}}

QTabBar::tab {{
    background-color: {button_bg};
    color: {p.text_secondary};
    border: 1px solid {p.border_subtle};
    border-bottom: none;
    border-top-left-radius: {p.border_radius}px;
    border-top-right-radius: {p.border_radius}px;
    padding: 7px 14px;
    margin-right: 2px;
    {tab_font_css}
}}

QTabBar::tab:selected {{
    background-color: {p.header_bg};
    color: {p.header_text};
    border-color: {p.border_primary};
    border-top: 2px solid {p.accent_primary};
}}

QTabBar::tab:hover:!selected {{
    color: {p.text_primary};
    background-color: {p.bg_elevated};
}}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit {{
    background-color: {p.bg_input};
    color: {p.text_primary};
    border: 1px solid {p.border_primary};
    border-radius: {p.border_radius}px;
    padding: 5px 8px;
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {p.border_accent};
}}

QLineEdit[recording="true"] {{
    border: 2px solid {p.accent_warning};
    background-color: {p.bg_elevated};
    color: {p.accent_warning};
    font-weight: 700;
}}

QTableWidget, QTreeWidget, QListWidget {{
    background-color: {p.bg_input};
    alternate-background-color: {p.bg_secondary};
    color: {p.text_primary};
    gridline-color: {p.border_subtle};
    border: 1px solid {p.border_primary};
    border-radius: {p.border_radius}px;
}}

QHeaderView::section {{
    background-color: {p.header_bg};
    color: {p.text_secondary};
    border: none;
    border-right: 1px solid {p.border_subtle};
    border-bottom: 1px solid {p.border_primary};
    padding: 6px 8px;
    font-weight: 700;
}}

QSlider::groove:horizontal {{
    height: 6px;
    background: {p.bg_input};
    border: 1px solid {p.border_subtle};
    border-radius: 3px;
}}

QSlider::sub-page:horizontal {{
    background: {p.accent_primary};
    border-radius: 3px;
}}

QSlider::handle:horizontal {{
    background: {p.border_accent};
    border: 1px solid {p.text_primary};
    width: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}

QCheckBox {{
    spacing: 8px;
    color: {p.text_primary};
}}

QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border: 1px solid {p.border_primary};
    border-radius: 3px;
    background-color: {p.bg_input};
}}

QCheckBox::indicator:checked {{
    background-color: {p.accent_primary};
    border-color: {p.border_accent};
}}

QScrollBar:vertical {{
    background: {p.bg_input};
    width: 10px;
    margin: 0;
}}

QScrollBar::handle:vertical {{
    background: {p.border_primary};
    min-height: 24px;
    border-radius: 4px;
}}
""".strip()


HUD_FONT_PATH = Path(__file__).resolve().parent / "fonts" / "BebasNeue-Regular.ttf"
# Dead Frontier's HUD is set in Bebas Neue; the fallbacks are similarly condensed.
HUD_FONT_FAMILY = '"Bebas Neue", "Bahnschrift Condensed", "Arial Narrow", sans-serif'
_hud_font_id: Optional[int] = None
_df_grit_pixmap: Optional[QPixmap] = None


def load_hud_font() -> None:
    global _hud_font_id
    if _hud_font_id is None:
        _hud_font_id = QFontDatabase.addApplicationFont(str(HUD_FONT_PATH))


def get_df_grit_pixmap() -> Optional[QPixmap]:
    global _df_grit_pixmap
    if _df_grit_pixmap is not None:
        return _df_grit_pixmap
    if QGuiApplication.instance() is None:
        return None
    size = 128
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    try:
        rng = random.Random(1987)
        for _ in range(420):
            x = rng.randint(0, size - 1)
            y = rng.randint(0, size - 1)
            w = rng.randint(1, 2)
            h = rng.randint(1, 2)
            if rng.random() < 0.25:
                painter.fillRect(x, y, w, h, QColor(120, 74, 38, rng.randint(16, 38)))
            else:
                painter.fillRect(x, y, w, h, QColor(200, 180, 145, rng.randint(8, 20)))
        for _ in range(28):
            x = rng.randint(0, size - 1)
            y = rng.randint(0, size - 1)
            length = rng.randint(6, 26)
            painter.setPen(QColor(0, 0, 0, rng.randint(25, 65)))
            painter.drawLine(x, y, x + length, y + rng.randint(-2, 2))
    finally:
        painter.end()
    _df_grit_pixmap = pix
    return _df_grit_pixmap


def build_overlay_qss(
    theme: Union[str, ThemePalette],
    *,
    opacity: float = DEFAULT_OVERLAY_OPACITY,
    scale: float = DEFAULT_OVERLAY_SCALE,
) -> str:
    p = get_theme(theme)
    clamped_op = clamp_opacity(
        opacity, minimum=MIN_OVERLAY_OPACITY, maximum=MAX_OVERLAY_OPACITY
    )
    clamped_scale = clamp_scale(
        scale, minimum=MIN_OVERLAY_SCALE, maximum=MAX_OVERLAY_SCALE
    )
    is_df = p.id == THEME_DF_NATIVE

    def sp(base_px: float, minimum: int = 1) -> int:
        return max(minimum, int(round(base_px * clamped_scale)))

    bg_main = hex_to_rgba(p.bg_primary, clamped_op)
    bg_header = (
        f"qlineargradient(x1:0, y1:0, x2:0, y2:1, "
        f"stop:0 {hex_to_rgba('#5a452c', min(1.0, clamped_op + 0.08))}, "
        f"stop:0.2 {hex_to_rgba('#332415', min(1.0, clamped_op + 0.08))}, "
        f"stop:0.8 {hex_to_rgba('#17100a', min(1.0, clamped_op + 0.08))}, "
        f"stop:1 {hex_to_rgba('#45321e', min(1.0, clamped_op + 0.08))})"
        if is_df
        else hex_to_rgba(p.header_bg, min(1.0, clamped_op + 0.08))
    )
    bg_row = hex_to_rgba(p.bg_secondary, min(1.0, clamped_op * 0.92))
    border_alpha = min(1.0, max(0.55, clamped_op + 0.12))
    border_col = hex_to_rgba(p.border_primary, border_alpha)
    border_hi = hex_to_rgba(p.border_accent, border_alpha)
    border_lo = hex_to_rgba(p.border_shadow, border_alpha)

    frame_border = (
        f"border: {p.border_width}px solid {border_col};"
        f" border-top-color: {border_hi};"
        f" border-left-color: {border_hi};"
        f" border-right-color: {border_lo};"
        f" border-bottom-color: {border_lo};"
        if is_df
        else f"border: {p.border_width}px solid {border_col};"
    )

    body_font = sp(14, 10)
    title_font = sp(15, 11)
    kpi_font = sp(18, 13)
    sub_font = sp(12, 9)
    pad_x = sp(7, 4)
    pad_y = sp(4, 3)
    row_pad_x = sp(4, 2)
    row_pad_y = 0
    radius = sp(p.border_radius, 0) if p.border_radius > 0 else 0

    return f"""
QWidget#overlayRoot {{
    background-color: transparent;
    font-family: {HUD_FONT_FAMILY};
    font-size: {body_font}px;
}}

QWidget#overlayRoot QLabel, QWidget#overlayRoot QPushButton {{
    font-family: {HUD_FONT_FAMILY};
    font-weight: 400;
}}

QFrame#overlayFrame {{
    background-color: {bg_main};
    {frame_border}
    border-radius: {radius}px;
}}

QFrame#overlayHeader {{
    background-color: {bg_header};
    border-bottom: 1px solid {border_col};
    border-top-left-radius: {radius}px;
    border-top-right-radius: {radius}px;
    padding: {sp(4, 2)}px {pad_x}px;
}}

QLabel#overlayTitle {{
    background-color: transparent;
    color: {p.header_text};
    font-size: {title_font}px;
    font-weight: 400;
    letter-spacing: {"1.2px" if is_df else "0.4px"};
}}

QLabel#overlayStatusText {{
    background-color: transparent;
    color: {p.text_secondary};
    font-size: {sub_font}px;
    font-weight: 400;
}}

QLabel#overlayMinimizedText {{
    background-color: transparent;
    color: {p.text_primary};
    font-size: {body_font}px;
}}

QPushButton#overlayMinimizeButton, QPushButton#overlayPauseButton {{
    background-color: {bg_row};
    color: {p.text_primary};
    border: 1px solid {p.border_subtle};
    font-size: {sub_font}px;
    min-width: {sp(18, 14)}px;
    max-width: {sp(18, 14)}px;
    padding: 0px;
}}

QLabel#overlayLockBadge {{
    background-color: {bg_row};
    color: {p.text_secondary};
    border: 1px solid {p.border_subtle};
    border-radius: {max(2, radius // 2)}px;
    padding: 0px {sp(4, 2)}px;
    font-size: {sub_font}px;
    font-weight: 400;
}}

QLabel#overlayHotkeysStrip {{
    background-color: transparent;
    color: {p.text_muted};
    font-size: {sp(11, 8)}px;
    padding: 1px {sp(2, 1)}px 0px {sp(2, 1)}px;
}}

QFrame[hudRow="true"] {{
    background-color: {bg_row};
    border: 1px solid {hex_to_rgba(p.border_subtle, border_alpha)};
    border-radius: {max(1, radius // 2)}px;
    padding: {row_pad_y}px {row_pad_x}px;
}}

QLabel[hudRole="label"] {{
    background-color: transparent;
    color: {p.text_secondary};
    font-size: {sub_font}px;
    font-weight: 400;
}}

QLabel[hudRole="value"] {{
    background-color: transparent;
    color: {p.text_primary};
    font-family: {HUD_FONT_FAMILY};
    font-size: {kpi_font}px;
    font-weight: 400;
}}

QLabel[hudRole="xp"] {{
    background-color: transparent;
    color: {p.accent_xp};
    font-family: {HUD_FONT_FAMILY};
    font-size: {kpi_font}px;
    font-weight: 400;
}}

QLabel[hudRole="boost"] {{
    background-color: transparent;
    color: {p.accent_boost};
    font-family: {HUD_FONT_FAMILY};
    font-size: {body_font}px;
    font-weight: 400;
}}

QLabel[hudRole="cash"] {{
    background-color: transparent;
    color: {p.accent_cash};
    font-family: {HUD_FONT_FAMILY};
    font-size: {kpi_font}px;
    font-weight: 400;
}}

QLabel[hudRole="sub"] {{
    background-color: transparent;
    color: {p.text_muted};
    font-family: {HUD_FONT_FAMILY};
    font-size: {sub_font}px;
}}

QFrame#overlayTimerStrip {{
    background-color: {bg_row};
    border: 1px solid {border_col};
    border-radius: {max(1, radius // 2)}px;
    padding: {row_pad_y}px {row_pad_x}px;
}}

QFrame#overlayTimerStrip[alertLevel="amber"][flashOn="true"] {{
    background-color: {hex_to_rgba(p.accent_warning, 0.90)};
    border: 1px solid #fbbf24;
}}

QFrame#overlayTimerStrip[alertLevel="amber"][flashOn="false"] {{
    background-color: {hex_to_rgba(p.accent_warning, 0.35)};
    border: 1px solid {p.accent_warning};
}}

QFrame#overlayTimerStrip[alertLevel="red"][flashOn="true"] {{
    background-color: {hex_to_rgba(p.accent_danger, 0.92)};
    border: 1px solid #f87171;
}}

QFrame#overlayTimerStrip[alertLevel="red"][flashOn="false"] {{
    background-color: {hex_to_rgba(p.accent_danger, 0.35)};
    border: 1px solid {p.accent_danger};
}}

QLabel#overlayTimerLabel {{
    background-color: transparent;
    color: {p.text_primary};
    font-family: {HUD_FONT_FAMILY};
    font-size: {body_font}px;
    font-weight: 400;
}}

QLabel#overlayTimerLabel[alertActive="true"] {{
    color: #ffffff;
}}

QWidget#overlayContent {{
    background-color: transparent;
    padding: {pad_y}px {pad_x}px;
}}
""".strip()


class ThemeManager(QObject):
    theme_changed = Signal(str)
    overlay_style_changed = Signal(str, float, float)
    dashboard_style_changed = Signal(str, float)

    def __init__(
        self,
        *,
        theme_id: str = DEFAULT_THEME_ID,
        overlay_opacity: float = DEFAULT_OVERLAY_OPACITY,
        dashboard_opacity: float = DEFAULT_DASHBOARD_OPACITY,
        overlay_scale: float = DEFAULT_OVERLAY_SCALE,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme_id = normalize_theme_id(theme_id)
        self._overlay_opacity = clamp_opacity(
            overlay_opacity,
            minimum=MIN_OVERLAY_OPACITY,
            maximum=MAX_OVERLAY_OPACITY,
        )
        self._dashboard_opacity = clamp_opacity(
            dashboard_opacity,
            minimum=MIN_DASHBOARD_OPACITY,
            maximum=MAX_DASHBOARD_OPACITY,
        )
        self._overlay_scale = clamp_scale(
            overlay_scale,
            minimum=MIN_OVERLAY_SCALE,
            maximum=MAX_OVERLAY_SCALE,
        )

    @property
    def theme_id(self) -> str:
        return self._theme_id

    @property
    def overlay_opacity(self) -> float:
        return self._overlay_opacity

    @property
    def dashboard_opacity(self) -> float:
        return self._dashboard_opacity

    @property
    def overlay_scale(self) -> float:
        return self._overlay_scale

    def current_theme(self) -> ThemePalette:
        return get_theme(self._theme_id)

    def dashboard_qss(self) -> str:
        return build_dashboard_qss(self._theme_id, opacity=self._dashboard_opacity)

    def overlay_qss(self) -> str:
        return build_overlay_qss(
            self._theme_id,
            opacity=self._overlay_opacity,
            scale=self._overlay_scale,
        )

    def set_theme(self, theme_id: str) -> ThemePalette:
        palette = get_theme(theme_id)
        if palette.id == self._theme_id:
            return palette
        self._theme_id = palette.id
        self.theme_changed.emit(self._theme_id)
        self.dashboard_style_changed.emit(self._theme_id, self._dashboard_opacity)
        self.overlay_style_changed.emit(
            self._theme_id, self._overlay_opacity, self._overlay_scale
        )
        return palette

    def set_overlay_opacity(self, opacity: float) -> float:
        clamped = clamp_opacity(
            opacity, minimum=MIN_OVERLAY_OPACITY, maximum=MAX_OVERLAY_OPACITY
        )
        if clamped != self._overlay_opacity:
            self._overlay_opacity = clamped
            self.overlay_style_changed.emit(
                self._theme_id, self._overlay_opacity, self._overlay_scale
            )
        return self._overlay_opacity

    def set_dashboard_opacity(self, opacity: float) -> float:
        clamped = clamp_opacity(
            opacity, minimum=MIN_DASHBOARD_OPACITY, maximum=MAX_DASHBOARD_OPACITY
        )
        if clamped != self._dashboard_opacity:
            self._dashboard_opacity = clamped
            self.dashboard_style_changed.emit(self._theme_id, self._dashboard_opacity)
        return self._dashboard_opacity

    def set_overlay_scale(self, scale: float) -> float:
        clamped = clamp_scale(
            scale, minimum=MIN_OVERLAY_SCALE, maximum=MAX_OVERLAY_SCALE
        )
        if clamped != self._overlay_scale:
            self._overlay_scale = clamped
            self.overlay_style_changed.emit(
                self._theme_id, self._overlay_opacity, self._overlay_scale
            )
        return self._overlay_scale
