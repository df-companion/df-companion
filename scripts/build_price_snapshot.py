from __future__ import annotations

import argparse
import gzip
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Mapping
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from df_tracker.data.item_catalog import normalize_item_key  # noqa: E402
from df_tracker.data.market_client import (  # noqa: E402
    DFProfilerMarketClient,
    MIN_INTER_REQUEST_SECONDS,
    _dfprofiler_search_term,
)


def load_existing_snapshot(path: Path) -> dict:
    if not path.exists():
        return {"items": {}, "category_ts": {}}
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
        return {"items": {}, "category_ts": {}}
    if not isinstance(data, dict):
        return {"items": {}, "category_ts": {}}
    data.setdefault("items", {})
    data.setdefault("category_ts", {})
    return data


ALWAYS_POLL_CATEGORIES: tuple[str, ...] = (
    "implants",
    "clothing_basic",
    "clothing_coat",
    "clothing_headwear",
)
HIGH_VOLATILITY_CATEGORIES: frozenset[str] = frozenset(
    {
        "ammo_grenade",
        "ammo_handgun",
        "ammo_rifle",
        "ammo_shotgun",
        "backpack",
        "barricading",
        "food",
        "implants",
        "medical",
        "misc",
    }
)
HIGH_VOLATILITY_INTERVAL_SECONDS: float = 1800.0  # 30 min target refresh
LOW_VOLATILITY_INTERVAL_SECONDS: float = 21600.0  # 6 hr target refresh (weps/armour/headwear)


def _category_refresh_interval(category: str) -> float:
    return (
        HIGH_VOLATILITY_INTERVAL_SECONDS
        if category in HIGH_VOLATILITY_CATEGORIES
        else LOW_VOLATILITY_INTERVAL_SECONDS
    )


def _prioritize_categories(
    categories: list[str],
    category_ts: dict[str, float],
    *,
    now: float,
) -> list[str]:
    def _sort_key(cat: str) -> tuple[float, float, str]:
        last_ts = float(category_ts.get(cat, 0.0))
        if last_ts <= 0.0:
            return (float("-inf"), 0.0, cat)
        staleness_ratio = max(0.0, now - last_ts) / _category_refresh_interval(cat)
        return (-staleness_ratio, last_ts, cat)

    return sorted(categories, key=_sort_key)


def _build_catalog_lookup(catalog_items: list[dict]) -> tuple[dict[str, str], list[str]]:
    name_map: dict[str, str] = {}
    categories: set[str] = set(ALWAYS_POLL_CATEGORIES)
    for entry in catalog_items:
        cat = str(entry.get("category") or "").strip()
        if cat:
            categories.add(cat)
        if entry.get("non_transferable", False):
            continue
        name = str(entry.get("name") or "").strip()
        if name:
            norm = normalize_item_key(name)
            if norm:
                name_map[norm] = name
            alt_norm = normalize_item_key(_dfprofiler_search_term(name))
            if alt_norm:
                name_map[alt_norm] = name
    return name_map, sorted(categories)


def load_existing_history(path: Path) -> dict:
    if not path.exists():
        return {"trade_zone": "Outpost Zone", "items": {}}
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, json.JSONDecodeError):
        return {"trade_zone": "Outpost Zone", "items": {}}
    if not isinstance(data, dict):
        return {"trade_zone": "Outpost Zone", "items": {}}
    data.setdefault("trade_zone", "Outpost Zone")
    data.setdefault("items", {})
    return data


def _downsample_points(
    points: list[list[int]],
    *,
    now: float,
    retention_days: int,
    downsample_after_days: int,
    downsample_bucket_seconds: int,
) -> list[list[int]]:
    cutoff = int(now - retention_days * 86400)
    ds_cutoff = int(now - downsample_after_days * 86400)
    bucket_size = max(1, int(downsample_bucket_seconds))

    recent: list[list[int]] = []
    buckets: dict[int, list[int]] = {}
    for pt in points:
        try:
            raw_ts = float(pt[0])
            if not math.isfinite(raw_ts):
                continue
            ts = int(raw_ts)
        except (TypeError, ValueError, OverflowError, IndexError):
            continue
        if ts < cutoff:
            continue
        if ts >= ds_cutoff:
            recent.append(pt)
        else:
            b = ts // bucket_size
            prev = buckets.get(b)
            if prev is None or ts >= int(prev[0]):
                buckets[b] = pt

    merged = sorted(buckets.values(), key=lambda p: int(p[0])) + sorted(
        recent, key=lambda p: int(p[0])
    )
    return merged


def append_history_snapshot(
    history: dict,
    items_map: Mapping[str, Mapping],
    *,
    trade_zone: str,
    now: float,
    retention_days: int = 90,
    min_step_seconds: float = 1800.0,
    downsample_after_days: int = 7,
    downsample_bucket_seconds: int = 21600,
) -> dict:
    hist_items: dict[str, list[list[int]]] = {}
    for k, v in dict(history.get("items") or {}).items():
        if not isinstance(v, list):
            continue
        clean_pts: list[list[int]] = []
        for pt in v:
            if not (isinstance(pt, list) and len(pt) >= 2):
                continue
            try:
                raw_ts = float(pt[0])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(raw_ts):
                continue
            clean_pts.append(list(pt))
        hist_items[str(k)] = clean_pts

    for item_name, entry in items_map.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            min_price = int(entry.get("min") or entry.get("market_price") or 0)
            avg_price = int(entry.get("avg") or min_price)
            count = int(entry.get("count") or 0)
            ts = int(round(float(entry.get("ts") or now)))
        except (TypeError, ValueError):
            continue
        if min_price <= 0:
            continue
        name = str(item_name).strip()
        if not name:
            continue

        series = hist_items.setdefault(name, [])
        if series:
            last = series[-1]
            last_ts = int(last[0])
            last_min = int(last[1])
            last_avg = int(last[2]) if len(last) > 2 else last_min
            if ts == last_ts:
                continue
            if ts > last_ts and (ts - last_ts) < min_step_seconds and last_min == min_price and last_avg == avg_price:
                continue
        series.append([ts, min_price, avg_price, count])

    for name in list(hist_items.keys()):
        pruned = _downsample_points(
            hist_items[name],
            now=now,
            retention_days=retention_days,
            downsample_after_days=downsample_after_days,
            downsample_bucket_seconds=downsample_bucket_seconds,
        )
        if pruned:
            hist_items[name] = pruned
        else:
            del hist_items[name]

    return {
        "updated_at": round(float(now), 1),
        "trade_zone": trade_zone,
        "items": hist_items,
    }


def write_gzip_json(path: Path, payload: Mapping) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(encoded, compresslevel=9)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(compressed)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return len(compressed)


def backfill_history_from_git(
    repo_root: Path,
    git_ref: str,
    snapshot_relpath: str,
    out_path: Path,
    *,
    trade_zone: str = "Outpost Zone",
    retention_days: int = 90,
) -> dict:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-list", "--reverse", git_ref],
        check=True,
        capture_output=True,
        text=True,
    )
    commits = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    history: dict = {"trade_zone": trade_zone, "items": {}}
    last_now = time.time()
    for commit in commits:
        blob = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{commit}:{snapshot_relpath}"],
            capture_output=True,
        )
        if blob.returncode != 0 or not blob.stdout:
            continue
        raw = blob.stdout
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            continue
        items_map = data.get("items")
        if not isinstance(items_map, Mapping):
            continue
        snap_ts = float(data.get("updated_at") or last_now)
        last_now = max(last_now, snap_ts)
        zone = str(data.get("trade_zone") or trade_zone)
        history = append_history_snapshot(
            history,
            items_map,
            trade_zone=zone,
            now=last_now,
            retention_days=retention_days,
        )
    write_gzip_json(out_path, history)
    return history


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Politely batch-poll DFProfiler by category and build a static gzipped price snapshot."
    )
    parser.add_argument("--zone", default="Outpost Zone", help="Trade zone name")
    parser.add_argument(
        "--out",
        default="snapshots/outpost-zone.json.gz",
        help="Output .json.gz snapshot path",
    )
    parser.add_argument(
        "--history-out",
        default="",
        help="Optional output .json.gz rolling price history path",
    )
    parser.add_argument(
        "--backfill-git-ref",
        default="",
        help="If set, backfill rolling history from commits on this git ref (e.g. origin/prices)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=12.0,
        help="Minimum seconds between DFProfiler requests (>= 1.5s)",
    )
    parser.add_argument(
        "--max-categories",
        type=int,
        default=6,
        help="Maximum categories to refresh in this run (0 = all)",
    )
    args = parser.parse_args()

    if args.backfill_git_ref:
        history_out = Path(args.history_out or "snapshots/outpost-zone-history.json.gz")
        history = backfill_history_from_git(
            REPO_ROOT,
            args.backfill_git_ref,
            args.out.replace("\\", "/"),
            history_out,
            trade_zone=args.zone,
        )
        total_points = sum(len(v) for v in (history.get("items") or {}).values())
        print(
            f"[history] backfilled {history_out} from {args.backfill_git_ref} "
            f"({len(history.get('items') or {})} items, {total_points} points, "
            f"{history_out.stat().st_size} bytes)"
        )
        return 0

    items_path = REPO_ROOT / "df_tracker" / "data" / "df_items.json"
    raw_catalog = json.loads(items_path.read_text(encoding="utf-8"))
    catalog_items = raw_catalog.get("items", raw_catalog)
    canonical_map, categories = _build_catalog_lookup(catalog_items)

    out_path = Path(args.out)
    existing = load_existing_snapshot(out_path)
    items_map: dict[str, dict] = dict(existing.get("items") or {})
    category_ts: dict[str, float] = {
        str(k): float(v) for k, v in dict(existing.get("category_ts") or {}).items()
    }

    # Refresh most overdue categories first (high-volatility consumables/ammo/misc every ~30m,
    # weapons/armour/headwear every ~6h) while never-fetched categories always run first.
    categories = _prioritize_categories(categories, category_ts, now=time.time())
    targets = categories if args.max_categories <= 0 else categories[: args.max_categories]

    client = DFProfilerMarketClient(
        db=None,
        trade_zone=args.zone,
        min_request_interval=max(MIN_INTER_REQUEST_SECONDS, float(args.delay)),
    )

    refreshed = 0
    cats_done = 0
    for idx, cat in enumerate(targets, start=1):
        batch = client.fetch_category_prices(cat, trade_zone=args.zone)
        if client.is_in_cooldown():
            print(
                f"[snapshot] rate-limited/cooldown (status={client.last_status_code}) "
                f"at {idx}/{len(targets)} (category={cat}); saving progress."
            )
            break
        now = round(time.time(), 1)
        for raw_name, (min_price, avg_price, count) in batch.items():
            norm = normalize_item_key(raw_name)
            display_name = canonical_map.get(norm, raw_name)
            items_map[display_name] = {
                "min": min_price,
                "avg": avg_price,
                "count": count,
                "ts": now,
            }
            refreshed += 1
        category_ts[cat] = now
        cats_done += 1

    now_final = round(time.time(), 1)
    payload = {
        "updated_at": now_final,
        "trade_zone": args.zone,
        "category_ts": category_ts,
        "items": items_map,
    }
    size_bytes = write_gzip_json(out_path, payload)
    print(
        f"[snapshot] wrote {out_path} ({len(items_map)} total items, "
        f"{refreshed} refreshed across {cats_done}/{len(targets)} categories, "
        f"{size_bytes} bytes)"
    )
    if args.history_out:
        history_path = Path(args.history_out)
        existing_history = load_existing_history(history_path)
        updated_history = append_history_snapshot(
            existing_history,
            items_map,
            trade_zone=args.zone,
            now=now_final,
        )
        hist_bytes = write_gzip_json(history_path, updated_history)
        total_points = sum(len(v) for v in (updated_history.get("items") or {}).values())
        print(
            f"[history] wrote {history_path} ({len(updated_history.get('items') or {})} items, "
            f"{total_points} points, {hist_bytes} bytes)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
