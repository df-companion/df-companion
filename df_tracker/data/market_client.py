from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import time
from typing import Any, Callable, Mapping, Optional, Protocol
import urllib.error
import urllib.parse
import urllib.request

from df_tracker.core.models import PriceCacheRecord
from df_tracker.data.item_catalog import normalize_item_key

DFPROFILER_BASE_URL = "https://www.dfprofiler.com"
DFPROFILER_MARKET_PAGE = f"{DFPROFILER_BASE_URL}/marketplace"
DFPROFILER_SEARCH_URL = f"{DFPROFILER_BASE_URL}/newmarket/search"

MIN_INTER_REQUEST_SECONDS = 1.5
_COOLDOWN_SETTING_KEY = "dfprofiler_cooldown_until"

TRADE_ZONES: dict[str, str] = {
    "Global": "21",
    "Outpost Zone": "21",
    "Camp Valcrest": "22",
    "Northwest Zone": "1",
    "North Zone": "2",
    "Northeast Zone": "3",
    "West Zone": "4",
    "Central Zone": "5",
    "East Zone": "6",
    "Southwest Zone": "7",
    "South Zone": "8",
    "Southeast Zone": "9",
    "Wasteland Zone": "14",
}


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    body: str
    headers: Mapping[str, str] = field(default_factory=dict)

    def header(self, name: str, default: str = "") -> str:
        target = name.lower()
        for key, value in self.headers.items():
            if key.lower() == target:
                return value
        return default


HttpTransport = Callable[..., HttpResponse]


class PriceCacheStore(Protocol):
    def get_price_cache(
        self, item_name: str, trade_zone: str = "Global"
    ) -> Optional[PriceCacheRecord]: ...

    def upsert_price_cache(self, entry: PriceCacheRecord) -> PriceCacheRecord: ...


def resolve_trade_zone_code(trade_zone: str) -> str:
    cleaned = trade_zone.strip()
    if not cleaned:
        return "21"
    if cleaned.isdigit():
        return cleaned
    for name, code in TRADE_ZONES.items():
        if name.lower() == cleaned.lower():
            return code
    return "21"


def urllib_http_transport(
    method: str,
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    data: Optional[Mapping[str, str]] = None,
    timeout: float = 10.0,
) -> HttpResponse:
    req_headers = {"User-Agent": "DFTracker/1.0"}
    if headers:
        req_headers.update(headers)
    encoded_body: Optional[bytes] = None
    if data is not None:
        encoded_body = urllib.parse.urlencode(data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    request = urllib.request.Request(
        url=url,
        data=encoded_body,
        headers=req_headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return HttpResponse(
                status_code=int(resp.status),
                body=body,
                headers=dict(resp.headers.items()),
            )
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return HttpResponse(
            status_code=int(exc.code),
            body=body,
            headers=dict(exc.headers.items()) if exc.headers else {},
        )


def _dfprofiler_search_term(item_name: str) -> str:
    cleaned = item_name.strip()
    lower = cleaned.lower()
    if lower.endswith("handgun ammo"):
        return cleaned[:-4] + "Bullets"
    if lower.endswith("rifle ammo"):
        return cleaned[:-4] + "Bullets"
    return cleaned


def parse_dfprofiler_batch_prices(
    payload: Mapping[str, Any],
) -> dict[str, tuple[int, int, int]]:
    grouped: dict[str, tuple[str, list[int]]] = {}
    max_results_raw = payload.get("tradelist_maxresults")
    if max_results_raw is None:
        return {}
    try:
        max_results = int(max_results_raw)
    except (TypeError, ValueError):
        return {}

    for idx in range(max(0, max_results)):
        prefix = f"tradelist_{idx}_"
        item_name = str(payload.get(prefix + "itemname") or "").strip()
        if not item_name:
            continue
        norm = normalize_item_key(item_name)
        if not norm:
            continue
        try:
            price = int(payload.get(prefix + "price") or 0)
            quantity = max(1, int(payload.get(prefix + "quantity") or 1))
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        unit_price = max(1, round(price / quantity))
        bucket = grouped.get(norm)
        if bucket is None:
            grouped[norm] = (item_name, [unit_price])
        else:
            bucket[1].append(unit_price)

    return {
        display_name: (min(prices), round(sum(prices) / len(prices)), len(prices))
        for display_name, prices in grouped.values()
        if prices
    }


def parse_dfprofiler_prices(
    payload: Mapping[str, Any], target_item_name: str
) -> Optional[tuple[int, int, int]]:
    target_norm = normalize_item_key(target_item_name)
    alt_norm = normalize_item_key(_dfprofiler_search_term(target_item_name))
    valid_norms = {n for n in (target_norm, alt_norm) if n}
    if not valid_norms:
        return None

    unit_prices: list[int] = []
    max_results_raw = payload.get("tradelist_maxresults")
    if max_results_raw is not None:
        try:
            max_results = int(max_results_raw)
        except (TypeError, ValueError):
            max_results = 0
        for idx in range(max(0, max_results)):
            prefix = f"tradelist_{idx}_"
            item_name = str(payload.get(prefix + "itemname") or "").strip()
            if normalize_item_key(item_name) not in valid_norms:
                continue
            try:
                price = int(payload.get(prefix + "price") or 0)
                quantity = max(1, int(payload.get(prefix + "quantity") or 1))
            except (TypeError, ValueError):
                continue
            if price > 0:
                unit_prices.append(max(1, round(price / quantity)))

    if not unit_prices:
        return None

    min_price = min(unit_prices)
    avg_price = round(sum(unit_prices) / len(unit_prices))
    return min_price, avg_price, len(unit_prices)


class DFProfilerMarketClient:
    def __init__(
        self,
        db: Optional[PriceCacheStore] = None,
        *,
        transport: Optional[HttpTransport] = None,
        trade_zone: str = "Outpost Zone",
        ttl_seconds: float = 1800.0,
        min_request_interval: float = MIN_INTER_REQUEST_SECONDS,
        rate_limit_cooldown_seconds: float = 300.0,
        error_cooldown_seconds: float = 60.0,
        timeout_seconds: float = 10.0,
        clock: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._db = db
        self._transport = transport or urllib_http_transport
        self._default_trade_zone = trade_zone
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        # DFProfiler enforces strict rate limits; never allow tighter than 1.5s spacing.
        self._min_request_interval = max(
            MIN_INTER_REQUEST_SECONDS, float(min_request_interval)
        )
        self._rate_limit_cooldown_seconds = max(1.0, float(rate_limit_cooldown_seconds))
        self._error_cooldown_seconds = max(1.0, float(error_cooldown_seconds))
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._clock = clock
        self._sleep = sleep_fn
        self._last_request_at: Optional[float] = None
        self._cooldown_until: Optional[float] = self._load_persisted_cooldown()
        self.last_status_code: Optional[int] = None

    @property
    def min_request_interval(self) -> float:
        return self._min_request_interval

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @property
    def cooldown_until(self) -> Optional[float]:
        return self._cooldown_until

    def _load_persisted_cooldown(self) -> Optional[float]:
        if self._db is None or not hasattr(self._db, "get_setting"):
            return None
        try:
            saved = getattr(self._db, "get_setting")(_COOLDOWN_SETTING_KEY, None)
            return float(saved) if saved is not None else None
        except Exception:
            return None

    def _record_cooldown(self, duration_seconds: float) -> None:
        until = self._clock() + max(1.0, float(duration_seconds))
        self._cooldown_until = until
        if self._db is not None and hasattr(self._db, "set_setting"):
            try:
                getattr(self._db, "set_setting")(
                    _COOLDOWN_SETTING_KEY, until, timestamp=self._clock()
                )
            except Exception:
                pass

    def is_in_cooldown(self, now: Optional[float] = None) -> bool:
        if self._cooldown_until is None:
            return False
        current = self._clock() if now is None else float(now)
        return current < self._cooldown_until

    def _parse_retry_after(self, retry_after_raw: str) -> float:
        try:
            parsed = float(retry_after_raw)
        except (TypeError, ValueError):
            return self._rate_limit_cooldown_seconds
        if not math.isfinite(parsed):
            return self._rate_limit_cooldown_seconds
        return min(86_400.0, max(1.0, parsed))

    def _enforce_request_spacing(self) -> None:
        if self._last_request_at is None:
            return
        elapsed = self._clock() - self._last_request_at
        if elapsed < 0.0:
            self._sleep(self._min_request_interval)
            return
        remaining = self._min_request_interval - elapsed
        if remaining > 0.0:
            self._sleep(remaining)

    def lookup_price(
        self,
        item_name: str,
        *,
        trade_zone: Optional[str] = None,
        category: str = "",
        allow_network: bool = True,
        force_refresh: bool = False,
    ) -> Optional[PriceCacheRecord]:
        cleaned_name = item_name.strip()
        if not cleaned_name:
            return None

        zone = trade_zone if trade_zone is not None else self._default_trade_zone
        now = self._clock()
        cached: Optional[PriceCacheRecord] = None
        if self._db is not None:
            cached = self._db.get_price_cache(cleaned_name, trade_zone=zone)

        if (
            cached is not None
            and not force_refresh
            and (now - cached.updated_at) <= self._ttl_seconds
        ):
            return cached

        if not allow_network or self.is_in_cooldown(now):
            return cached

        self._enforce_request_spacing()
        self._last_request_at = self._clock()

        try:
            response = self._transport(
                "POST",
                DFPROFILER_SEARCH_URL,
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": DFPROFILER_MARKET_PAGE,
                    "Origin": DFPROFILER_BASE_URL,
                },
                data={
                    "category": category,
                    "location": resolve_trade_zone_code(zone),
                    "term": _dfprofiler_search_term(cleaned_name),
                },
                timeout=self._timeout_seconds,
            )
        except Exception:
            self.last_status_code = None
            self._record_cooldown(self._error_cooldown_seconds)
            return cached

        self.last_status_code = response.status_code
        if response.status_code == 429:
            retry_after_raw = response.header("Retry-After", "")
            self._record_cooldown(self._parse_retry_after(retry_after_raw))
            return cached

        if response.status_code != 200:
            self._record_cooldown(self._error_cooldown_seconds)
            return cached

        try:
            payload = json.loads(response.body)
        except (TypeError, ValueError):
            self._record_cooldown(self._error_cooldown_seconds)
            return cached

        if not isinstance(payload, Mapping):
            self._record_cooldown(self._error_cooldown_seconds)
            return cached

        parsed = parse_dfprofiler_prices(payload, cleaned_name)
        if parsed is None:
            return cached

        min_price, avg_price, sample_count = parsed
        record = PriceCacheRecord(
            item_name=cleaned_name,
            trade_zone=zone,
            market_price=min_price,
            min_price=min_price,
            avg_price=avg_price,
            sample_count=sample_count,
            updated_at=self._clock(),
        )
        if self._db is not None:
            self._db.upsert_price_cache(record)
        return record

    def fetch_category_prices(
        self,
        category: str,
        *,
        trade_zone: Optional[str] = None,
    ) -> dict[str, tuple[int, int, int]]:
        zone = trade_zone if trade_zone is not None else self._default_trade_zone
        now = self._clock()
        if self.is_in_cooldown(now):
            return {}

        self._enforce_request_spacing()
        self._last_request_at = self._clock()

        try:
            response = self._transport(
                "POST",
                DFPROFILER_SEARCH_URL,
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": DFPROFILER_MARKET_PAGE,
                    "Origin": DFPROFILER_BASE_URL,
                },
                data={
                    "category": str(category or "").strip(),
                    "location": resolve_trade_zone_code(zone),
                    "term": "",
                },
                timeout=self._timeout_seconds,
            )
        except Exception:
            self.last_status_code = None
            self._record_cooldown(self._error_cooldown_seconds)
            return {}

        self.last_status_code = response.status_code
        if response.status_code == 429:
            retry_after_raw = response.header("Retry-After", "")
            self._record_cooldown(self._parse_retry_after(retry_after_raw))
            return {}

        if response.status_code != 200:
            self._record_cooldown(self._error_cooldown_seconds)
            return {}

        try:
            payload = json.loads(response.body)
        except (TypeError, ValueError):
            self._record_cooldown(self._error_cooldown_seconds)
            return {}

        if not isinstance(payload, Mapping):
            self._record_cooldown(self._error_cooldown_seconds)
            return {}

        return parse_dfprofiler_batch_prices(payload)

    def get_market_price(
        self,
        item_name: str,
        *,
        trade_zone: Optional[str] = None,
        allow_network: bool = True,
    ) -> Optional[int]:
        record = self.lookup_price(
            item_name,
            trade_zone=trade_zone,
            allow_network=allow_network,
        )
        return record.market_price if record is not None else None
