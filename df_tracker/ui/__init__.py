"""PySide6 desktop UI, overlay, dashboard, and themes."""

from df_tracker.ui.calibrator import (
    CALIBRATOR_REGION_KEYS,
    RegionCanvasWidget,
    VisualCalibratorWidget,
    load_reference_game_snapshot,
)
from df_tracker.ui.charts import ChartPoint, PerformanceChartWidget
from df_tracker.ui.dashboard import (
    DASHBOARD_TAB_NAMES,
    DashboardWindow,
    LootCorrectionDialog,
)
from df_tracker.ui.hotkeys import (
    DEFAULT_HOTKEYS,
    HOTKEY_ACTION_LABELS,
    HOTKEY_ACTION_ORDER,
    AlertAudioPlayer,
    GlobalHotkeyManager,
    parse_hotkey_string,
)
from df_tracker.ui.overlay import MiniHudOverlay, OVERLAY_ROW_KEYS
from df_tracker.ui.themes import (
    DEFAULT_DASHBOARD_OPACITY,
    DEFAULT_OVERLAY_OPACITY,
    DEFAULT_OVERLAY_SCALE,
    DEFAULT_THEME_ID,
    THEME_CLEAN_LIGHT,
    THEME_DF_NATIVE,
    THEME_MODERN_OBSIDIAN,
    THEME_ORDER,
    THEME_TACTICAL_SLATE,
    THEMES,
    ThemeManager,
    ThemePalette,
    build_dashboard_qss,
    build_overlay_qss,
    get_theme,
    list_themes,
)
from df_tracker.ui.tray import TrayController, create_app_icon

__all__ = [
    "AlertAudioPlayer",
    "CALIBRATOR_REGION_KEYS",
    "ChartPoint",
    "DASHBOARD_TAB_NAMES",
    "DEFAULT_DASHBOARD_OPACITY",
    "DEFAULT_HOTKEYS",
    "DEFAULT_OVERLAY_OPACITY",
    "DEFAULT_OVERLAY_SCALE",
    "DEFAULT_THEME_ID",
    "DashboardWindow",
    "GlobalHotkeyManager",
    "HOTKEY_ACTION_LABELS",
    "HOTKEY_ACTION_ORDER",
    "LootCorrectionDialog",
    "MiniHudOverlay",
    "OVERLAY_ROW_KEYS",
    "PerformanceChartWidget",
    "RegionCanvasWidget",
    "THEME_CLEAN_LIGHT",
    "THEME_DF_NATIVE",
    "THEME_MODERN_OBSIDIAN",
    "THEME_ORDER",
    "THEME_TACTICAL_SLATE",
    "THEMES",
    "ThemeManager",
    "ThemePalette",
    "TrayController",
    "VisualCalibratorWidget",
    "build_dashboard_qss",
    "build_overlay_qss",
    "create_app_icon",
    "get_theme",
    "list_themes",
    "load_reference_game_snapshot",
    "parse_hotkey_string",
]
