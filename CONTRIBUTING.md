# Contributing to DF Companion

Thanks for contributing! DF Companion is an open-source, read-only Windows companion for **Dead Frontier 1**.

## Development Setup

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Architecture Boundaries

- `df_tracker/core/` — Pure Python domain logic (`models.py`, `ocr_parser.py`, `session_engine.py`, `valuation.py`, `timers.py`). **Zero `PySide6` or Win32 imports.**
- `df_tracker/data/` — SQLite persistence, item catalog, and DFProfiler market client. **Zero `PySide6` imports.**
- `df_tracker/capture/` — Read-only screen capture (`mss`), Win32 window geometry, and RapidOCR engine.
- `df_tracker/ui/` — PySide6 overlay, 6-tab dashboard, screen-snipper calibrator, charts, themes, hotkeys, and tray.

## Verification Checklist

Run these before opening a PR:

```powershell
.venv\Scripts\python.exe -m compileall -q df_tracker tests run.py
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m pytest -q
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe run.py --smoke-test
```

## Guidelines

1. **Read-only capture only**: Never read or inject Dead Frontier process memory or send automated game inputs.
2. **Rate-limit safety**: DFProfiler lookups must check the SQLite cache first, enforce the request throttle, and honor HTTP `429` cooldowns.
3. **Headless tests**: UI tests must run cleanly under `QT_QPA_PLATFORM=offscreen`.
4. **No local artifacts in git**: Never commit `.db` files, `data/crops/`, `dist/`, `release/`, or `.venv/`.
