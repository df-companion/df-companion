# DF Companion Bug Report Relay (Cloudflare Worker)

Receives sanitized in-app bug reports from DF Companion (zero GitHub login for users) and opens GitHub Issues on `df-companion/df-companion` as `df-companion-bot`.

- **Rate limit:** 3 reports per 15 minutes per IP (stored only as a SHA-256 hash in Cloudflare Cache API — no raw IPs saved).
- **Privacy:** Defensively scrubs Windows/macOS/Linux user paths before creating the issue.
- **No secrets in repo:** `GITHUB_BOT_TOKEN` is stored strictly as a Cloudflare Worker secret.

## 4-Step Deploy

1. Authenticate Wrangler with your free Cloudflare account:
   ```powershell
   npx wrangler login
   ```
2. Add a fine-grained GitHub PAT for **`df-companion-bot`** scoped strictly to `df-companion/df-companion` with **`Issues: Read and write`**:
   ```powershell
   cd workers/bug-report-relay
   npx wrangler secret put GITHUB_BOT_TOKEN
   ```
3. Deploy the Worker:
   ```powershell
   npx wrangler deploy
   ```
4. If your deployed `workers.dev` URL differs from `https://df-companion-reports.df-companion.workers.dev/report`, update `DEFAULT_BUG_REPORT_ENDPOINT` in `df_tracker/core/diagnostics.py` (or set `bug_report_endpoint` in your local DF Companion settings).
