const MAX_BODY_BYTES = 131072;
const RATE_LIMIT_MAX = 3;
const RATE_LIMIT_WINDOW_SECONDS = 900;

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

function scrubPaths(value) {
  if (typeof value === "string") {
    return value
      .replace(WIN_USER_BS_RE, "$1\\" + "Users" + "\\<redacted>")
      .replace(WIN_USER_FS_RE, "$1/" + "Users" + "/<redacted>")
      .replace(UNIX_USERS_RE, "$1<redacted>")
      .replace(UNIX_HOME_RE, "/home/<redacted>");
  }
  if (Array.isArray(value)) {
    return value.map(scrubPaths);
  }
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      out[scrubPaths(k)] = scrubPaths(v);
    }
    return out;
  }
  return value;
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

function formatIssueBody(payload) {
  const version = String(payload.app_version || "unknown").slice(0, 32);
  const lines = [
    "## Summary",
    String(payload.description || "").slice(0, 4000),
  ];

  const steps = String(payload.steps || "").trim().slice(0, 2000);
  if (steps) {
    lines.push("", "## Steps to Reproduce", steps);
  }

  lines.push("", "## Environment", `- DF Companion version: \`v${version}\``);

  if (payload.include_diagnostics !== false) {
    if (payload.environment && typeof payload.environment === "object") {
      const envInfo = payload.environment;
      if (envInfo.os) {
        lines.push(`- OS: \`${String(envInfo.os).slice(0, 120)}\``);
      }
      if (envInfo.display && envInfo.display.width && envInfo.display.height) {
        lines.push(
          `- Display: \`${envInfo.display.width}x${envInfo.display.height} @ ${envInfo.display.device_pixel_ratio || 1}x\``
        );
      }
    }
    if (payload.bottleneck_summary) {
      lines.push(`- Bottleneck: ${String(payload.bottleneck_summary).slice(0, 240)}`);
    }
    if (payload.performance && typeof payload.performance === "object") {
      lines.push(
        "",
        "<details><summary>Performance Summary</summary>",
        "",
        "```json",
        JSON.stringify(payload.performance, null, 2).slice(0, 6000),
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
        payload.ocr_debug_lines.slice(-80).join("\n").slice(0, 8000),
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
        payload.recent_errors.slice(-20).join("\n").slice(0, 4000),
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
    if (request.method !== "POST" || url.pathname !== "/report") {
      return jsonResponse({ ok: false, error: "Not found" }, 404);
    }

    const contentLength = Number.parseInt(request.headers.get("content-length") || "0", 10);
    if (contentLength > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    }

    const allowed = await checkRateLimit(request);
    if (!allowed) {
      return jsonResponse(
        { ok: false, error: "Rate limit reached. Please try again in 15 minutes." },
        429
      );
    }

    let rawText;
    try {
      rawText = await request.text();
    } catch {
      return jsonResponse({ ok: false, error: "Could not read request body" }, 400);
    }
    if (rawText.length > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: "Payload too large" }, 413);
    }

    let parsed;
    try {
      parsed = JSON.parse(rawText);
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON" }, 400);
    }

    const clean = scrubPaths(parsed || {});
    const title = String(clean.title || "").trim().slice(0, 140);
    const description = String(clean.description || "").trim().slice(0, 4000);
    if (!title || !description) {
      return jsonResponse({ ok: false, error: "Title and description are required." }, 400);
    }

    const owner = env.GITHUB_OWNER || "df-companion";
    const repo = env.GITHUB_REPO || "df-companion";
    const token = env.GITHUB_BOT_TOKEN;
    if (!token) {
      return jsonResponse({ ok: false, error: "Relay is not configured yet." }, 503);
    }

    const version = String(clean.app_version || "0.2.0").slice(0, 32);
    const ghResp = await fetch(`https://api.github.com/repos/${owner}/${repo}/issues`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "df-companion-report-relay/1.0",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        title: `[In-App] v${version}: ${title}`,
        body: formatIssueBody(clean),
        labels: ["bug", "in-app-report"],
      }),
    });

    if (!ghResp.ok) {
      return jsonResponse(
        { ok: false, error: `GitHub API returned HTTP ${ghResp.status}` },
        502
      );
    }

    const issue = await ghResp.json();
    return jsonResponse(
      {
        ok: true,
        issue_number: issue.number,
        issue_url: issue.html_url,
      },
      201
    );
  },
};
