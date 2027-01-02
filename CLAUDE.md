# DF Companion — Agent & Repo Standards

## Project Overview
**DF Companion** (current release: `v0.3.2`) is a lightweight Windows desktop companion for **Dead Frontier 1** built with **Python 3.11 + PySide6 + RapidOCR (`rapidocr-onnxruntime`) + SQLite**. It provides a click-through always-on-top mini HUD overlay and an 8-tab full desktop dashboard (Live Run, Loot Log, Market, Timers, History, Performance, Calibrate, Settings) featuring `DF Native (Outpost)` and modern themes plus adjustable opacity.

## Directory & Module Architecture
- `df_tracker/core/` — Pure Python domain logic (`models.py`, `ocr_parser.py`, `session_engine.py`, `valuation.py`, `timers.py`). **MUST have zero PySide6 or Win32 imports.**
- `df_tracker/data/` — Persistence and catalogs (`database.py`, `item_catalog.py`, `market_client.py`, `df_items.json`). **MUST have zero PySide6 imports.**
- `df_tracker/capture/` — Windows OS & OCR capture (`win32_window.py`, `screen_grabber.py`, `ocr_engine.py`).
- `df_tracker/ui/` — PySide6 UI layer (`themes.py`, `charts.py`, `overlay.py`, `calibrator.py`, `dashboard.py`, `tray.py`, `hotkeys.py`).
- `df_tracker/app.py` — Application controller wiring core, data, capture, and UI.
- `run.py` — Entry point supporting the `--smoke-test` flag.
- `tests/` — `pytest` test suite.

## Commands (Windows PowerShell)
- Virtual environment Python: `.venv\Scripts\python.exe`
- Full test suite: `.venv\Scripts\python.exe -m pytest -q`
- Static / syntax check: `.venv\Scripts\python.exe -m compileall -q df_tracker tests run.py`
- Headless Qt smoke test: `$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe run.py --smoke-test`

## Coding & Testing Standards
1. **Strict layer separation**: `core/` and `data/` never import Qt (`PySide6`) or Win32 APIs.
2. **Read-only screen capture only**: Never read or inject Dead Frontier process memory.
3. **Rate-limit safety**: DFProfiler marketplace lookups must always check local SQLite cache first, enforce a minimum delay between HTTP requests, and honor HTTP 429 cooldowns by falling back to cached prices + offline Yard scrap values.
4. **Tests**: Test external behavior at the spec seams. No explanatory comments inside test files — test names describe what they check.
5. **Comments**: Only explain non-obvious *why* (e.g., DF1 OCR quirk, Win32 flag behavior, rate-limit constraint). Never narrate ticket numbers or obvious code.
6. **Headless Qt tests**: Any UI test must work cleanly with `QT_QPA_PLATFORM=offscreen` and must not hang on modal dialogs or event loops.

## Public Repo, Identity & Live Infrastructure
- **Git remote (`origin`):** `git@github-df-companion:df-companion/df-companion.git` (bot SSH alias `github-df-companion`).
- **Repo-local git author:** `DF Companion <maintainer@df-companion.local>` (enforced by `.githooks/pre-commit` via `core.hooksPath=.githooks`).
- **GitHub API checks:** Do not run mutating `gh` commands from a personal account; check CI and releases via the public read-only GitHub REST API (`https://api.github.com/repos/df-companion/df-companion/...`).
- **Price snapshot CDN (`origin/prices`):** `snapshots/outpost-zone.json.gz` and `snapshots/outpost-zone-history.json.gz`, refreshed hourly by the `Update Price Snapshot` GitHub Action.
- **Zero-login bug report relay:** Cloudflare Worker + R2 (`https://df-companion-reports.1005904.workers.dev`, bucket `df-companion-bug-reports`, 90-day expiry; source in `workers/bug-report-relay/`).

## Release & Coverage Gate
- **Coverage suite:** `.venv\Scripts\python.exe -m pytest -q --cov=df_tracker --cov=scripts.build_price_snapshot --cov-fail-under=90`
- **6-file version bump checklist:** `df_tracker/__init__.py`, `df_tracker/core/diagnostics.py`, `scripts/build_portable.ps1`, `.github/workflows/release.yml`, `README.md`, `CHANGELOG.md`.
- **Release tag:** Push annotated tag `vX.Y.Z` to trigger `Release Portable Windows Build`.

## Shift-Left UI & Performance Guardrails
1. **No tofu glyphs in `Bebas Neue`**: Every visible character/symbol added to `MiniHudOverlay` must pass `QFontMetrics(widget.font()).inFont(ch)` (avoid emojis inside `Bebas Neue` labels; use ASCII badges like `LK`, `||`, `-`, `HUD`).
2. **Wheel-guard every input**: Every `QSpinBox`, `QDoubleSpinBox`, `QComboBox`, and `QSlider` in scrollable or multi-control tabs must install `_WheelGuardFilter` so unfocused scrolling never changes values accidentally.
3. **Zero hot-loop widget churn**: Never recreate `QWidget`/`QPushButton`/lambdas inside 1-second timer ticks or per-event loot updates; update table cells in-place or append incrementally with a bounded `QPixmap` cache.
4. **Verify overlay placement & appearance**: Keep initial overlay placement anchored in the bottom-right corner (never centered), and render/inspect offscreen PNGs for visual UI changes before shipping.
5. **Portable exe verification**: Before publishing a release, smoke-test `dist\DF Companion\DF Companion.exe --smoke-test` with `QT_QPA_PLATFORM=offscreen`.
6. **Non-blocking calibration & window hiding**: Screen-snipper calibration must hide DF Companion windows before capturing the screen, close before emitting completion, and run OCR previews asynchronously off the Qt UI thread.
7. **Desktop shortcut readiness**: Before asking the user to test changes, verify `%USERPROFILE%\Desktop\DF Companion.lnk` exists and points to the repo's `.venv\Scripts\pythonw.exe` + `run.py` (refresh via `powershell -ExecutionPolicy Bypass -File scripts\install_desktop_shortcut.ps1` if missing or stale) so the user can double-click it to launch the latest build.
8. **Pre-commit & test-time path/privacy gate**: Never rely on plain `git grep` before `git add` (it skips untracked files). `tests/test_diagnostics.py` scans all working-tree source/test/script files on disk, and `.githooks/pre-commit` (`core.hooksPath=.githooks`) blocks staged hardcoded user paths and non-bot author metadata at commit time.
9. **No `ResizeToContents` on growing tables**: Never use `QHeaderView.ResizeMode.ResizeToContents` on tables with growing row counts (`history_table`, `history_loot_table`) — causes `O(R^2 * C)` UI freezes. Use `Interactive` with roomy default widths and wrap population in `setUpdatesEnabled(False/True)` + `blockSignals(True/False)`.
10. **Escape `&` in `QGroupBox` titles**: Write `&&` so Qt renders a literal ampersand instead of a mnemonic underscore.
11. **Colored Mastercrafted/Godcrafted loot OCR**: Preserve max-channel luminance (`preprocess_loot_crop()`) so blue/yellow/green text stays bright against dark loot modals, and keep the manual `Alt+Shift+F` `"Unknown Item"` fallback.
12. **Windows desktop reliability**: Keep `SingleInstanceGuard` (`WindowsSingleInstanceMutex` + `QLocalServer`), rotating sanitized `crash_guard.py` logs, SQLite `busy_timeout = 10000`, `screenRemoved` off-screen window clamping, and `commitDataRequest` shutdown save.
13. **Honest unofficial disclaimers**: Keep plain-language "Unofficial / Use at Your Own Risk" notices in Onboarding, Settings, `README.md`, and `SECURITY.md` (never claim official approval or "ban-proof").

## Open Backlog
- Activity-based UI redesign (boss-hunting, looting, EXP-grinding layouts).
- Optional automated bug-triage / PR workflow loop.
