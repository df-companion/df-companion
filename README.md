# DF Companion — Dead Frontier 1 OCR Overlay & Session Companion

[![CI](https://github.com/df-companion/df-companion/actions/workflows/ci.yml/badge.svg)](https://github.com/df-companion/df-companion/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

**DF Companion** is an open-source, read-only Windows desktop companion for **Dead Frontier 1** (Standalone Client) built with Python 3.11, PySide6, bundled RapidOCR (`rapidocr-onnxruntime`), and SQLite. It tracks real-time **Live EXP/hr**, **Moving Average EXP/hr**, **Session EXP/hr**, **Level-Up ETA**, and **Total $/hr (On-Hand Cash + Loot Yard Scrap & Market Sell)** without requiring external OCR installs or browser extensions.

---

## Screenshots

![Live Run Dashboard](docs/screenshots/live-run.png)

| Mini HUD Overlay | Loot Log |
| :---: | :---: |
| ![Mini HUD Overlay](docs/screenshots/mini-overlay.png) | ![Loot Log](docs/screenshots/loot-log.png) |

![Market Price History](docs/screenshots/market-history.png)

---

## Key Features

- **Compact Mini HUD Overlay**: Always-on-top click-through HUD tucked cleanly into the bottom-right corner with `LK`/`MV` lock badge, clickable `>`/`||` pause and `–`/`+` minimize controls when unlocked, **Live Loot Verdict (`TAKE` / `SKIP`)** row, 1-line live shortcut strip, 25%–100% opacity, 75%–150% scale, per-row toggles, and flashing timer alerts.
- **8-Tab Full Desktop Dashboard**:
  1. **Live Run**: **Live EXP/hr** (configurable short window, default `60s`), **Moving Avg EXP/hr** (default `5m`), **Session EXP/hr**, **Level-Up ETA**, **Total $/hr**, Cash Gained, Scrap Total, Market Sell Total, Net EXP, Deaths/Level-Ups, and live charts. *(Base EXP/hr is hidden by default and can be enabled in Settings.)*
  2. **Loot Log**: Live loot table with cached popup crop thumbnails, offline Yard Scrap vs cached DFProfiler Market Sell values, `SCRAP` / `SELL` badges, and 2-click OCR correction with persistent **OCR Alias Learning**.
  3. **Market**: Searchable item browser across 737 scrappable/lootable items (weapons, armor, implants, ammo, meds, clothing, coats, hats) with interactive **historical price charts** (`24h` / `7d` / `30d` / `All`).
  4. **Timers**: 1-click presets (`1h / 2h / 3h Boost`, `Drug / Buff`, `Outpost Attack`, UTC top-of-hour `Boss Cycle`), custom timer builder, `5m` / `1m` / expiry alerts, mute control, and non-blocking Windows chimes.
  5. **History**: Saved session browser with tag filtering, historical charts & loot viewer, and 1-click **CSV export**.
  6. **Performance**: Real-time CPU/RAM/OCR/UI telemetry, lag-spike verdict timeline, and hierarchical **flame chart** bottleneck breakdown.
  7. **Calibrate**: DF1 window detection, **1-click Borderless Windowed** helper, **Windows Screen-Snipper style guided calibration** with live game freeze, instructions, and HUD samples, plus drag-and-resize boxes and OCR debug log.
  8. **Settings**: Live Theme switching, Overlay & Dashboard Opacity, Overlay Scale, EXP/hr window lengths, toggleable HUD rows, Auto-Hide when unfocused, Trade Zone, Live Market Lookup toggle, OCR polling interval (wheel-guarded so scrolling never changes values accidentally), Loot search key, **click-to-record Global Hotkeys**, and **anonymous in-app Bug Reporting** (zero GitHub login required, auto-attaches a sanitized diagnostic `.zip`).
- **Windows Desktop Polish**: Launches in under 1 second, prevents duplicate instances (re-launching focuses the existing window), uses a dark native title bar, clamps windows back on-screen if a monitor disconnects, writes rotating sanitized crash logs, and saves active sessions cleanly on Windows shutdown.

---

## Quick Install (Windows)

### Option A: Portable Release (Recommended — No Python Required)
1. Download **`DF-Companion-v0.3.1-win64-portable.zip`** from the [Releases](https://github.com/df-companion/df-companion/releases) page.
2. Extract it anywhere (e.g. `C:\Games\DF Companion\`).
3. Double-click **`install_desktop_shortcut.bat`** to create a **DF Companion** shortcut with its proper icon on your Desktop.
4. Double-click the **DF Companion** Desktop icon to launch! *(All data is stored portably inside `data\` next to `DF Companion.exe`.)*

### Option B: Run from Source (Python 3.11+)
1. Clone or download this repo.
2. Double-click **`install_desktop_shortcut.bat`** (creates a Desktop shortcut with the DF Companion icon) or **`launch.bat`** (creates `.venv`, installs dependencies, and launches).

---

## Screen-Snipper Calibration

1. Launch **Dead Frontier 1 Standalone Client** and open the **Calibrate** tab.
2. Click **Detect DF1** (and optionally **1-Click Borderless**).
3. Click **Snip From Live Game (Guided)** (or **Snip XP / Cash / Loot** individually).
4. Drag tightly around each highlighted HUD piece following the on-screen instruction & sample box (`S` to skip, `Esc` to cancel).

---

## Themes

| Theme | Aesthetic |
| --- | --- |
| **DF Native (Outpost)** *(default)* | Gritty weathered bronze/iron beveled frames, procedural rust texture, corner rivets, deep charred panels, crimson `Bebas Neue` headers, and toxic-green boosts. |
| **Modern Obsidian** | Sleek dark charcoal panels with luminous cyan & emerald accents. |
| **Tactical Slate** | Stealth military slate surfaces with amber telemetry & emerald status cues. |
| **Clean Light** | Crisp daylight workspace with white cards, deep slate typography, and blue/green accents. |

---

## Default Global Hotkeys

Click any shortcut box in **Settings → Global Hotkeys** to record a new keybind (with validation and duplicate-conflict checks):

| Action | Default Hotkey |
| --- | --- |
| Toggle Mini HUD Overlay | `Alt+Shift+O` |
| Minimize / Expand Mini HUD Overlay | `Alt+Shift+M` |
| Toggle Full Dashboard | `Alt+Shift+D` |
| Pause / Resume Session | `Alt+Shift+P` |
| Lock / Unlock Overlay (Click-Through vs Drag) | `Alt+Shift+L` |
| Manual Loot Popup Snapshot | `Alt+Shift+F` |

---

## Safety, Disclaimer & Privacy

> **Unofficial Tool — Use at Your Own Risk:** DF Companion is a fan-made tool and is **not** affiliated with, endorsed by, or approved by Dead Frontier or Creaky Corpse Ltd. Dead Frontier no longer formally approves player-made scripts or tools, and enforcement rules can be ambiguous or change at any time. While DF Companion only captures pixels on your screen (it never automates actions, sends inputs, reads memory, or touches game files), **using any third-party tool alongside Dead Frontier is strictly at your own risk.** The authors are not responsible for any account warnings, suspensions, or bans.

- **Read-Only Screen Capture**: Uses `mss` screen capture and Win32 window-geometry APIs only. Never reads game memory, injects DLLs, modifies game files, or sends automated inputs/macros (0 player actions performed per frame).
- **Offline-First & Rate-Limit Safe**: Bundled Dead Frontier Wiki item data gives instant offline Yard Scrap values. Optional DFProfiler Market lookups check the local SQLite TTL cache first, throttle requests (`>=1.5s`), and honor HTTP `429` cooldowns.
- **Local-First Privacy**: Session data and loot crops stay in local SQLite. Nothing is uploaded automatically; optional bug reports scrub local paths and usernames before sending.
- See [SECURITY.md](SECURITY.md) for details.

---

## Building the Portable Zip

```powershell
.venv\Scripts\python.exe -m pip install pyinstaller
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_portable.ps1 -Version 0.3.1
```

## Contributing & License

- Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
- Changes are tracked in [CHANGELOG.md](CHANGELOG.md).
- Licensed under the [MIT License](LICENSE).
