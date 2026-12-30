from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import sys
import time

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
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        return {"items": {}, "category_ts": {}}
    data.setdefault("items", {})
    data.setdefault("category_ts", {})
    return data


ALWAYS_POLL_CATEGORIES: tuple[str, ...] = ("implants",)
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

    payload = {
        "updated_at": round(time.time(), 1),
        "trade_zone": args.zone,
        "category_ts": category_ts,
        "items": items_map,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    out_path.write_bytes(gzip.compress(encoded, compresslevel=9))
    print(
        f"[snapshot] wrote {out_path} ({len(items_map)} total items, "
        f"{refreshed} refreshed across {cats_done}/{len(targets)} categories, "
        f"{out_path.stat().st_size} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
