# Changelog

All notable changes to DF Companion are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [0.3.3] - 2027-01-03

### Added
- **Mission-critical verification suite**: Z3 SMT formal proofs (`tests/test_formal_z3.py`), Hypothesis stateful differential oracle tests (`tests/test_stateful_core_pbt.py`), data/capture deterministic simulation testing & fault injection (`tests/test_dst_data_and_capture.py`), Bombadil-style autonomous PySide6 UI exploration (`tests/test_ui_bombadil.py`), and adversarial Round 2–3 regression suites (548 tests total, 0 warnings, 91.47% coverage).

### Fixed
- **Chart crash & non-finite safety**: fixed a Windows access violation/segfault in `PriceHistoryChartWidget.paintEvent` on `NaN`/`Inf` prices, guarded `PerformanceChartWidget`, `format_rate_compact`, `format_elapsed_short`, and `datetime.fromtimestamp()` against non-finite and out-of-range values.
- **SessionEngine concurrency & validation**: synchronized all public methods with `threading.RLock`, rejected non-finite (`NaN`/`Inf`) boost multipliers and window sizes, and stopped background OCR timing from mutating session queues off the UI thread.
- **ItemCatalog numeric signatures & concurrency**: preserved legitimate caliber/model digits across 75 catalog items (e.g., `10 Gauge Shells`, `AA-12`, `BM14 Savage`) and made `reload_aliases()` swap atomically.
- **Persistence, CSV & market safety**: neutralized spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`) in CSV exports, sanitized non-finite floats before SQLite writes across `sessions`/`samples`/`timers`, guarded corrupt `settings` JSON rows, capped/validated `Retry-After` headers against `inf` lockouts, prevented ETag poisoning on empty/non-mapping 200 snapshot responses, and switched `build_price_snapshot.py` to atomic temp+`os.replace` writes with corrupt-gzip/NaN recovery.
- **Capture, OCR & Win32 hardening**: added generation tracking to `ScreenGrabber.close()` so worker threads drop stale closed `mss` sessions, updated `mss.mss()` to `mss.MSS()`, guarded `RapidOcrEngine` against empty tuples/non-numeric confidence/`None` text/numpy box arrays, fixed `to_hud_text_mask` on zero-height images, guarded `to_diff_gray` on 0-channel/float arrays, guarded `ocr_parser.py` against `OverflowError` and 4300-digit `int()` limits, fixed `OutpostSidebarReading.to_xp_reading()` zero-target division, rejected `bool` in `virtual_key_code`, and made `find_matching_windows` skip transient `OSError`s.
- **UI, crash guard & relay hardening**: replaced missing `Bebas Neue` ellipsis (`…`) with ASCII `...` on long overlay timer names, cleared stale `_fb_state` in `MiniHudOverlay.set_current_loot()`, added `_WheelGuardFilter` to `history_tag_filter`, guarded `DashboardWindow.load_settings_state` against corrupt values, guarded async calibrator emits after widget deletion, snapshotted bug-report data on the UI thread with worker `try/except`, locked `BackgroundPriceFetcher.stop()` and `crash_guard.install_crash_handlers()` with LIFO hook unlinking, and hardened the Cloudflare Worker bug-report relay (UTF-8 byte limits, validation before rate limit, Markdown/display injection escaping, depth-limited scrubbing, and R2 orphan cleanup).
- **CI portability**: enforced UTF-8 decoding in the Node worker test harness and synced `TimerManagerStateMachine`'s reload oracle with `active_only=True`.

## [0.3.2] - 2027-01-02

### Fixed
- **History tab refresh freeze**: replaced `QHeaderView.ResizeMode.ResizeToContents` with `Interactive` + roomy default column widths and `setUpdatesEnabled(False/True)` batching on `history_table` and `history_loot_table`, cutting real-DB refresh time from **30+ seconds** down to **15–17 ms** (**25–32 ms** with paint).

### Added
- **Unofficial / Use-at-Your-Own-Risk disclaimers**: surfaced plain-language unofficial-tool notices on Step 1 of Onboarding, in `Settings → Diagnostics & Support`, and across `README.md` and `SECURITY.md` (plus community post drafts in `docs/community-posts.md`).

## [0.3.1] - 2027-01-02

### Fixed
- **Colored Mastercrafted loot OCR**: added max-channel luminance preprocessing (`preprocess_loot_crop()`) so blue, yellow, and green item names (e.g. `6/0/8 MASTERCRAFTED IMMOLATOR AD`) stay bright against dark loot modals (14/14 = 100% on real saved loot crops).
- **Manual loot capture (`Alt+Shift+F`) fallback**: unrecognized loot crops with readable text are now still logged as `Unknown Item` with raw OCR text and screenshot attached so they can be corrected in 1 click and saved as an alias.

## [0.3.0] - 2027-01-01

### Added
- **Zero-login in-app Bug Reporter** (`Settings → Send Bug Report`) powered by a Cloudflare Worker + R2 relay with automatic sanitized `.zip` diagnostic bundle attachments (90-day expiry) and optional loot screenshot inclusion.
- **Native Save As dialog** on `Export Bug Report (.zip)`.
- **Windows desktop reliability**: single-instance guard (named Win32 mutex + local IPC that focuses the running window), dark DWM title bar, multi-monitor off-screen window clamping on `screenRemoved`, rotating sanitized crash logs (`df_companion.log` + `faulthandler`), SQLite `busy_timeout`, and graceful session save on Windows shutdown (`commitDataRequest`).
- **Market tab with historical price charts** (`24h` / `7d` / `30d` / `All`) backed by hourly Outpost Zone price snapshots.
- **Live Loot Verdict (`TAKE` / `SKIP`)** row on the Mini HUD Overlay with configurable value threshold.
- **Expanded scrappable catalog** (737 items) including clothing, coats, hats, color-prefix variant matching, and Mastercraft scrap pricing.
- **README screenshots** (`docs/screenshots/`) showcasing Live Run, Mini Overlay, Loot Log, and Market Price History.

### Changed
- **Full rebrand from DF Tracker to DF Companion** across window titles, tray notifications, desktop shortcut (`DF Companion.lnk`), release archive (`DF-Companion-v0.3.0-win64-portable.zip`), and documentation.

### Performance
- **13.4× faster startup** (`10.6s → 0.79s` total launch; `DFTrackerApp.__init__()` `10.18s → 0.16s`) by replacing O(N×M) fuzzy matching in `_refresh_market_browser()` with O(1) `catalog.get_item()`.
- **Eliminated Onslaught / Inner-City `outpost_sidebar` OCR lag spikes** via static-stability gating, `240w` raw downscaling (`1,081 ms → 498 ms` cold), frame-diff caching (`0.36 ms` repeat), and exponential probe backoff.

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
