const MAX_BODY_BYTES = 3145728;
const MAX_ZIP_BYTES = 2 * 1024 * 1024;
const RATE_LIMIT_MAX = 3;
const RATE_LIMIT_WINDOW_SECONDS = 900;
const FILES_PATH_RE = /^\/files\/([a-f0-9]{16,64}\.zip)$/i;

const WIN_USER_BS_RE = new RegExp("([A-Za-z]:)\\\\+" + "Users" + "\\\\+([^\\\\/\\s\"'<>|]+)", "gi");
const WIN_USER_FS_RE = new RegExp("([A-Za-z]:)/" + "Users" + "/([^\\\\/\\s\"'<>|]+)", "gi");
const UNIX_USERS_RE = new RegExp("(/" + "Users" + "/)([^/\\s\"'<>|]+)", "g");
const UNIX_HOME_RE = /\/home\/([^/\s"'<>|]+)/g;

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}

function scrubPaths(value, depth = 0) {
  if (depth > 16) {
    return null;
  }
  if (typeof value === "string") {
    return value
      .replace(WIN_USER_BS_RE, "$1\\" + "Users" + "\\<redacted>")
      .replace(WIN_USER_FS_RE, "$1/" + "Users" + "/<redacted>")
      .replace(UNIX_USERS_RE, "$1<redacted>")
      .replace(UNIX_HOME_RE, "/home/<redacted>");
  }
  if (Array.isArray(value)) {
    return value.map((item) => scrubPaths(item, depth + 1));
  }
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      const safeKey = scrubPaths(k, depth + 1);
      if (k === "attachment_zip_base64") {
        out[safeKey] = v;
      } else {
        out[safeKey] = scrubPaths(v, depth + 1);
      }
    }
    return out;
  }
  return value;
}

function escapeFence(text) {
  return String(text || "").replace(/```/g, "`\u200b``");
}

function sanitizeInline(text, maxLen) {
  return String(text || "")
    .replace(/[`\r\n]+/g, " ")
    .trim()
    .slice(0, maxLen);
}

async function sha256Hex(input) {
  const bytes = new TextEncoder().encode(input);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function checkRateLimit(request) {
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const bucket = Math.floor(Date.now() / (RATE_LIMIT_WINDOW_SECONDS * 1000));
  const keyHash = await sha256Hex(`${ip}:${bucket}`);
  const cacheKey = new Request(`https://rate-limit.invalid/${keyHash}`);
  const cache = caches.default;
  const cached = await cache.match(cacheKey);
  const count = cached ? Number.parseInt(await cached.text(), 10) || 0 : 0;
  if (count >= RATE_LIMIT_MAX) {
    return false;
  }
  await cache.put(
    cacheKey,
    new Response(String(count + 1), {
      headers: {
        "Cache-Control": `public, max-age=${RATE_LIMIT_WINDOW_SECONDS}`,
      },
    })
  );
  return true;
}

function generateReportId() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function decodeAndValidateZip(b64) {
  const compact = String(b64 || "").replace(/\s+/g, "");
  if (!compact) {
    return { error: "Attachment is empty.", status: 400 };
  }
  const estimatedBytes = Math.floor((compact.length * 3) / 4);
  if (estimatedBytes > MAX_ZIP_BYTES + 64) {
    return { error: "Attachment zip exceeds the 2 MB limit.", status: 413 };
  }
  let binary;
  try {
    binary = atob(compact);
  } catch {
    return { error: "Invalid base64 attachment.", status: 400 };
  }
  if (binary.length === 0) {
    return { error: "Attachment is empty.", status: 400 };
  }
  if (binary.length > MAX_ZIP_BYTES) {
    return { error: "Attachment zip exceeds the 2 MB limit.", status: 413 };
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  if (
    bytes.length < 4 ||
    bytes[0] !== 0x50 ||
    bytes[1] !== 0x4b ||
    bytes[2] !== 0x03 ||
    bytes[3] !== 0x04
  ) {
    return { error: "Attachment must be a valid .zip archive.", status: 400 };
  }
  return { bytes };
}

function formatIssueBody(payload, attachmentMeta = {}) {
  const version = sanitizeInline(payload.app_version || "unknown", 32) || "unknown";
  const lines = [
    "## Summary",
    String(payload.description || "").slice(0, 4000),
  ];

  const steps = String(payload.steps || "").trim().slice(0, 2000);
  if (steps) {
    lines.push("", "## Steps to Reproduce", steps);
  }

  if (attachmentMeta.attachmentUrl) {
    const sizeKb = attachmentMeta.attachmentSizeKb || 1;
    lines.push(
      "",
      "## Diagnostic Bundle",
      `- [Download sanitized diagnostic bundle (.zip) (${sizeKb} KB)](${attachmentMeta.attachmentUrl})`
    );
  }

  lines.push("", "## Environment", `- DF Companion version: \`v${version}\``);

  if (payload.include_diagnostics !== false) {
    if (payload.environment && typeof payload.environment === "object") {
      const envInfo = payload.environment;
      if (envInfo.os) {
        lines.push(`- OS: \`${sanitizeInline(envInfo.os, 120)}\``);
      }
      if (envInfo.display && envInfo.display.width && envInfo.display.height) {
        const dw = Number(envInfo.display.width);
        const dh = Number(envInfo.display.height);
        const dpr = Number(envInfo.display.device_pixel_ratio || 1);
        if (Number.isFinite(dw) && dw > 0 && Number.isFinite(dh) && dh > 0) {
          const safeDpr = Number.isFinite(dpr) && dpr > 0 ? dpr : 1;
          lines.push(`- Display: \`${Math.round(dw)}x${Math.round(dh)} @ ${safeDpr}x\``);
        }
      }
    }
    if (payload.bottleneck_summary) {
      lines.push(`- Bottleneck: ${sanitizeInline(payload.bottleneck_summary, 240)}`);
    }
    if (payload.performance && typeof payload.performance === "object") {
      lines.push(
        "",
        "<details><summary>Performance Summary</summary>",
        "",
        "```json",
        escapeFence(JSON.stringify(payload.performance, null, 2).slice(0, 6000)),
        "```",
        "</details>"
      );
    }
    if (Array.isArray(payload.ocr_debug_lines) && payload.ocr_debug_lines.length > 0) {
      lines.push(
        "",
        "<details><summary>OCR Debug Log (last 80 lines)</summary>",
        "",
        "```text",
        escapeFence(payload.ocr_debug_lines.slice(-80).join("\n").slice(0, 8000)),
        "```",
        "</details>"
      );
    }
    if (Array.isArray(payload.recent_errors) && payload.recent_errors.length > 0) {
      lines.push(
        "",
        "<details><summary>Recent Errors</summary>",
        "",
        "```text",
        escapeFence(payload.recent_errors.slice(-20).join("\n").slice(0, 4000)),
        "```",
        "</details>"
      );
    }
  }

  lines.push("", "_Submitted anonymously via DF Companion in-app bug reporter._");
  return lines.join("\n");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse({ ok: true });
    }
    const fileMatch = request.method === "GET" ? FILES_PATH_RE.exec(url.pathname) : null;
    if (fileMatch) {
      const filename = fileMatch[1].toLowerCase();
      if (!env.REPORTS_BUCKET) {
        return jsonResponse({ ok: false, error: "Not found" }, 404);
      }
      let obj;
      try {
        obj = await env.REPORTS_BUCKET.get(`reports/${filename}`);
      } catch {
        return jsonResponse({ ok: false, error: "Storage error" }, 502);
      }
      if (!obj) {
        return jsonResponse({ ok: false, error: "Not found" }, 404);
      }
      return new Response(obj.body, {
        status: 200,
        headers: {
          "Content-Type": "application/zip",
          "Content-Disposition": `attachment; filename="${filename}"`,
          "Cache-Control": "private, max-age=3600",
          "X-Content-Type-Options": "nosniff",
        },
      });
    }
    if (request.method !== "POST" || url.pathname !== "/report") {
      return jsonResponse({ ok: false, error: "Not found" }, 404);
    }

    const contentLength = Number.parseInt(request.headers.get("content-length") || "0", 10);
    if (contentLength > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    }

    let rawText;
    try {
      rawText = await request.text();
    } catch {
      return jsonResponse({ ok: false, error: "Could not read request body" }, 400);
    }
    const bodyByteLength = new TextEncoder().encode(rawText).byteLength;
    if (bodyByteLength > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    }

    let parsed;
    try {
      parsed = JSON.parse(rawText);
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON" }, 400);
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return jsonResponse({ ok: false, error: "Invalid JSON object" }, 400);
    }

    const clean = scrubPaths(parsed);
    const title = sanitizeInline(typeof clean.title === "string" ? clean.title : "", 140);
    const description = (typeof clean.description === "string" ? clean.description : "").trim().slice(0, 4000);
    if (!title || !description) {
      return jsonResponse({ ok: false, error: "Title and description are required." }, 400);
    }

    const allowed = await checkRateLimit(request);
    if (!allowed) {
      return jsonResponse(
        { ok: false, error: "Rate limit reached. Please try again in 15 minutes." },
        429
      );
    }

    const owner = env.GITHUB_OWNER || "df-companion";
    const repo = env.GITHUB_REPO || "df-companion";
    const token = env.GITHUB_BOT_TOKEN;
    if (!token) {
      return jsonResponse({ ok: false, error: "Relay is not configured yet." }, 503);
    }

    const version = sanitizeInline(clean.app_version || "0.2.0", 32) || "0.2.0";
    let attachmentUrl = "";
    let attachmentSizeKb = 0;
    let storedKey = "";
    if (
      typeof clean.attachment_zip_base64 === "string" &&
      clean.attachment_zip_base64.trim().length > 0 &&
      env.REPORTS_BUCKET
    ) {
      const decoded = decodeAndValidateZip(clean.attachment_zip_base64);
      if (decoded.error) {
        return jsonResponse({ ok: false, error: decoded.error }, decoded.status || 400);
      }
      const storedName = `${generateReportId()}.zip`;
      storedKey = `reports/${storedName}`;
      try {
        await env.REPORTS_BUCKET.put(storedKey, decoded.bytes, {
          httpMetadata: {
            contentType: "application/zip",
            contentDisposition: `attachment; filename="${storedName}"`,
          },
          customMetadata: {
            app_version: version,
            uploaded_at: new Date().toISOString(),
          },
        });
      } catch {
        return jsonResponse({ ok: false, error: "Failed to store attachment" }, 502);
      }
      attachmentUrl = `${url.origin}/files/${storedName}`;
      attachmentSizeKb = Math.max(1, Math.round(decoded.bytes.byteLength / 1024));
    }

    const cleanupStored = async () => {
      if (storedKey && env.REPORTS_BUCKET) {
        try {
          await env.REPORTS_BUCKET.delete(storedKey);
        } catch {
          return;
        }
      }
    };

    let ghResp;
    try {
      ghResp = await fetch(`https://api.github.com/repos/${owner}/${repo}/issues`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/vnd.github+json",
          "User-Agent": "df-companion-report-relay/1.0",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          title: `[In-App] v${version}: ${title}`,
          body: formatIssueBody(clean, { attachmentUrl, attachmentSizeKb }),
          labels: ["bug", "in-app-report"],
        }),
      });
    } catch {
      await cleanupStored();
      return jsonResponse({ ok: false, error: "Failed to reach GitHub API" }, 502);
    }

    if (!ghResp.ok) {
      await cleanupStored();
      return jsonResponse(
        { ok: false, error: `GitHub API returned HTTP ${ghResp.status}` },
        502
      );
    }

    let issue;
    try {
      issue = await ghResp.json();
    } catch {
      await cleanupStored();
      return jsonResponse({ ok: false, error: "Invalid response from GitHub API" }, 502);
    }
    return jsonResponse(
      {
        ok: true,
        issue_number: issue.number,
        issue_url: issue.html_url,
        attachment_url: attachmentUrl,
      },
      201
    );
  },
};
