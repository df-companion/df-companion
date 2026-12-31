# Changelog

All notable changes to DF Companion are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-27

### Added
- **Portable Windows build** (`DF-Tracker-v0.2.0-win64-portable.zip`) with bundled RapidOCR, fonts, and icons.
- **1-click Desktop shortcut installer** (`install_desktop_shortcut.bat`) using a multi-resolution `.ico` icon for both portable and source installs.
- **Windows taskbar icon support** via `SetCurrentProcessExplicitAppUserModelID` and multi-resolution `QIcon` (`16–256px`).
- **Live & Moving Average EXP/hr** configurable windows (`Live (s)` and `Moving Avg (s)`) alongside Session EXP/hr.
- **Screen-Snipper Calibration** (`ScreenSnipOverlay`) with live game screenshot freeze, dimmed cutout, step-by-step instructions, and HUD sample previews.
- **Click-to-Record Hotkeys** (`HotkeyCaptureEdit`) with modifier enforcement, `Esc` cancel, duplicate-binding conflict detection, and Reset Defaults.
- **Compact Mini Overlay Shortcut Strip** showing active keybinds (`LK`, `||`, `-`, `HUD`) and clickable pause/minimize controls when unlocked.
- **Gritty DF Native Chrome**: Procedural rust/grit texture, weathered bronze metallic bezels, corner rivets, and `Bebas Neue` condensed headers across overlay, dashboard, and charts.
- **Open-source scaffolding**: `LICENSE` (MIT), `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, GitHub Actions CI & release workflows, and issue/PR templates.

### Changed
- **Base EXP/hr** is now hidden by default on both the Mini Overlay and Live Run dashboard (still toggleable in Settings → Overlay Rows).
- Settings spinboxes, combos, and sliders now ignore mouse-wheel scrolling unless focused (`_WheelGuardFilter`).
- Overlay starts tucked cleanly in the bottom-right corner instead of overlapping the center of the screen.

### Performance
- Eliminated per-tick `update_timers()` widget recreation (in-place updates).
- Added bounded 200-entry `QPixmap` thumbnail cache and incremental row appends in `update_loot_entries()`.
- Added crop-diff OCR skip caching and disarmed loot-grab skipping in `CaptureWorker.poll_once()`.
- Cached matched game `HWND` in `Win32WindowHelper.find_game_window()`.
- Vectorized Otsu thresholding and kept white-HUD masking in `uint8`.
- Reduced 60-tick UI+Demo hot-loop CPU from `31.25 ms/tick` to `8.07 ms/tick` (~3.9× faster) and image preprocessing from `18.44 ms/iter` to `9.06 ms/iter` (2.0× faster).

## [0.1.0] - 2026-12-26

### Added
- Initial release with click-through Mini HUD Overlay, 6-tab Dashboard, bundled RapidOCR, Yard Scrap & DFProfiler Market valuation, SQLite history & CSV export, timers, system tray, and 4 themes.
