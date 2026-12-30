from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Iterator, Optional
import uuid


@dataclass(frozen=True, slots=True)
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    name: str
    category: str
    start_ns: int
    end_ns: int
    duration_ms: float
    thread_name: str
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "OK"


class SpanTracer:
    """Zero-dependency OpenTelemetry-compatible hierarchical span tracer."""

    def __init__(self, *, max_spans: int = 2000) -> None:
        self._lock = threading.Lock()
        self._local = threading.local()
        self._spans: deque[SpanRecord] = deque(maxlen=max(10, int(max_spans)))

    def _get_stack(self) -> list[tuple[str, str]]:
        stack = getattr(self._local, "stack", None)
        if stack is None:
            stack = []
            self._local.stack = stack
        return stack

    @contextmanager
    def start_span(
        self,
        name: str,
        *,
        category: str = "app",
        attributes: Optional[dict[str, Any]] = None,
    ) -> Iterator[dict[str, Any]]:
        stack = self._get_stack()
        if stack:
            trace_id, parent_span_id = stack[-1]
        else:
            trace_id = uuid.uuid4().hex
            parent_span_id = None
        span_id = uuid.uuid4().hex[:16]
        attrs: dict[str, Any] = dict(attributes) if attributes else {}
        start_ns = time.time_ns()
        t0 = time.perf_counter_ns()
        status = "OK"
        stack.append((trace_id, span_id))
        try:
            yield attrs
        except BaseException as exc:
            status = "ERROR"
            attrs.setdefault("error.type", type(exc).__name__)
            attrs.setdefault("error.message", str(exc))
            raise
        finally:
            stack.pop()
            elapsed_ns = max(0, time.perf_counter_ns() - t0)
            end_ns = start_ns + elapsed_ns
            record = SpanRecord(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                name=str(name),
                category=str(category),
                start_ns=start_ns,
                end_ns=end_ns,
                duration_ms=round(elapsed_ns / 1_000_000.0, 3),
                thread_name=threading.current_thread().name,
                attributes=attrs,
                status=status,
            )
            with self._lock:
                self._spans.append(record)

    def recent_spans(self, limit: int = 300) -> list[SpanRecord]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._spans)[-limit:]

    def latest_trace_spans(self) -> list[SpanRecord]:
        with self._lock:
            if not self._spans:
                return []
            target_trace = self._spans[-1].trace_id
            return [span for span in self._spans if span.trace_id == target_trace]

    def bottleneck_summary(self, limit: int = 120) -> str:
        spans = self.recent_spans(limit)
        if not spans:
            return "No trace spans recorded yet."
        totals: dict[str, list[float]] = {}
        for span in spans:
            bucket = totals.setdefault(span.name, [0.0, 0.0])
            bucket[0] += span.duration_ms
            bucket[1] += 1.0
        top_name, (top_total, top_count) = max(totals.items(), key=lambda kv: kv[1][0])
        avg_ms = top_total / max(1.0, top_count)
        return (
            f"Top bottleneck: {top_name} "
            f"({top_total:.0f} ms total · {avg_ms:.1f} ms avg · {int(top_count)} calls)"
        )

    def clear(self) -> None:
        with self._lock:
            self._spans.clear()

    def to_chrome_trace_dict(self, *, limit: int = 2000) -> dict[str, Any]:
        spans = self.recent_spans(limit)
        pid = os.getpid()
        events: list[dict[str, Any]] = []
        for span in spans:
            args = dict(span.attributes)
            args["trace_id"] = span.trace_id
            args["span_id"] = span.span_id
            if span.parent_span_id is not None:
                args["parent_span_id"] = span.parent_span_id
            args["status"] = span.status
            events.append(
                {
                    "name": span.name,
                    "cat": span.category,
                    "ph": "X",
                    "ts": round(span.start_ns / 1_000.0, 3),
                    "dur": round(span.duration_ms * 1_000.0, 3),
                    "pid": pid,
                    "tid": span.thread_name,
                    "args": args,
                }
            )
        return {"traceEvents": events, "displayTimeUnit": "ms"}

    def export_chrome_trace_json(self, path: str | Path, *, limit: int = 2000) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(self.to_chrome_trace_dict(limit=limit), indent=2),
            encoding="utf-8",
        )
        return out

    def to_otel_dict(self, *, limit: int = 2000) -> dict[str, Any]:
        spans = self.recent_spans(limit)
        otel_spans = [
            {
                "traceId": span.trace_id,
                "spanId": span.span_id,
                "parentSpanId": span.parent_span_id or "",
                "name": span.name,
                "startTimeUnixNano": str(span.start_ns),
                "endTimeUnixNano": str(span.end_ns),
                "attributes": [
                    {"key": k, "value": {"stringValue": str(v)}}
                    for k, v in span.attributes.items()
                ],
                "status": {"code": 1 if span.status == "OK" else 2},
            }
            for span in spans
        ]
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": "df-companion"},
                            }
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "df_tracker.core.tracer"},
                            "spans": otel_spans,
                        }
                    ],
                }
            ]
        }

    def export_otel_json(self, path: str | Path, *, limit: int = 2000) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(self.to_otel_dict(limit=limit), indent=2),
            encoding="utf-8",
        )
        return out

    def slowest_trace_spans(self, max_traces: int = 10) -> list[SpanRecord]:
        with self._lock:
            if not self._spans or max_traces <= 0:
                return []
            groups: dict[str, list[SpanRecord]] = {}
            for span in self._spans:
                groups.setdefault(span.trace_id, []).append(span)
            ranked = sorted(
                groups.values(),
                key=lambda items: max(s.end_ns for s in items) - min(s.start_ns for s in items),
                reverse=True,
            )
            chosen: list[SpanRecord] = []
            for items in ranked[:max_traces]:
                chosen.extend(items)
            chosen.sort(key=lambda s: s.start_ns)
            return chosen

    def save_slowest_traces_json(
        self, path: str | Path, *, max_traces: int = 10
    ) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        spans = self.slowest_trace_spans(max_traces=max_traces)
        payload = {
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
                for s in spans
            ]
        }
        out.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        return out

    def load_spans_json(self, path: str | Path) -> int:
        src = Path(path)
        if not src.exists():
            return 0
        try:
            payload = json.loads(src.read_text(encoding="utf-8"))
            raw_spans = payload.get("spans", []) if isinstance(payload, dict) else []
            loaded: list[SpanRecord] = []
            for item in raw_spans:
                if not isinstance(item, dict):
                    continue
                loaded.append(
                    SpanRecord(
                        trace_id=str(item["trace_id"]),
                        span_id=str(item["span_id"]),
                        parent_span_id=item.get("parent_span_id"),
                        name=str(item["name"]),
                        category=str(item.get("category", "app")),
                        start_ns=int(item["start_ns"]),
                        end_ns=int(item["end_ns"]),
                        duration_ms=float(item["duration_ms"]),
                        thread_name=str(item.get("thread_name", "main")),
                        attributes=dict(item.get("attributes") or {}),
                        status=str(item.get("status", "OK")),
                    )
                )
        except Exception:
            return 0
        if loaded:
            with self._lock:
                self._spans.extend(loaded)
        return len(loaded)
