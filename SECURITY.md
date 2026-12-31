# Security Policy

## Safety & Read-Only Guarantee

DF Companion is strictly a **read-only screen capture companion**:
- Uses `mss` screen capture and standard Win32 window-geometry APIs only.
- **Never** reads or writes Dead Frontier process memory.
- **Never** injects DLLs, modifies game files, or sends automated inputs/macros.
- All session data, loot logs, and OCR crop thumbnails are stored locally in SQLite on your machine. No screenshots are ever uploaded anywhere.

## Reporting a Vulnerability

If you discover a security or privacy issue, please open a private security advisory on GitHub or report it through the repository's **Security** tab instead of filing a public issue with exploit details.
