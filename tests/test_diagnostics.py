from __future__ import annotations

import json
from pathlib import Path
import urllib.parse
import zipfile

from PySide6.QtWidgets import QApplication

from df_tracker.core.diagnostics import (
    build_bug_report_payload,
    build_github_issue_url,
    export_bug_report_zip,
    sanitize_text,
    sanitize_value,
    submit_bug_report,
)
from df_tracker.core.models import LootKind, LootReading
from df_tracker.core.perf_monitor import PerfMonitor
from df_tracker.core.tracer import SpanTracer


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_sanitize_text_and_value_scrub_user_paths() -> None:
    win_bs = "C:" + "\\Users\\sampleuser\\AppData\\Local\\DFTracker"
    win_fs = "C:/" + "Users/sampleuser/Desktop/trace.json"
    mac_path = "/" + "Users/sampleuser/Library/Logs/app.log"
    linux_path = "/" + "home/sampleuser/.local/share/df"

    cleaned_bs = sanitize_text(win_bs)
    assert "sampleuser" not in cleaned_bs
    assert "<redacted>" in cleaned_bs

    cleaned_fs = sanitize_text(win_fs)
    assert "sampleuser" not in cleaned_fs
    assert "<redacted>" in cleaned_fs

    cleaned_mac = sanitize_text(mac_path)
    assert "sampleuser" not in cleaned_mac
    assert "<redacted>" in cleaned_mac

    cleaned_linux = sanitize_text(linux_path)
    assert "sampleuser" not in cleaned_linux
    assert "<redacted>" in cleaned_linux

    nested = sanitize_value(
        {
            "path": win_bs,
            "items": [win_fs, ("ok", linux_path)],
            "count": 3,
        },
        extra_redactions=("SecretAlias",),
    )
    assert "sampleuser" not in json.dumps(nested)
    assert nested["count"] == 3
    assert sanitize_text("hello SecretAlias world", extra_redactions=("SecretAlias",)) == "hello <redacted> world"


def test_build_github_issue_url_contains_version_and_template() -> None:
    win_path = "C:" + "\\Users\\sampleuser\\trace"
    url = build_github_issue_url("0.2.0", f"Windows 11 ({win_path})", "Top bottleneck: ocr.read_loot")
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.path.endswith("/issues/new")
    assert qs["template"] == ["bug_report.md"]
    assert "v0.2.0" in qs["title"][0]
    assert "sampleuser" not in qs["body"][0]
    assert "ocr.read_loot" in qs["body"][0]
    assert "Export Bug Report (.zip)" in qs["body"][0]


def test_export_bug_report_zip_contents_sanitization_and_crop_opt_in(tmp_path: Path) -> None:
    win_path = "C:" + "\\Users\\sampleuser\\df.db"
    crop_file = tmp_path / "crop.png"
    crop_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    tracer = SpanTracer()
    with tracer.start_span("ocr.read_loot", category="ocr", attributes={"path": win_path}):
        pass

    monitor = PerfMonitor()
    monitor.sample_tick(12.0, memory_mb=120.5, timestamp=100.0)
    monitor.mark_external_lag(12.0, memory_mb=120.5, timestamp=101.0)

    zip_no_crop = tmp_path / "report_no_crop.zip"
    export_bug_report_zip(
        zip_no_crop,
        app_version="0.2.0",
        settings={"trade_zone": "Outpost Zone", "ignored_secret": "should_not_appear"},
        perf_snapshot=monitor.snapshot(),
        spikes=monitor.spikes(),
        tracer=tracer,
        ocr_debug_lines=[f"loading {win_path}"],
        recent_errors=[f"boom at {win_path}"],
        display_info={"width": 1920, "height": 1080, "device_pixel_ratio": 1.0},
        include_last_crop=False,
        last_crop_path=crop_file,
    )

    with zipfile.ZipFile(zip_no_crop) as zf:
        names = set(zf.namelist())
        assert "README.txt" in names
        assert "environment.json" in names
        assert "performance_summary.json" in names
        assert "slow_traces.json" in names
        assert "chrome_trace.json" in names
        assert "ocr_debug_log.txt" in names
        assert "unhandled_errors.txt" in names
        assert "last_loot_crop.png" not in names

        env = json.loads(zf.read("environment.json").decode("utf-8"))
        assert env["app_version"] == "0.2.0"
        assert env["settings"]["trade_zone"] == "Outpost Zone"
        assert "ignored_secret" not in env["settings"]
        for member in names:
            content = zf.read(member).decode("utf-8", errors="ignore")
            assert "sampleuser" not in content

    zip_with_crop = tmp_path / "report_with_crop.zip"
    export_bug_report_zip(
        zip_with_crop,
        app_version="0.2.0",
        settings={},
        include_last_crop=True,
        last_crop_path=crop_file,
    )
    with zipfile.ZipFile(zip_with_crop) as zf:
        assert "last_loot_crop.png" in zf.namelist()


def test_dashboard_and_app_export_bug_report_and_issue_url(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QFileDialog
    from df_tracker.app import DFTrackerApp

    _ensure_qapp()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: ("", ""))
    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        crop_path = tmp_path / "last_crop.png"
        crop_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        tracker.record_error("sample diagnostic error")
        tracker.dashboard.append_ocr_debug("ocr debug sample line")
        tracker.valuation_engine.add_loot_reading(
            LootReading(kind=LootKind.ITEM, item_name="Medkit", quantity=1),
            timestamp=1000.0,
            crop_path=str(crop_path),
        )

        emitted: list[bool] = []
        tracker.dashboard.export_bug_report_requested.connect(lambda flag: emitted.append(flag))
        tracker.dashboard.bug_report_include_crop_checkbox.setChecked(True)
        tracker.dashboard.perf_bug_report_button.click()
        assert emitted == [True]

        out_zip = tmp_path / "app_report.zip"
        exported = tracker.export_bug_report(include_last_crop=True, path=out_zip)
        assert exported == out_zip
        assert out_zip.exists()
        assert "app_report.zip" in tracker.dashboard.bug_report_status_label.text()
        with zipfile.ZipFile(out_zip) as zf:
            assert "ocr_debug_log.txt" in zf.namelist()
            assert "sample diagnostic error" in zf.read("unhandled_errors.txt").decode("utf-8")

        issue_url = tracker.open_bug_report_issue()
        assert issue_url.startswith("https://github.com/df-companion/df-companion/issues/new?")
    finally:
        tracker.shutdown()


def test_repo_contains_no_hardcoded_user_home_paths() -> None:
    import re

    repo_root = Path(__file__).resolve().parent.parent
    pattern = re.compile(r"(?:[A-Za-z]:\\+" + "Users" + r"\\+|/" + "Users" + r"/)", re.IGNORECASE)
    skip_suffixes = {".png", ".jpg", ".jpeg", ".ico", ".ttf", ".gz", ".pyc", ".zip"}
    skip_rel = {".github/workflows/ci.yml", ".githooks/pre-commit"}
    targets = [
        repo_root / "df_tracker",
        repo_root / "scripts",
        repo_root / "tests",
        repo_root / ".github",
        repo_root / "run.py",
    ]
    hits: list[str] = []
    for target in targets:
        files = [target] if target.is_file() else target.rglob("*")
        for path in files:
            if not path.is_file() or path.suffix.lower() in skip_suffixes:
                continue
            rel = path.relative_to(repo_root).as_posix()
            if rel in skip_rel or "__pycache__" in rel:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append(f"{rel}:{idx}")
    assert hits == [], f"Hardcoded user home path detected: {hits}"


def test_build_bug_report_payload_sanitizes_and_respects_diagnostics_toggle() -> None:
    win_path = "C:" + "\\Users\\sampleuser\\secret.log"
    payload = build_bug_report_payload(
        title=f"Bug in {win_path}",
        description="x" * 5000,
        steps="1. Open game",
        app_version="0.2.0",
        settings={"trade_zone": "Outpost Zone", "hidden_token": "nope"},
        ocr_debug_lines=[f"line {i} {win_path}" for i in range(100)],
        recent_errors=[f"err {win_path}"],
        include_diagnostics=True,
    )
    assert "sampleuser" not in json.dumps(payload)
    assert len(payload["description"]) == 4000
    assert len(payload["ocr_debug_lines"]) == 80
    assert payload["environment"]["settings"] == {"trade_zone": "Outpost Zone"}

    minimal = build_bug_report_payload(
        title="No diag",
        description="Just text",
        app_version="0.2.0",
        include_diagnostics=False,
    )
    assert "environment" not in minimal
    assert "ocr_debug_lines" not in minimal


def test_submit_bug_report_handles_success_rate_limit_and_errors() -> None:
    import io
    import urllib.error

    class _FakeResp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args) -> bool:
            return False

    res_ok = submit_bug_report(
        "https://example.invalid/report",
        {"title": "t", "description": "d"},
        opener=lambda _req, timeout=12.0: _FakeResp(
            201,
            json.dumps(
                {
                    "ok": True,
                    "issue_number": 42,
                    "issue_url": "https://github.com/df-companion/df-companion/issues/42",
                }
            ).encode("utf-8"),
        ),
    )
    assert res_ok.ok is True
    assert res_ok.issue_number == 42
    assert "#42" in res_ok.message

    def _raise_429(_req, timeout=12.0):
        raise urllib.error.HTTPError(
            "https://example.invalid/report", 429, "Too Many Requests", {}, io.BytesIO(b"")
        )

    res_429 = submit_bug_report(
        "https://example.invalid/report",
        {"title": "t", "description": "d"},
        opener=_raise_429,
    )
    assert res_429.ok is False
    assert res_429.status_code == 429
    assert "Rate limit" in res_429.message

    def _raise_net(_req, timeout=12.0):
        raise urllib.error.URLError("offline")

    res_net = submit_bug_report(
        "https://example.invalid/report",
        {"title": "t", "description": "d"},
        opener=_raise_net,
    )
    assert res_net.ok is False
    assert res_net.status_code == 0

    res_bad_url = submit_bug_report("ftp://example.invalid/report", {})
    assert res_bad_url.ok is False


def test_bug_report_dialog_validation_and_app_save_as_and_submit(
    tmp_path: Path, monkeypatch
) -> None:
    from PySide6.QtWidgets import QFileDialog
    from df_tracker.app import DFTrackerApp
    from df_tracker.ui.dashboard import BugReportDialog

    _ensure_qapp()
    dlg = BugReportDialog()
    emitted: list[tuple[str, str, str, bool]] = []
    dlg.submit_requested.connect(lambda t, d, s, i: emitted.append((t, d, s, i)))
    dlg.send_button.click()
    assert emitted == []
    assert "summary" in dlg.status_label.text().lower()

    dlg.title_input.setText("Crash on snip")
    dlg.description_input.setPlainText("Window closed immediately")
    dlg.steps_input.setPlainText("Open Calibrate")
    dlg.send_button.click()
    assert emitted == [("Crash on snip", "Window closed immediately", "Open Calibrate", True)]
    assert dlg.send_button.isEnabled() is False
    dlg.show_submission_result(True, "Report sent as Issue #7.")
    assert dlg.cancel_button.text() == "Close"
    dlg.close()

    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: ("", ""))
        assert tracker._prompt_export_bug_report(False) is None

        chosen_zip = tmp_path / "chosen_report.zip"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_a, **_k: (str(chosen_zip), "Zip Archives (*.zip)"),
        )
        saved = tracker._prompt_export_bug_report(False)
        assert saved == chosen_zip
        assert chosen_zip.exists()

        class _OkResp:
            status = 201

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "ok": True,
                        "issue_number": 9,
                        "issue_url": "https://github.com/df-companion/df-companion/issues/9",
                    }
                ).encode("utf-8")

            def __enter__(self) -> _OkResp:
                return self

            def __exit__(self, *_args) -> bool:
                return False

        res = tracker.submit_in_app_bug_report(
            "OCR miss",
            "Could not read item",
            opener=lambda _req, timeout=20.0: _OkResp(),
        )
        assert res.ok is True
        assert res.issue_number == 9
        assert "#9" in tracker.dashboard.bug_report_status_label.text()
    finally:
        tracker.shutdown()


def test_bug_report_zip_bytes_and_attachment_payload_round_trip(tmp_path: Path) -> None:
    import base64
    import io
    from df_tracker.core.diagnostics import (
        MAX_ATTACHMENT_ZIP_BYTES,
        build_bug_report_zip_bytes,
    )

    crop = tmp_path / "crop.png"
    crop.write_bytes(b"PNGDATA")
    win_path = "C:" + "\\Users\\sampleuser\\loot.png"
    raw_zip = build_bug_report_zip_bytes(
        app_version="0.2.0",
        settings={"trade_zone": "Outpost Zone", "api_key": "secret"},
        ocr_debug_lines=[f"scanned {win_path}"],
        include_last_crop=True,
        last_crop_path=crop,
    )
    assert raw_zip.startswith(b"PK\x03\x04")
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        names = set(zf.namelist())
        assert "environment.json" in names
        assert "last_loot_crop.png" in names
        assert "sampleuser" not in zf.read("ocr_debug_log.txt").decode("utf-8")

    payload = build_bug_report_payload(
        title="With zip",
        description="See attachment",
        app_version="0.2.0",
        attachment_zip_bytes=raw_zip,
        attachment_filename="report_123.zip",
    )
    assert payload["attachment_filename"] == "report_123.zip"
    assert base64.b64decode(payload["attachment_zip_base64"]) == raw_zip

    oversized = build_bug_report_payload(
        title="Too big",
        description="Oversized zip",
        app_version="0.2.0",
        attachment_zip_bytes=b"x" * (MAX_ATTACHMENT_ZIP_BYTES + 1),
        attachment_filename="huge.zip",
    )
    assert "attachment_zip_base64" not in oversized


def test_submit_bug_report_parses_attachment_url_and_app_attaches_zip(
    tmp_path: Path,
) -> None:
    import base64
    from df_tracker.app import DFTrackerApp
    from df_tracker.ui.dashboard import BugReportDialog

    _ensure_qapp()
    dlg = BugReportDialog()
    assert dlg.include_last_crop_checkbox.isChecked() is False
    assert dlg.include_last_crop_checkbox.isEnabled() is True
    dlg.include_diag_checkbox.setChecked(False)
    assert dlg.include_last_crop_checkbox.isEnabled() is False
    dlg.close()

    captured_body: list[dict] = []

    class _AttachResp:
        status = 201

        def read(self) -> bytes:
            return json.dumps(
                {
                    "ok": True,
                    "issue_number": 55,
                    "issue_url": "https://github.com/df-companion/df-companion/issues/55",
                    "attachment_url": "https://df-companion-reports.1005904.workers.dev/files/abc123.zip",
                }
            ).encode("utf-8")

        def __enter__(self) -> _AttachResp:
            return self

        def __exit__(self, *_args) -> bool:
            return False

    def _opener(req, timeout=20.0):
        captured_body.append(json.loads(req.data.decode("utf-8")))
        return _AttachResp()

    tracker = DFTrackerApp(
        db_path=":memory:",
        enable_network=False,
        auto_start_worker=False,
        enable_tray=False,
        async_audio=False,
    )
    try:
        res = tracker.submit_in_app_bug_report(
            "Attachment test",
            "Verify zip attached",
            include_diagnostics=True,
            opener=_opener,
        )
        assert res.ok is True
        assert res.attachment_url.endswith("/files/abc123.zip")
        sent = captured_body[-1]
        assert "attachment_zip_base64" in sent
        assert base64.b64decode(sent["attachment_zip_base64"]).startswith(b"PK\x03\x04")
    finally:
        tracker.shutdown()
