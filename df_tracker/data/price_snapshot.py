from __future__ import annotations

import gzip
import json
import re
import threading
import time
from typing import Callable, Mapping, Optional
import urllib.error
import urllib.request

from df_tracker.core.models import PriceCacheRecord, PriceHistoryPoint
from df_tracker.data.database import Database

DEFAULT_SNAPSHOT_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/df-companion/df-companion/prices/snapshots/{zone_slug}.json.gz"
)
DEFAULT_HISTORY_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/df-companion/df-companion/prices/snapshots/{zone_slug}-history.json.gz"
)


def zone_to_slug(trade_zone: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(trade_zone or "Outpost Zone").strip().lower())
    return cleaned.strip("-") or "outpost-zone"


def parse_snapshot_bytes(
    raw_bytes: bytes,
    *,
    fallback_zone: str = "Outpost Zone",
    now: Optional[float] = None,
) -> list[PriceCacheRecord]:
    if raw_bytes[:2] == b"\x1f\x8b":
        raw_bytes = gzip.decompress(raw_bytes)
    payload = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(payload, Mapping):
        return []

    updated_at = float(payload.get("updated_at") or (time.time() if now is None else now))
    trade_zone = str(payload.get("trade_zone") or fallback_zone).strip() or fallback_zone
    items = payload.get("items")
    if not isinstance(items, Mapping):
        return []

    records: list[PriceCacheRecord] = []
    for item_name, entry in items.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            min_price = int(entry.get("min") or entry.get("market_price") or 0)
            avg_price = int(entry.get("avg") or min_price)
            sample_count = int(entry.get("count") or 0)
        except (TypeError, ValueError):
            continue
        if min_price <= 0:
            continue
        name = str(item_name).strip()
        if not name:
            continue
        records.append(
            PriceCacheRecord(
                item_name=name,
                trade_zone=trade_zone,
                market_price=min_price,
                min_price=min_price,
                avg_price=avg_price,
                sample_count=sample_count,
                updated_at=updated_at,
            )
        )
    return records


def _default_fetch(
    url: str, *, etag: Optional[str] = None, timeout: float = 12.0
) -> tuple[int, bytes, Optional[str]]:
    headers = {"User-Agent": "DFTracker/1.0"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url=url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(), resp.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, b"", etag
        return int(exc.code), b"", None


def parse_history_bytes(
    raw_bytes: bytes,
    *,
    fallback_zone: str = "Outpost Zone",
) -> list[PriceHistoryPoint]:
    if raw_bytes[:2] == b"\x1f\x8b":
        raw_bytes = gzip.decompress(raw_bytes)
    payload = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(payload, Mapping):
        return []

    trade_zone = str(payload.get("trade_zone") or fallback_zone).strip() or fallback_zone
    items = payload.get("items")
    if not isinstance(items, Mapping):
        return []

    points: list[PriceHistoryPoint] = []
    for item_name, series in items.items():
        if not isinstance(series, list):
            continue
        name = str(item_name).strip()
        if not name:
            continue
        for entry in series:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            try:
                ts = float(entry[0])
                min_price = int(entry[1])
                avg_price = int(entry[2]) if len(entry) > 2 and entry[2] is not None else min_price
                sample_count = int(entry[3]) if len(entry) > 3 and entry[3] is not None else 0
            except (TypeError, ValueError):
                continue
            if min_price <= 0:
                continue
            points.append(
                PriceHistoryPoint(
                    item_name=name,
                    trade_zone=trade_zone,
                    timestamp=ts,
                    min_price=min_price,
                    avg_price=avg_price,
                    sample_count=sample_count,
                )
            )
    return points


class PriceSnapshotClient:
    def __init__(
        self,
        db: Database,
        *,
        url_template: str = DEFAULT_SNAPSHOT_URL_TEMPLATE,
        history_url_template: str = DEFAULT_HISTORY_URL_TEMPLATE,
        fetch_fn: Optional[Callable[..., tuple[int, bytes, Optional[str]]]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = db
        self._url_template = str(url_template or "").strip()
        self._history_url_template = str(history_url_template or "").strip()
        self._fetch = fetch_fn or _default_fetch
        self._clock = clock

    def sync_zone(self, trade_zone: str = "Outpost Zone", *, force: bool = False) -> int:
        if not self._url_template:
            return 0
        slug = zone_to_slug(trade_zone)
        url = self._url_template.format(zone_slug=slug)
        etag_key = f"price_snapshot_etag_{slug}"
        saved_etag = None if force else self._db.get_setting(etag_key, None)

        try:
            status, body, new_etag = self._fetch(
                url, etag=str(saved_etag) if saved_etag else None
            )
        except Exception:
            return 0

        if status == 304 or status != 200 or not body:
            return 0

        try:
            records = parse_snapshot_bytes(
                body, fallback_zone=trade_zone, now=self._clock()
            )
        except Exception:
            return 0

        count = self._db.bulk_upsert_price_cache(records)
        if new_etag and count > 0:
            self._db.set_setting(etag_key, str(new_etag), timestamp=self._clock())
        return count

    def sync_history(self, trade_zone: str = "Outpost Zone", *, force: bool = False) -> int:
        if not self._history_url_template:
            return 0
        slug = zone_to_slug(trade_zone)
        url = self._history_url_template.format(zone_slug=slug)
        etag_key = f"price_history_etag_{slug}"
        saved_etag = None if force else self._db.get_setting(etag_key, None)

        try:
            status, body, new_etag = self._fetch(
                url, etag=str(saved_etag) if saved_etag else None
            )
        except Exception:
            return 0

        if status == 304 or status != 200 or not body:
            return 0

        try:
            points = parse_history_bytes(body, fallback_zone=trade_zone)
        except Exception:
            return 0

        count = self._db.bulk_insert_price_history(points)
        if new_etag and count > 0:
            self._db.set_setting(etag_key, str(new_etag), timestamp=self._clock())
        return count


class BackgroundSnapshotSync:
    """Fetches static CDN price snapshots on startup and every interval_seconds."""

    def __init__(
        self,
        db_path: str,
        *,
        trade_zone_provider: Callable[[], str],
        on_updated: Callable[[], None],
        url_template: str = DEFAULT_SNAPSHOT_URL_TEMPLATE,
        history_url_template: str = DEFAULT_HISTORY_URL_TEMPLATE,
        interval_seconds: float = 1800.0,
        fetch_fn: Optional[Callable[..., tuple[int, bytes, Optional[str]]]] = None,
    ) -> None:
        self._db_path = db_path
        self._zone_provider = trade_zone_provider
        self._on_updated = on_updated
        self._url_template = url_template
        self._history_url_template = history_url_template
        self._interval = max(60.0, float(interval_seconds))
        self._fetch = fetch_fn
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._force_next = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self._url_template or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="df-tracker-snapshot-sync", daemon=True
        )
        self._thread.start()

    def trigger_now(self, *, force: bool = True) -> None:
        if force:
            self._force_next = True
        self._wake_event.set()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        db = Database(self._db_path)
        try:
            client = PriceSnapshotClient(
                db,
                url_template=self._url_template,
                history_url_template=self._history_url_template,
                fetch_fn=self._fetch,
            )
            while not self._stop_event.is_set():
                force = self._force_next
                self._force_next = False
                self._wake_event.clear()
                try:
                    zone = self._zone_provider()
                    updated = client.sync_zone(zone, force=force)
                    hist_updated = client.sync_history(zone, force=force)
                    if (updated > 0 or hist_updated > 0 or force) and not self._stop_event.is_set():
                        self._on_updated()
                except Exception:
                    pass
                self._wake_event.wait(self._interval)
        finally:
            db.close()
