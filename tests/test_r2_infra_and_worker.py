from __future__ import annotations

import gzip
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKER_PATH = REPO_ROOT / "workers" / "bug-report-relay" / "src" / "index.js"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_price_snapshot import (
    _downsample_points,
    append_history_snapshot,
    load_existing_history,
    load_existing_snapshot,
    write_gzip_json,
)


@pytest.mark.parametrize("payload", [b"[]", b"null", b'"str"'])
def test_load_existing_snapshot_non_dict_json_returns_default(tmp_path: Path, payload: bytes) -> None:
    target = tmp_path / "snap.json"
    target.write_bytes(payload)
    assert load_existing_snapshot(target) == {"items": {}, "category_ts": {}}


@pytest.mark.parametrize("payload", [b"[]", b"null", b'"str"'])
def test_load_existing_history_non_dict_json_returns_default(tmp_path: Path, payload: bytes) -> None:
    target = tmp_path / "hist.json"
    target.write_bytes(payload)
    assert load_existing_history(target) == {"trade_zone": "Outpost Zone", "items": {}}


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"\x1f\x8b\x00\x00corrupt",
        gzip.compress(b'{"items": {"AA-12": {"min": 1}}}')[:-4],
        b'{"items": {',
        b"\xff\xfe\x80\x81",
    ],
)
def test_load_existing_snapshot_recovers_from_corrupt_bytes(tmp_path: Path, raw_bytes: bytes) -> None:
    target = tmp_path / "corrupt.json.gz"
    target.write_bytes(raw_bytes)
    assert load_existing_snapshot(target) == {"items": {}, "category_ts": {}}


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"\x1f\x8b\x00\x00corrupt",
        gzip.compress(b'{"items": {"AA-12": [[1, 2, 3, 4]]}}')[:-4],
        b'{"items": {',
        b"\xff\xfe\x80\x81",
    ],
)
def test_load_existing_history_recovers_from_corrupt_bytes(tmp_path: Path, raw_bytes: bytes) -> None:
    target = tmp_path / "corrupt_hist.json.gz"
    target.write_bytes(raw_bytes)
    assert load_existing_history(target) == {"trade_zone": "Outpost Zone", "items": {}}


def test_downsample_points_handles_unsorted_duplicate_and_negative_timestamps() -> None:
    now = 1_700_000_000.0
    points = [
        [int(now - 100), 10, 12, 1],
        [int(now - 300), 20, 22, 2],
        [int(now - 300), 25, 27, 3],
        [-1000, 99, 99, 1],
        [int(now - 10 * 86400 + 100), 30, 30, 1],
        [int(now - 10 * 86400 + 200), 35, 35, 2],
    ]
    result = _downsample_points(
        points,
        now=now,
        retention_days=90,
        downsample_after_days=7,
        downsample_bucket_seconds=21600,
    )
    timestamps = [p[0] for p in result]
    assert timestamps == sorted(timestamps)
    assert all(ts >= 0 for ts in timestamps)
    assert result[0][1] == 35
    assert timestamps[-2:] == [int(now - 300), int(now - 100)]


def test_append_history_snapshot_skips_nan_entry_ts() -> None:
    now = 1_700_000_000.0
    history = {"trade_zone": "Outpost Zone", "items": {}}
    updated = append_history_snapshot(
        history,
        {
            "NanItem": {"min": 100, "avg": 100, "count": 1, "ts": float("nan")},
            "GoodItem": {"min": 200, "avg": 200, "count": 1, "ts": now},
        },
        trade_zone="Outpost Zone",
        now=now,
    )
    assert "NanItem" not in updated["items"]
    assert "GoodItem" in updated["items"]


def test_downsample_points_handles_nan_timestamp() -> None:
    now = 1_700_000_000.0
    result = _downsample_points(
        [[math.nan, 100, 100, 1], [int(now - 10), 200, 200, 1]],
        now=now,
        retention_days=90,
        downsample_after_days=7,
        downsample_bucket_seconds=21600,
    )
    assert len(result) == 1
    assert result[0][1] == 200


def test_append_history_snapshot_survives_nan_in_existing_history() -> None:
    now = 1_700_000_000.0
    history = {"trade_zone": "Outpost Zone", "items": {"AA-12": [[math.nan, 100, 100, 1]]}}
    updated = append_history_snapshot(
        history,
        {"AA-12": {"min": 200, "avg": 200, "count": 1, "ts": now}},
        trade_zone="Outpost Zone",
        now=now,
    )
    assert "AA-12" in updated["items"]


def test_write_gzip_json_atomic_on_serialization_and_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "snap.json.gz"
    write_gzip_json(target, {"ok": True})
    original_bytes = target.read_bytes()

    with pytest.raises(TypeError):
        write_gzip_json(target, {"bad": {1, 2, 3}})
    assert target.read_bytes() == original_bytes
    assert list(tmp_path.glob("*.tmp")) == []

    def fail_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        write_gzip_json(target, {"ok": False})
    assert target.read_bytes() == original_bytes
    assert list(tmp_path.glob("*.tmp")) == []


def _run_worker_harness(tmp_path: Path, script_body: str) -> dict:
    worker_url = WORKER_PATH.resolve().as_uri()
    harness = tmp_path / "worker_harness.mjs"
    preamble = f"""
import worker from {json.dumps(worker_url)};

function makeCache() {{
  const store = new Map();
  return {{
    async match(req) {{
      const hit = store.get(req.url);
      return hit ? hit.clone() : undefined;
    }},
    async put(req, resp) {{
      store.set(req.url, resp.clone());
    }},
  }};
}}

function makeBucket(opts = {{}}) {{
  const objects = new Map();
  const deleted = [];
  const putKeys = [];
  return {{
    objects,
    deleted,
    putKeys,
    async get(key) {{
      const val = objects.get(key);
      if (!val) return null;
      return {{ body: val }};
    }},
    async put(key, data) {{
      if (opts.failPut) throw new Error("r2 put failed");
      putKeys.push(key);
      objects.set(key, data);
    }},
    async delete(key) {{
      deleted.push(key);
      objects.delete(key);
    }},
  }};
}}

function resetGlobals() {{
  globalThis.caches = {{ default: makeCache() }};
}}

function baseEnv(bucket) {{
  return {{
    REPORTS_BUCKET: bucket,
    GITHUB_OWNER: "test-owner",
    GITHUB_REPO: "test-repo",
    GITHUB_BOT_TOKEN: "test-token",
  }};
}}

function makeReportRequest(body, ip = "198.51.100.1", extraHeaders = {{}}) {{
  const payload = typeof body === "string" ? body : JSON.stringify(body);
  return new Request("https://relay.example.com/report", {{
    method: "POST",
    headers: {{
      "Content-Type": "application/json",
      "CF-Connecting-IP": ip,
      ...extraHeaders,
    }},
    body: payload,
  }});
}}

function validZipBase64(extraBytes = 10) {{
  const arr = new Uint8Array(4 + extraBytes);
  arr[0] = 0x50;
  arr[1] = 0x4b;
  arr[2] = 0x03;
  arr[3] = 0x04;
  return Buffer.from(arr).toString("base64");
}}

resetGlobals();
"""
    harness.write_text(preamble + "\n" + script_body + "\n", encoding="utf-8")
    proc = subprocess.run(
        ["node", str(harness)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=True,
    )
    return json.loads(proc.stdout)


def test_worker_routes_and_path_traversal(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
const validKey = "a".repeat(32) + ".zip";
const zipBytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2]);
bucket.objects.set(`reports/${validKey}`, zipBytes);
const env = baseEnv(bucket);

const health = await worker.fetch(new Request("https://relay.example.com/health"), env);
const notFound = await worker.fetch(new Request("https://relay.example.com/unknown"), env);
const wrongMethod = await worker.fetch(new Request("https://relay.example.com/report"), env);
const fileOk = await worker.fetch(new Request(`https://relay.example.com/files/${validKey}`), env);
const fileBytes = Array.from(new Uint8Array(await fileOk.arrayBuffer()));
const traversal = await worker.fetch(new Request("https://relay.example.com/files/../traversal.zip"), env);
const encodedTraversal = await worker.fetch(new Request("https://relay.example.com/files/..%2ftraversal.zip"), env);

console.log(JSON.stringify({
  healthStatus: health.status,
  healthBody: await health.json(),
  notFoundStatus: notFound.status,
  wrongMethodStatus: wrongMethod.status,
  fileStatus: fileOk.status,
  fileContentType: fileOk.headers.get("Content-Type"),
  fileNoSniff: fileOk.headers.get("X-Content-Type-Options"),
  fileBytes,
  traversalStatus: traversal.status,
  encodedTraversalStatus: encodedTraversal.status,
}));
""",
    )
    assert result["healthStatus"] == 200
    assert result["healthBody"] == {"ok": True}
    assert result["notFoundStatus"] == 404
    assert result["wrongMethodStatus"] == 404
    assert result["fileStatus"] == 200
    assert result["fileContentType"] == "application/zip"
    assert result["fileNoSniff"] == "nosniff"
    assert result["fileBytes"] == [0x50, 0x4B, 0x03, 0x04, 1, 2]
    assert result["traversalStatus"] == 404
    assert result["encodedTraversalStatus"] == 404


def test_worker_validation_rate_limit_and_payload_limits(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
const env = baseEnv(bucket);
globalThis.fetch = async () => new Response(JSON.stringify({ number: 1, html_url: "https://example.com/1" }), { status: 201 });

const invalidJson = await worker.fetch(makeReportRequest("{bad json"), env);
const arrayJson = await worker.fetch(makeReportRequest("[1, 2, 3]"), env);
const missingTitle = await worker.fetch(makeReportRequest({ description: "only desc" }), env);
const missingDesc = await worker.fetch(makeReportRequest({ title: "only title" }), env);

const ok1 = await worker.fetch(makeReportRequest({ title: "b1", description: "d1" }), env);
const ok2 = await worker.fetch(makeReportRequest({ title: "b2", description: "d2" }), env);
const ok3 = await worker.fetch(makeReportRequest({ title: "b3", description: "d3" }), env);
const limited = await worker.fetch(makeReportRequest({ title: "b4", description: "d4" }), env);

const multiByteStr = "\\u00e9".repeat(1600000);
const tooBigUtf8 = await worker.fetch(
  makeReportRequest(JSON.stringify({ title: "big", description: multiByteStr }), "198.51.100.2"),
  env
);

let nested = { leaf: "ok" };
for (let i = 0; i < 30; i += 1) {
  nested = { child: nested };
}
const deepRes = await worker.fetch(
  makeReportRequest({ title: "deep", description: "desc", performance: nested }, "198.51.100.3"),
  env
);

console.log(JSON.stringify({
  invalidJson: invalidJson.status,
  arrayJson: arrayJson.status,
  missingTitle: missingTitle.status,
  missingDesc: missingDesc.status,
  okStatuses: [ok1.status, ok2.status, ok3.status],
  limited: limited.status,
  tooBigUtf8: tooBigUtf8.status,
  deepRes: deepRes.status,
}));
""",
    )
    assert result["invalidJson"] == 400
    assert result["arrayJson"] == 400
    assert result["missingTitle"] == 400
    assert result["missingDesc"] == 400
    assert result["okStatuses"] == [201, 201, 201]
    assert result["limited"] == 429
    assert result["tooBigUtf8"] == 413
    assert result["deepRes"] == 201


def test_worker_markdown_sanitization(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
const env = baseEnv(bucket);
let captured = null;
globalThis.fetch = async (_url, init) => {
  captured = JSON.parse(init.body);
  return new Response(JSON.stringify({ number: 7, html_url: "https://example.com/7" }), { status: 201 });
};

const resp = await worker.fetch(
  makeReportRequest({
    title: "Crash\\n```\\nInjected`title",
    app_version: "0.3.2`\\n## Fake",
    description: "normal desc",
    performance: { note: "```breakout```" },
    ocr_debug_lines: ["line1", "```injected```", "line2"],
    recent_errors: ["err ```boom```"],
  }),
  env
);

console.log(JSON.stringify({
  status: resp.status,
  title: captured.title,
  body: captured.body,
}));
""",
    )
    assert result["status"] == 201
    assert "\n" not in result["title"]
    assert "`" not in result["title"]
    body = result["body"]
    assert "```breakout```" not in body
    assert "```injected```" not in body
    assert "```boom```" not in body
    assert "`\u200b``breakout`\u200b``" in body
    assert "`\u200b``injected`\u200b``" in body
    assert "`\u200b``boom`\u200b``" in body


def test_worker_display_fields_sanitize_markdown_injection(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
const env = baseEnv(bucket);
let captured = null;
globalThis.fetch = async (_url, init) => {
  captured = JSON.parse(init.body);
  return new Response(JSON.stringify({ number: 8, html_url: "https://example.com/8" }), { status: 201 });
};

await worker.fetch(
  makeReportRequest({
    title: "display test",
    description: "desc",
    environment: {
      display: {
        width: "1920`\\n## Injected",
        height: 1080,
        device_pixel_ratio: 1,
      },
    },
  }),
  env
);

console.log(JSON.stringify({ body: captured.body }));
""",
    )
    assert "## Injected" not in result["body"]


def test_worker_attachment_validation_and_error_cleanup(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
const env = baseEnv(bucket);
globalThis.fetch = async () => new Response(JSON.stringify({ number: 1, html_url: "https://example.com/1" }), { status: 201 });

const badB64 = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: "%%%not-b64%%%" }, "198.51.100.10"),
  env
);
const notZip = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: Buffer.from("not a zip archive").toString("base64") }, "198.51.100.11"),
  env
);
const tooBigZip = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: validZipBase64(2 * 1024 * 1024 + 10) }, "198.51.100.12"),
  env
);

const failBucket = makeBucket({ failPut: true });
const putFail = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: validZipBase64(16) }, "198.51.100.13"),
  baseEnv(failBucket)
);

const gh500Bucket = makeBucket();
globalThis.fetch = async () => new Response("server error", { status: 500 });
const gh500 = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: validZipBase64(16) }, "198.51.100.14"),
  baseEnv(gh500Bucket)
);

const ghNetBucket = makeBucket();
globalThis.fetch = async () => { throw new Error("network down"); };
const ghNet = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: validZipBase64(16) }, "198.51.100.15"),
  baseEnv(ghNetBucket)
);

console.log(JSON.stringify({
  badB64: badB64.status,
  notZip: notZip.status,
  tooBigZip: tooBigZip.status,
  putFail: putFail.status,
  gh500: gh500.status,
  gh500PutCount: gh500Bucket.putKeys.length,
  gh500Deleted: gh500Bucket.deleted,
  gh500Remaining: gh500Bucket.objects.size,
  ghNet: ghNet.status,
  ghNetPutCount: ghNetBucket.putKeys.length,
  ghNetDeleted: ghNetBucket.deleted,
  ghNetRemaining: ghNetBucket.objects.size,
}));
""",
    )
    assert result["badB64"] == 400
    assert result["notZip"] == 400
    assert result["tooBigZip"] == 413
    assert result["putFail"] == 502
    assert result["gh500"] == 502
    assert result["gh500PutCount"] == 1
    assert len(result["gh500Deleted"]) == 1
    assert result["gh500Remaining"] == 0
    assert result["ghNet"] == 502
    assert result["ghNetPutCount"] == 1
    assert len(result["ghNetDeleted"]) == 1
    assert result["ghNetRemaining"] == 0


def test_worker_cleans_up_r2_on_invalid_github_json_response(tmp_path: Path) -> None:
    result = _run_worker_harness(
        tmp_path,
        """
const bucket = makeBucket();
globalThis.fetch = async () => new Response("<html>not json</html>", { status: 201 });
const resp = await worker.fetch(
  makeReportRequest({ title: "t", description: "d", attachment_zip_base64: validZipBase64(16) }, "198.51.100.20"),
  baseEnv(bucket)
);
console.log(JSON.stringify({
  status: resp.status,
  remaining: bucket.objects.size,
  deleted: bucket.deleted,
}));
""",
    )
    assert result["status"] == 502
    assert result["remaining"] == 0
    assert len(result["deleted"]) == 1
