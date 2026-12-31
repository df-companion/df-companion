# DF Companion Bug Report Relay (Cloudflare Worker)

Receives sanitized in-app bug reports from DF Companion (zero GitHub login for users) and opens GitHub Issues on `df-companion/df-companion` as `df-companion-bot`.

- **Rate limit:** 3 reports per 15 minutes per IP (stored only as a SHA-256 hash in Cloudflare Cache API — no raw IPs saved).
- **Privacy:** Defensively scrubs Windows/macOS/Linux user paths before creating the issue.
- **Diagnostic bundle attachments:** Optional sanitized `.zip` uploads (up to 2 MB) are stored in Cloudflare R2 (`df-companion-bug-reports`) under `reports/<id>.zip` and served from `GET /files/<id>.zip`.
- **No secrets in repo:** `GITHUB_BOT_TOKEN` is stored strictly as a Cloudflare Worker secret.

## 5-Step Deploy

1. Authenticate Wrangler with your free Cloudflare account:
   ```powershell
   npx wrangler login
   ```
2. Create the R2 bucket and configure a 90-day lifecycle expiration rule on `reports/` (if not already created):
   ```powershell
   cd workers/bug-report-relay
   npx wrangler r2 bucket create df-companion-bug-reports
   npx wrangler r2 bucket lifecycle add df-companion-bug-reports --id expire-90d --prefix reports/ --expire-days 90
   ```
   *(If setting it in the Cloudflare dashboard instead: **R2 → df-companion-bug-reports → Settings → Object lifecycle rules → Add rule**: prefix `reports/`, delete objects after `90` days.)*
3. Add a fine-grained GitHub PAT for **`df-companion-bot`** scoped strictly to `df-companion/df-companion` with **`Issues: Read and write`**:
   ```powershell
   npx wrangler secret put GITHUB_BOT_TOKEN
   ```
4. Deploy the Worker:
   ```powershell
   npx wrangler deploy
   ```
5. If your deployed `workers.dev` URL differs from `https://df-companion-reports.1005904.workers.dev/report`, update `DEFAULT_BUG_REPORT_ENDPOINT` in `df_tracker/core/diagnostics.py` (or set `bug_report_endpoint` in your local DF Companion settings).
