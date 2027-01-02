from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class HudSource(str, Enum):
    INNER_CITY = "inner_city"
    OUTPOST_SIDEBAR = "outpost_sidebar"


@dataclass(frozen=True, slots=True)
class XpReading:
    level: int
    current_xp: int
    target_xp: int
    percent: float
    precision_step: int
    source: HudSource = HudSource.INNER_CITY
    raw_text: str = ""


@dataclass(frozen=True, slots=True)
class CashReading:
    amount: int
    raw_text: str = ""


@dataclass(frozen=True, slots=True)
class ExpBoostReading:
    exp_boost_percent: int
    boost_multiplier: float
    raw_text: str = ""


@dataclass(frozen=True, slots=True)
class OutpostSidebarReading:
    level: Optional[int]
    current_xp: Optional[int]
    target_xp: Optional[int]
    percent: Optional[float]
    cash: Optional[int]
    exp_boost_percent: int = 0
    boost_multiplier: float = 1.0
    outpost_under_attack: bool = False
    raw_text: str = ""

    def to_xp_reading(self) -> Optional[XpReading]:
        if (
            self.level is None
            or self.current_xp is None
            or self.target_xp is None
            or self.target_xp <= 0
        ):
            return None
        pct = (
            self.percent
            if self.percent is not None
            else round((self.current_xp / self.target_xp) * 100.0, 2)
        )
        return XpReading(
            level=self.level,
            current_xp=self.current_xp,
            target_xp=self.target_xp,
            percent=pct,
            precision_step=1,
            source=HudSource.OUTPOST_SIDEBAR,
            raw_text=self.raw_text,
        )


class LootKind(str, Enum):
    CASH = "cash"
    ITEM = "item"


@dataclass(frozen=True, slots=True)
class LootReading:
    kind: LootKind
    item_name: Optional[str] = None
    quantity: int = 1
    cash_amount: int = 0
    raw_text: str = ""


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    started_at: Optional[float]
    active_seconds: float
    is_paused: bool
    level: Optional[int]
    current_xp: Optional[int]
    target_xp: Optional[int]
    xp_gained: int
    xp_lost: int
    net_xp: int
    deaths: int
    level_ups: int
    boost_multiplier: float
    session_xp_per_hour: float
    rolling_xp_per_hour: float
    base_xp_per_hour: float
    rolling_base_xp_per_hour: float
    level_up_eta_seconds: Optional[float]
    current_cash: Optional[int]
    cash_gained: int
    session_cash_per_hour: float
    rolling_cash_per_hour: float
    loot_scrap_total: int = 0
    loot_market_total: int = 0
    live_xp_per_hour: float = 0.0
    live_base_xp_per_hour: float = 0.0
    live_cash_per_hour: float = 0.0
    live_window_seconds: float = 60.0
    rolling_window_seconds: float = 300.0


@dataclass(frozen=True, slots=True)
class SessionRecord:
    started_at: float
    id: Optional[int] = None
    ended_at: Optional[float] = None
    active_seconds: float = 0.0
    tag: str = ""
    notes: str = ""
    start_level: Optional[int] = None
    end_level: Optional[int] = None
    xp_gained: int = 0
    xp_lost: int = 0
    net_xp: int = 0
    deaths: int = 0
    level_ups: int = 0
    boost_multiplier: float = 1.0
    session_xp_per_hour: float = 0.0
    base_xp_per_hour: float = 0.0
    cash_gained: int = 0
    session_cash_per_hour: float = 0.0
    loot_scrap_total: int = 0
    loot_market_total: int = 0


@dataclass(frozen=True, slots=True)
class SampleRecord:
    session_id: int
    timestamp: float
    id: Optional[int] = None
    active_seconds: float = 0.0
    level: Optional[int] = None
    current_xp: Optional[int] = None
    target_xp: Optional[int] = None
    xp_gained: int = 0
    xp_lost: int = 0
    net_xp: int = 0
    session_xp_per_hour: float = 0.0
    rolling_xp_per_hour: float = 0.0
    cash: Optional[int] = None
    cash_gained: int = 0
    session_cash_per_hour: float = 0.0
    rolling_cash_per_hour: float = 0.0


@dataclass(frozen=True, slots=True)
class LootEventRecord:
    session_id: int
    timestamp: float
    item_name: str
    id: Optional[int] = None
    raw_ocr_text: str = ""
    kind: str = "item"
    quantity: int = 1
    cash_value: int = 0
    scrap_value: int = 0
    market_value: int = 0
    best_action: str = ""
    confidence: float = 1.0
    crop_path: str = ""
    corrected: bool = False


@dataclass(frozen=True, slots=True)
class PriceCacheRecord:
    item_name: str
    market_price: int
    updated_at: float
    trade_zone: str = "Global"
    min_price: Optional[int] = None
    avg_price: Optional[int] = None
    sample_count: int = 0


@dataclass(frozen=True, slots=True)
class PriceHistoryPoint:
    item_name: str
    trade_zone: str
    timestamp: float
    min_price: int
    avg_price: Optional[int] = None
    sample_count: int = 0


@dataclass(frozen=True, slots=True)
class OcrAliasRecord:
    raw_text: str
    canonical_name: str
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class TimerRecord:
    name: str
    duration_seconds: float
    started_at: float
    expires_at: float
    id: Optional[int] = None
    category: str = "custom"
    is_active: bool = True
    alerted_5m: bool = False
    alerted_1m: bool = False
    alerted_expired: bool = False


@dataclass(frozen=True, slots=True)
class CatalogItem:
    name: str
    normalized_name: str
    category: str
    scrap_value: int
    enhance_price: Optional[int] = None
    non_transferable: bool = False
    page: str = ""


@dataclass(frozen=True, slots=True)
class CatalogMatch:
    item: CatalogItem
    match_type: str
    confidence: float
    query: str = ""


class ValuationAction(str, Enum):
    SCRAP = "SCRAP"
    SELL = "SELL"
    UNKNOWN = "UNKNOWN"
    CASH = "CASH"


@dataclass(frozen=True, slots=True)
class ValuatedLootItem:
    timestamp: float
    item_name: str
    raw_ocr_text: str = ""
    parsed_item_text: str = ""
    kind: str = "item"
    quantity: int = 1
    cash_value: int = 0
    scrap_unit_value: int = 0
    scrap_value: int = 0
    market_unit_price: Optional[int] = None
    market_value: int = 0
    best_value: int = 0
    best_action: ValuationAction = ValuationAction.UNKNOWN
    match_type: str = "unmatched"
    confidence: float = 0.0
    category: str = ""
    crop_path: str = ""
    corrected: bool = False
    event_id: Optional[int] = None
    discarded: bool = False


@dataclass(frozen=True, slots=True)
class SessionValuationSummary:
    cash_total: int = 0
    scrap_total: int = 0
    market_sell_total: int = 0
    best_loot_total: int = 0
    best_combined_total: int = 0
    item_count: int = 0
    cash_drop_count: int = 0
    unknown_count: int = 0


class TimerPreset(str, Enum):
    BOOST_1H = "boost_1h"
    BOOST_2H = "boost_2h"
    BOOST_3H = "boost_3h"
    DRUG_BUFF = "drug_buff"
    OUTPOST_ATTACK = "outpost_attack"
    BOSS_CYCLE = "boss_cycle"


@dataclass(frozen=True, slots=True)
class TimerAlert:
    timer_id: int
    timer_name: str
    category: str
    threshold_seconds: int
    label: str
    remaining_seconds: float
    triggered_at: float


@dataclass(frozen=True, slots=True)
class TimerState:
    timer: TimerRecord
    remaining_seconds: float
    is_expired: bool








