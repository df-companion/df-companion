from __future__ import annotations

import base64
from dataclasses import dataclass
import getpass
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import time
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from df_tracker import GITHUB_REPO_URL
from df_tracker.core.perf_monitor import PerfSnapshot, SpikeEvent
from df_tracker.core.tracer import SpanTracer

DEFAULT_BUG_REPORT_ENDPOINT = (
    "https://df-companion-reports.1005904.workers.dev/report"
)
MAX_ATTACHMENT_ZIP_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class BugReportSubmissionResult:
    ok: bool
    status_code: int
    issue_url: str = ""
    issue_number: Optional[int] = None
    attachment_url: str = ""
    message: str = ""

SAFE_DIAGNOSTIC_SETTING_KEYS: tuple[str, ...] = (
    "theme_id",
    "trade_zone",
    "ocr_poll_interval_seconds",
    "exp_live_window_seconds",
    "exp_rolling_window_seconds",
    "auto_session_inner_city",
    "min_take_value",
    "save_loot_crops",
    "overlay_scale",
    "overlay_opacity",
    "dashboard_opacity",
    "overlay_rows",
    "calibration_regions",
)

_WIN_USER_BS_RE = re.compile(r"([A-Za-z]:)\\+(?:Users)\\+([^\\/\s\"'<>|]+)", re.IGNORECASE)
_WIN_USER_FS_RE = re.compile(r"([A-Za-z]:)/(?:Users)/([^\\/\s\"'<>|]+)", re.IGNORECASE)
_UNIX_USERS_RE = re.compile(r"(/)(?:Users)/([^/\s\"'<>|]+)")
_UNIX_HOME_RE = re.compile(r"(/)(?:home)/([^/\s\"'<>|]+)")


def _default_redactions() -> list[str]:
    items: list[str] = []
    try:
        home = os.path.expanduser("~")
        if home and len(home) >= 3:
            items.append(home)
            items.append(home.replace("\\", "/"))
    except Exception:
        pass
    try:
        user = getpass.getuser()
        if user and len(user) >= 3:
            items.append(user)
    except Exception:
        pass
    return items


def sanitize_text(text: str, *, extra_redactions: Sequence[str] = ()) -> str:
    if not text:
        return ""
    result = str(text)
    result = _WIN_USER_BS_RE.sub(lambda m: f"{m.group(1)}\\Users\\<redacted>", result)
    result = _WIN_USER_FS_RE.sub(lambda m: f"{m.group(1)}/" + "Users" + "/<redacted>", result)
    result = _UNIX_USERS_RE.sub(r"\1Users/<redacted>", result)
    result = _UNIX_HOME_RE.sub(r"\1home/<redacted>", result)

    redactions = list(_default_redactions())
    for item in extra_redactions:
        if item and len(str(item)) >= 3:
            redactions.append(str(item))

    for token in sorted(set(redactions), key=len, reverse=True):
        if token in result:
            result = result.replace(token, "<redacted>")
    return result


def sanitize_value(value: Any, *, extra_redactions: Sequence[str] = ()) -> Any:
    if isinstance(value, str):
        return sanitize_text(value, extra_redactions=extra_redactions)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {
            sanitize_text(str(k), extra_redactions=extra_redactions): sanitize_value(
                v, extra_redactions=extra_redactions
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [sanitize_value(v, extra_redactions=extra_redactions) for v in value]
    if isinstance(value, tuple):
        return [sanitize_value(v, extra_redactions=extra_redactions) for v in value]
    return value


def build_github_issue_url(
    app_version: str,
    os_summary: str,
    bottleneck_summary: str = "",
) -> str:
    clean_os = sanitize_text(os_summary).strip()
    clean_bottleneck = sanitize_text(bottleneck_summary).strip()
    body_lines = [
        "## What happened?",
        "Describe the bug clearly.",
        "",
        "## Environment",
        f"- DF Companion version: v{app_version}",
        f"- OS: {clean_os}",
    ]
    if clean_bottleneck:
        body_lines.append(f"- Top bottleneck: {clean_bottleneck}")
    body_lines.extend(
        [
            "",
            "## Diagnostic Bundle",
            "Attach the sanitized `.zip` exported from **Settings → Export Bug Report (.zip)**.",
        ]
    )
    params = {
        "template": "bug_report.md",
        "title": f"[Bug] v{app_version}: ",
        "body": "\n".join(body_lines),
    }
    return f"{GITHUB_REPO_URL}/issues/new?{urllib.parse.urlencode(params)}"


def build_bug_report_zip_bytes(
    *,
    app_version: str,
    settings: Mapping[str, Any],
    perf_snapshot: Optional[PerfSnapshot] = None,
    spikes: Sequence[SpikeEvent] = (),
    tracer: Optional[SpanTracer] = None,
    ocr_debug_lines: Sequence[str] = (),
    recent_errors: Sequence[str] = (),
    display_info: Optional[Mapping[str, Any]] = None,
    include_last_crop: bool = False,
    last_crop_path: Optional[str | Path] = None,
    extra_redactions: Sequence[str] = (),
) -> bytes:
    safe_settings = {
        key: settings[key]
        for key in SAFE_DIAGNOSTIC_SETTING_KEYS
        if key in settings
    }
    env_payload = sanitize_value(
        {
            "app_version": str(app_version),
            "exported_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "os": f"{platform.system()} {platform.release()} ({platform.version()})",
            "python_version": platform.python_version(),
            "architecture": platform.machine(),
            "display": dict(display_info or {}),
            "settings": safe_settings,
        },
        extra_redactions=extra_redactions,
    )

    perf_payload: dict[str, Any] = {"snapshot": None, "spikes": []}
    if perf_snapshot is not None:
        perf_payload["snapshot"] = {
            "cpu_percent": perf_snapshot.cpu_percent,
            "last_ocr_ms": perf_snapshot.last_ocr_ms,
            "max_ocr_ms": perf_snapshot.max_ocr_ms,
            "last_ui_ms": perf_snapshot.last_ui_ms,
            "max_ui_ms": perf_snapshot.max_ui_ms,
            "spike_count": perf_snapshot.spike_count,
        }
    perf_payload["spikes"] = [
        {
            "timestamp": s.timestamp,
            "elapsed_seconds": s.elapsed_seconds,
            "kind": s.kind,
            "cpu_percent": s.cpu_percent,
            "memory_mb": s.memory_mb,
            "ocr_ms": s.ocr_ms,
            "ui_ms": s.ui_ms,
            "verdict": s.verdict,
            "detail": s.detail,
        }
        for s in list(spikes)[-50:]
    ]
    if tracer is not None:
        perf_payload["bottleneck_summary"] = tracer.bottleneck_summary(120)
    perf_payload = sanitize_value(perf_payload, extra_redactions=extra_redactions)

    slow_spans = tracer.slowest_trace_spans(max_traces=5) if tracer is not None else []
    slow_payload = sanitize_value(
        {
            "spans": [
                {
                    "trace_id": s.trace_id,
                    "span_id": s.span_id,
                    "parent_span_id": s.parent_span_id,
                    "name": s.name,
                    "category": s.category,
                    "start_ns": s.start_ns,
                    "end_ns": s.end_ns,
                    "duration_ms": s.duration_ms,
                    "thread_name": s.thread_name,
                    "attributes": s.attributes,
                    "status": s.status,
                }
                for s in slow_spans
            ]
        },
        extra_redactions=extra_redactions,
    )

    chrome_payload = sanitize_value(
        tracer.to_chrome_trace_dict(limit=300) if tracer is not None else {"traceEvents": [], "displayTimeUnit": "ms"},
        extra_redactions=extra_redactions,
    )

    ocr_text = "\n".join(
        sanitize_text(line, extra_redactions=extra_redactions)
        for line in list(ocr_debug_lines)[-200:]
    )
    errors_text = "\n".join(
        sanitize_text(line, extra_redactions=extra_redactions)
        for line in list(recent_errors)[-50:]
    )
    readme_text = (
        f"DF Companion v{app_version} — Sanitized Diagnostic Bundle\n"
        "==========================================================\n"
        "Personal user paths and usernames have been scrubbed automatically.\n"
        "Attach this zip to your GitHub issue.\n\n"
        "Included files:\n"
        "- environment.json: version, OS, display info, safe settings\n"
        "- performance_summary.json: CPU/RAM/OCR/UI stats and recent spikes\n"
        "- slow_traces.json: up to 5 slowest hierarchical trace groups\n"
        "- chrome_trace.json: Chrome DevTools trace events (last 300 spans)\n"
        "- ocr_debug_log.txt: last 200 OCR debug log lines\n"
        "- unhandled_errors.txt: recent recorded error messages\n"
        "- last_loot_crop.png: included only if you checked the opt-in box\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", readme_text)
        zf.writestr("environment.json", json.dumps(env_payload, indent=2))
        zf.writestr("performance_summary.json", json.dumps(perf_payload, indent=2))
        zf.writestr("slow_traces.json", json.dumps(slow_payload, indent=2))
        zf.writestr("chrome_trace.json", json.dumps(chrome_payload, indent=2))
        zf.writestr("ocr_debug_log.txt", ocr_text)
        zf.writestr("unhandled_errors.txt", errors_text)
        if include_last_crop and last_crop_path is not None:
            crop_file = Path(last_crop_path)
            if crop_file.is_file():
                zf.write(crop_file, arcname="last_loot_crop.png")
    return buf.getvalue()


def export_bug_report_zip(
    output_path: str | Path,
    *,
    app_version: str,
    settings: Mapping[str, Any],
    perf_snapshot: Optional[PerfSnapshot] = None,
    spikes: Sequence[SpikeEvent] = (),
    tracer: Optional[SpanTracer] = None,
    ocr_debug_lines: Sequence[str] = (),
    recent_errors: Sequence[str] = (),
    display_info: Optional[Mapping[str, Any]] = None,
    include_last_crop: bool = False,
    last_crop_path: Optional[str | Path] = None,
    extra_redactions: Sequence[str] = (),
) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = build_bug_report_zip_bytes(
        app_version=app_version,
        settings=settings,
        perf_snapshot=perf_snapshot,
        spikes=spikes,
        tracer=tracer,
        ocr_debug_lines=ocr_debug_lines,
        recent_errors=recent_errors,
        display_info=display_info,
        include_last_crop=include_last_crop,
        last_crop_path=last_crop_path,
        extra_redactions=extra_redactions,
    )
    out.write_bytes(data)
    return out


def build_bug_report_payload(
    *,
    title: str,
    description: str,
    steps: str = "",
    app_version: str,
    settings: Optional[Mapping[str, Any]] = None,
    perf_snapshot: Optional[PerfSnapshot] = None,
    spikes: Sequence[SpikeEvent] = (),
    tracer: Optional[SpanTracer] = None,
    ocr_debug_lines: Sequence[str] = (),
    recent_errors: Sequence[str] = (),
    display_info: Optional[Mapping[str, Any]] = None,
    include_diagnostics: bool = True,
    attachment_zip_bytes: Optional[bytes] = None,
    attachment_filename: str = "",
    extra_redactions: Sequence[str] = (),
) -> dict[str, Any]:
    clean_title = sanitize_text(title, extra_redactions=extra_redactions).strip()[:140]
    clean_desc = sanitize_text(description, extra_redactions=extra_redactions).strip()[:4000]
    clean_steps = sanitize_text(steps, extra_redactions=extra_redactions).strip()[:2000]

    payload: dict[str, Any] = {
        "title": clean_title,
        "description": clean_desc,
        "steps": clean_steps,
        "app_version": str(app_version),
        "include_diagnostics": bool(include_diagnostics),
    }

    if include_diagnostics:
        src_settings = dict(settings or {})
        safe_settings = {
            key: src_settings[key]
            for key in SAFE_DIAGNOSTIC_SETTING_KEYS
            if key in src_settings
        }
        payload["environment"] = sanitize_value(
            {
                "os": f"{platform.system()} {platform.release()} ({platform.version()})",
                "python_version": platform.python_version(),
                "architecture": platform.machine(),
                "display": dict(display_info or {}),
                "settings": safe_settings,
            },
            extra_redactions=extra_redactions,
        )
        perf_data: dict[str, Any] = {"snapshot": None, "spikes": []}
        if perf_snapshot is not None:
            perf_data["snapshot"] = {
                "cpu_percent": perf_snapshot.cpu_percent,
                "last_ocr_ms": perf_snapshot.last_ocr_ms,
                "max_ocr_ms": perf_snapshot.max_ocr_ms,
                "last_ui_ms": perf_snapshot.last_ui_ms,
                "max_ui_ms": perf_snapshot.max_ui_ms,
                "spike_count": perf_snapshot.spike_count,
            }
        perf_data["spikes"] = [
            {
                "elapsed_seconds": s.elapsed_seconds,
                "kind": s.kind,
                "cpu_percent": s.cpu_percent,
                "memory_mb": s.memory_mb,
                "ocr_ms": s.ocr_ms,
                "ui_ms": s.ui_ms,
                "verdict": s.verdict,
            }
            for s in list(spikes)[-20:]
        ]
        payload["performance"] = sanitize_value(perf_data, extra_redactions=extra_redactions)
        if tracer is not None:
            payload["bottleneck_summary"] = sanitize_text(
                tracer.bottleneck_summary(120), extra_redactions=extra_redactions
            )
        payload["ocr_debug_lines"] = [
            sanitize_text(line, extra_redactions=extra_redactions)[:300]
            for line in list(ocr_debug_lines)[-80:]
        ]
        payload["recent_errors"] = [
            sanitize_text(line, extra_redactions=extra_redactions)[:400]
            for line in list(recent_errors)[-20:]
        ]
    if (
        attachment_zip_bytes is not None
        and 0 < len(attachment_zip_bytes) <= MAX_ATTACHMENT_ZIP_BYTES
    ):
        payload["attachment_zip_base64"] = base64.b64encode(
            bytes(attachment_zip_bytes)
        ).decode("ascii")
        safe_name = Path(
            sanitize_text(attachment_filename or "diagnostics.zip", extra_redactions=extra_redactions)
        ).name
        if not safe_name.lower().endswith(".zip"):
            safe_name = "diagnostics.zip"
        payload["attachment_filename"] = safe_name[:80]
    return payload


def submit_bug_report(
    endpoint_url: str,
    payload: Mapping[str, Any],
    *,
    app_version: str = "0.3.3",
    timeout: float = 20.0,
    opener: Optional[Callable[..., Any]] = None,
) -> BugReportSubmissionResult:
    url = str(endpoint_url or "").strip()
    if not (url.startswith("https://") or url.startswith("http://")):
        return BugReportSubmissionResult(
            ok=False,
            status_code=0,
            message="Invalid bug report endpoint URL.",
        )

    body = json.dumps(dict(payload)).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"DFCompanion/{app_version}",
        },
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen

    try:
        with open_fn(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        except Exception:
            pass
        if status == 429:
            return BugReportSubmissionResult(
                ok=False,
                status_code=429,
                message="Rate limit reached — please try again later or export a .zip.",
            )
        detail = ""
        try:
            parsed_err = json.loads(raw)
            if isinstance(parsed_err, Mapping):
                detail = str(parsed_err.get("error") or parsed_err.get("message") or "").strip()
        except Exception:
            pass
        return BugReportSubmissionResult(
            ok=False,
            status_code=status,
            message=detail or f"Submission failed (HTTP {status}). You can export a .zip instead.",
        )
    except Exception as exc:
        return BugReportSubmissionResult(
            ok=False,
            status_code=0,
            message=f"Could not reach bug report server ({type(exc).__name__}). Try Export Bug Report (.zip).",
        )

    if status not in (200, 201):
        return BugReportSubmissionResult(
            ok=False,
            status_code=status,
            message=f"Unexpected response (HTTP {status}). You can export a .zip instead.",
        )

    issue_url = ""
    issue_number: Optional[int] = None
    attachment_url = ""
    try:
        data = json.loads(raw) if raw else {}
        if isinstance(data, Mapping):
            issue_url = str(data.get("issue_url") or "")
            attachment_url = str(data.get("attachment_url") or "")
            raw_num = data.get("issue_number")
            if raw_num is not None:
                issue_number = int(raw_num)
    except Exception:
        pass

    if issue_number is not None:
        msg = f"Report sent as Issue #{issue_number}."
    else:
        msg = "Report sent successfully."
    return BugReportSubmissionResult(
        ok=True,
        status_code=status,
        issue_url=issue_url,
        issue_number=issue_number,
        attachment_url=attachment_url,
        message=msg,
    )
