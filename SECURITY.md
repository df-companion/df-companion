# Security Policy

## Safety, Read-Only Design & Disclaimer

DF Companion is strictly a **read-only screen capture companion**:
- Uses `mss` screen capture and standard Win32 window-geometry APIs only.
- **Never** reads or writes Dead Frontier process memory.
- **Never** injects DLLs, modifies game files, or sends automated inputs/macros (it performs zero game actions on a player's behalf).
- All session data, loot logs, and OCR crop thumbnails are stored locally in SQLite on your machine. No screenshots are uploaded automatically; a loot crop is only included if you explicitly check that option when submitting an in-app bug report.

### Unofficial Tool — Use at Your Own Risk

DF Companion is an independent, fan-made open-source project and is **not** affiliated with, endorsed by, or approved by Dead Frontier or Creaky Corpse Ltd. Because Dead Frontier no longer formally reviews or approves player-made scripts/tools and third-party tool rules can be ambiguous or change without notice, we cannot guarantee that using DF Companion is risk-free under Dead Frontier's Terms of Service. **Use at your own risk.** The maintainers assume no liability for any account actions, warnings, or bans.

## Reporting a Vulnerability

If you discover a security or privacy issue, please open a private security advisory on GitHub or report it through the repository's **Security** tab instead of filing a public issue with exploit details.
