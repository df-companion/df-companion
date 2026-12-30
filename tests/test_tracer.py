from __future__ import annotations

import json
import time

import pytest

from df_tracker.core.tracer import SpanTracer


def test_span_tracer_tracks_hierarchy_errors_and_exports_chrome_and_otel(tmp_path) -> None:
    tracer = SpanTracer(max_spans=50)
    assert tracer.latest_trace_spans() == []
    assert "No trace spans" in tracer.bottleneck_summary()

    with tracer.start_span("capture.poll_once", category="capture", attributes={"mode": "ic"}):
        with tracer.start_span("ocr.read_loot", category="ocr"):
            time.sleep(0.005)
        with pytest.raises(RuntimeError):
            with tracer.start_span("ocr.bad", category="ocr"):
                raise RuntimeError("boom")

    spans = tracer.latest_trace_spans()
    assert len(spans) == 3
    by_name = {s.name: s for s in spans}
    parent = by_name["capture.poll_once"]
    child_ok = by_name["ocr.read_loot"]
    child_err = by_name["ocr.bad"]
    assert child_ok.trace_id == parent.trace_id
    assert child_ok.parent_span_id == parent.span_id
    assert child_ok.status == "OK"
    assert child_err.status == "ERROR"
    assert child_err.attributes["error.type"] == "RuntimeError"
    assert "Top bottleneck:" in tracer.bottleneck_summary()

    chrome_path = tracer.export_chrome_trace_json(tmp_path / "trace_chrome.json")
    chrome_data = json.loads(chrome_path.read_text(encoding="utf-8"))
    assert len(chrome_data["traceEvents"]) == 3
    assert all(ev["ph"] == "X" for ev in chrome_data["traceEvents"])

    otel_path = tracer.export_otel_json(tmp_path / "trace_otel.json")
    otel_data = json.loads(otel_path.read_text(encoding="utf-8"))
    otel_spans = otel_data["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(otel_spans) == 3

    tracer.clear()
    assert tracer.recent_spans() == []


def test_span_tracer_persists_and_reloads_slowest_traces(tmp_path) -> None:
    tracer = SpanTracer()
    with tracer.start_span("fast.trace", category="ui"):
        pass
    with tracer.start_span("slow.trace", category="ocr"):
        time.sleep(0.015)

    out = tmp_path / "slow.json"
    tracer.save_slowest_traces_json(out, max_traces=1)
    assert out.exists()

    reloaded = SpanTracer()
    assert reloaded.load_spans_json(tmp_path / "missing.json") == 0
    bad = tmp_path / "bad.json"
    bad.write_text("{corrupt", encoding="utf-8")
    assert reloaded.load_spans_json(bad) == 0

    count = reloaded.load_spans_json(out)
    assert count == 1
    assert reloaded.recent_spans()[0].name == "slow.trace"
