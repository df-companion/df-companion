from __future__ import annotations

from dataclasses import replace
import math
import time
from typing import Callable, Optional, Protocol, Sequence

from df_tracker.core.models import (
    CatalogItem,
    CatalogMatch,
    LootEventRecord,
    LootKind,
    LootReading,
    SampleRecord,
    SessionValuationSummary,
    ValuatedLootItem,
    ValuationAction,
)
from df_tracker.core.ocr_parser import (
    is_mastercrafted_loot,
    mastercraft_scrap_multiplier,
    parse_loot_popup,
)


class CatalogProvider(Protocol):
    def match(self, raw_text: str) -> Optional[CatalogMatch]: ...

    def get_item(self, name: str) -> Optional[CatalogItem]: ...

    def learn_alias(
        self, raw_text: str, canonical_name: str, timestamp: Optional[float] = None
    ) -> str: ...


class LootEventStore(Protocol):
    def add_loot_event(self, event: LootEventRecord) -> LootEventRecord: ...

    def update_loot_event(self, event: LootEventRecord) -> bool: ...


PriceLookup = Callable[[str], Optional[int]]


def determine_valuation_action(
    scrap_total: int, market_total: int, has_market_price: bool
) -> tuple[int, ValuationAction]:
    scrap = max(0, scrap_total)
    market = max(0, market_total)
    if has_market_price and market > scrap:
        return market, ValuationAction.SELL
    if scrap > 0:
        return scrap, ValuationAction.SCRAP
    return 0, ValuationAction.UNKNOWN


def evaluate_loot_verdict(
    best_value: int,
    action: ValuationAction,
    min_take_value: int = 10_000,
    *,
    discarded: bool = False,
) -> tuple[str, str]:
    """Return (display_label, state) for the Mini Overlay take/skip verdict row."""
    if discarded:
        return "DISCARDED", "discarded"
    threshold = max(0, int(min_take_value))
    value = max(0, int(best_value))
    if value >= 1_000_000:
        val_str = f"${value / 1_000_000:.2f}M"
    elif value >= 1_000:
        val_str = f"${value / 1_000:.1f}K"
    else:
        val_str = f"${value:,}"
    if action == ValuationAction.CASH or value >= threshold:
        return f"TAKE ({action.value} {val_str})", "take"
    thresh_str = f"${threshold / 1_000:.0f}K" if threshold >= 1_000 and threshold % 1_000 == 0 else f"${threshold:,}"
    return f"SKIP (< {thresh_str})", "skip"


def money_per_hour_history(
    samples: Sequence[SampleRecord], loot_events: Sequence[LootEventRecord]
) -> list[float]:
    """Total $/hr (cash plus best loot value) at each sample, in sample order."""
    events = sorted(loot_events, key=lambda event: event.timestamp)
    rates: list[float] = []
    next_event = 0
    looted_cash = 0
    loot_value = 0
    for sample in samples:
        while next_event < len(events) and events[next_event].timestamp <= sample.timestamp:
            event = events[next_event]
            if event.kind == LootKind.CASH.value:
                looted_cash += event.cash_value
            else:
                loot_value += max(event.scrap_value, event.market_value)
            next_event += 1
        # Looted cash also raises on-hand cash, so take the larger instead of adding both.
        total = max(sample.cash_gained, looted_cash) + loot_value
        if sample.active_seconds > 0.0 and math.isfinite(sample.active_seconds):
            rate = (total * 3600.0) / sample.active_seconds
            rates.append(rate if math.isfinite(rate) else 0.0)
        else:
            rates.append(0.0)
    return rates


class ValuationEngine:
    def __init__(
        self,
        catalog: CatalogProvider,
        price_lookup: Optional[PriceLookup] = None,
        db: Optional[LootEventStore] = None,
        session_id: Optional[int] = None,
    ) -> None:
        self._catalog = catalog
        self._price_lookup = price_lookup
        self._db = db
        self._session_id = session_id
        self._entries: list[ValuatedLootItem] = []
        self._revision: int = 0
        self._cash_total: int = 0
        self._scrap_total: int = 0
        self._market_sell_total: int = 0
        self._best_loot_total: int = 0
        self._item_count: int = 0
        self._cash_drop_count: int = 0
        self._unknown_count: int = 0
        self._summary_cache: Optional[SessionValuationSummary] = SessionValuationSummary()

    @property
    def entries(self) -> list[ValuatedLootItem]:
        return list(self._entries)

    @property
    def entries_view(self) -> Sequence[ValuatedLootItem]:
        return self._entries

    @property
    def revision(self) -> int:
        return self._revision

    def set_session_id(self, session_id: Optional[int]) -> None:
        self._session_id = session_id

    def _reset_totals(self) -> None:
        self._cash_total = 0
        self._scrap_total = 0
        self._market_sell_total = 0
        self._best_loot_total = 0
        self._item_count = 0
        self._cash_drop_count = 0
        self._unknown_count = 0
        self._summary_cache = SessionValuationSummary()

    def _add_entry_to_totals(self, entry: ValuatedLootItem) -> None:
        if entry.discarded:
            self._summary_cache = None
            return
        if entry.kind == LootKind.CASH.value:
            self._cash_total += entry.cash_value
            self._cash_drop_count += 1
        else:
            self._item_count += 1
            self._scrap_total += entry.scrap_value
            self._market_sell_total += entry.market_value
            self._best_loot_total += max(entry.scrap_value, entry.market_value)
            if entry.best_action == ValuationAction.UNKNOWN:
                self._unknown_count += 1
        self._summary_cache = None

    def _recompute_totals(self) -> None:
        self._reset_totals()
        for entry in self._entries:
            self._add_entry_to_totals(entry)

    def clear(self) -> None:
        self._entries.clear()
        self._reset_totals()
        self._revision += 1

    def _lookup_market_price(self, item_name: str) -> Optional[int]:
        if self._price_lookup is None:
            return None
        try:
            price = self._price_lookup(item_name)
        except Exception:
            return None
        if price is None:
            return None
        return max(0, int(price))

    def _evaluate_item(
        self,
        *,
        parsed_item_text: str,
        raw_ocr_text: str,
        quantity: int,
        timestamp: float,
        crop_path: str = "",
        corrected: bool = False,
        forced_canonical_name: Optional[str] = None,
        event_id: Optional[int] = None,
    ) -> ValuatedLootItem:
        qty = max(1, int(quantity))

        if forced_canonical_name is not None:
            canonical = forced_canonical_name.strip()
            catalog_item = self._catalog.get_item(canonical)
            if catalog_item is not None:
                item_name = catalog_item.name
                scrap_unit = catalog_item.scrap_value
                category = catalog_item.category
                match_type = "manual"
                confidence = 1.0
            else:
                item_name = canonical
                scrap_unit = 0
                category = "unknown"
                match_type = "manual"
                confidence = 1.0
        else:
            matched = self._catalog.match(parsed_item_text)
            if matched is not None:
                item_name = matched.item.name
                scrap_unit = matched.item.scrap_value
                category = matched.item.category
                match_type = matched.match_type
                confidence = matched.confidence
            else:
                item_name = parsed_item_text
                scrap_unit = 0
                category = ""
                match_type = "unmatched"
                confidence = 0.0

        # Apply DF1 Yard Mastercraft/Godcraft scrap multiplier (2.0x / 2.5x / 3.0x).
        mc_multiplier = mastercraft_scrap_multiplier(raw_ocr_text, category=category)
        if scrap_unit > 0 and mc_multiplier > 1.0:
            scrap_unit = int(round(scrap_unit * mc_multiplier))

        scrap_total = scrap_unit * qty
        market_unit: Optional[int] = None
        if item_name and len(item_name) <= 64:
            market_unit = self._lookup_market_price(item_name)
        if market_unit is None and parsed_item_text and parsed_item_text != item_name and len(parsed_item_text) <= 64:
            market_unit = self._lookup_market_price(parsed_item_text)
        market_total = market_unit * qty if market_unit is not None else 0
        best_value, best_action = determine_valuation_action(
            scrap_total=scrap_total,
            market_total=market_total,
            has_market_price=market_unit is not None,
        )

        return ValuatedLootItem(
            timestamp=timestamp,
            item_name=item_name,
            raw_ocr_text=raw_ocr_text,
            parsed_item_text=parsed_item_text,
            kind=LootKind.ITEM.value,
            quantity=qty,
            cash_value=0,
            scrap_unit_value=scrap_unit,
            scrap_value=scrap_total,
            market_unit_price=market_unit,
            market_value=market_total,
            best_value=best_value,
            best_action=best_action,
            match_type=match_type,
            confidence=confidence,
            category=category,
            crop_path=crop_path,
            corrected=corrected,
            event_id=event_id,
        )

    def valuate_reading(
        self,
        reading: LootReading,
        timestamp: Optional[float] = None,
        crop_path: str = "",
    ) -> ValuatedLootItem:
        now = time.time() if timestamp is None else float(timestamp)
        if reading.kind == LootKind.CASH:
            amount = max(0, int(reading.cash_amount))
            return ValuatedLootItem(
                timestamp=now,
                item_name="Cash",
                raw_ocr_text=reading.raw_text,
                parsed_item_text="Cash",
                kind=LootKind.CASH.value,
                quantity=1,
                cash_value=amount,
                scrap_unit_value=0,
                scrap_value=0,
                market_unit_price=None,
                market_value=0,
                best_value=amount,
                best_action=ValuationAction.CASH,
                match_type="cash",
                confidence=1.0,
                category="cash",
                crop_path=crop_path,
                corrected=False,
            )

        parsed_name = (reading.item_name or "").strip()
        return self._evaluate_item(
            parsed_item_text=parsed_name,
            raw_ocr_text=reading.raw_text,
            quantity=reading.quantity,
            timestamp=now,
            crop_path=crop_path,
        )

    def valuate_raw(
        self,
        raw_text: str,
        timestamp: Optional[float] = None,
        crop_path: str = "",
    ) -> Optional[ValuatedLootItem]:
        reading = parse_loot_popup(raw_text)
        if reading is None:
            return None
        return self.valuate_reading(reading, timestamp=timestamp, crop_path=crop_path)

    def _to_loot_event_record(
        self, entry: ValuatedLootItem, session_id: int
    ) -> LootEventRecord:
        return LootEventRecord(
            id=entry.event_id,
            session_id=session_id,
            timestamp=entry.timestamp,
            raw_ocr_text=entry.raw_ocr_text,
            item_name=entry.item_name,
            kind=entry.kind,
            quantity=entry.quantity,
            cash_value=entry.cash_value,
            scrap_value=entry.scrap_value,
            market_value=entry.market_value,
            best_action=entry.best_action.value,
            confidence=entry.confidence,
            crop_path=entry.crop_path,
            corrected=entry.corrected,
        )

    def add_loot_reading(
        self,
        reading: LootReading,
        timestamp: Optional[float] = None,
        crop_path: str = "",
    ) -> ValuatedLootItem:
        entry = self.valuate_reading(reading, timestamp=timestamp, crop_path=crop_path)
        if self._db is not None and self._session_id is not None:
            saved = self._db.add_loot_event(
                self._to_loot_event_record(entry, self._session_id)
            )
            entry = replace(entry, event_id=saved.id)
        self._entries.append(entry)
        self._add_entry_to_totals(entry)
        self._revision += 1
        return entry

    def add_raw_loot(
        self,
        raw_text: str,
        timestamp: Optional[float] = None,
        crop_path: str = "",
    ) -> Optional[ValuatedLootItem]:
        reading = parse_loot_popup(raw_text)
        if reading is None:
            return None
        return self.add_loot_reading(reading, timestamp=timestamp, crop_path=crop_path)

    def _persist_updated_entry(self, entry: ValuatedLootItem) -> None:
        if (
            self._db is not None
            and self._session_id is not None
            and entry.event_id is not None
        ):
            self._db.update_loot_event(
                self._to_loot_event_record(entry, self._session_id)
            )

    def mark_entry_verified(self, index: int) -> Optional[ValuatedLootItem]:
        if index < 0 or index >= len(self._entries):
            return None
        updated = replace(self._entries[index], corrected=True)
        self._entries[index] = updated
        self._persist_updated_entry(updated)
        self._revision += 1
        return updated

    def mark_entry_discarded(
        self, index: int, discarded: bool = True
    ) -> Optional[ValuatedLootItem]:
        if index < 0 or index >= len(self._entries):
            return None
        updated = replace(self._entries[index], discarded=bool(discarded))
        self._entries[index] = updated
        self._recompute_totals()
        self._revision += 1
        return updated

    def remove_entry(self, index: int) -> Optional[ValuatedLootItem]:
        if index < 0 or index >= len(self._entries):
            return None
        removed = self._entries.pop(index)
        if (
            self._db is not None
            and removed.event_id is not None
            and hasattr(self._db, "delete_loot_event")
        ):
            self._db.delete_loot_event(removed.event_id)
        self._recompute_totals()
        self._revision += 1
        return removed

    def correct_entry(
        self,
        index: int,
        canonical_name: str,
        *,
        learn_alias: bool = True,
        quantity: Optional[int] = None,
        timestamp: Optional[float] = None,
    ) -> ValuatedLootItem:
        if index < 0 or index >= len(self._entries):
            raise IndexError(f"Loot entry index out of range: {index}")
        current = self._entries[index]
        if current.kind == LootKind.CASH.value:
            raise ValueError("Cannot correct a cash drop as a catalog item")

        new_qty = current.quantity if quantity is None else max(1, int(quantity))
        updated = self._evaluate_item(
            parsed_item_text=current.parsed_item_text,
            raw_ocr_text=current.raw_ocr_text,
            quantity=new_qty,
            timestamp=current.timestamp,
            crop_path=current.crop_path,
            corrected=True,
            forced_canonical_name=canonical_name,
            event_id=current.event_id,
        )
        updated = replace(updated, discarded=current.discarded)
        self._entries[index] = updated
        self._persist_updated_entry(updated)

        if learn_alias and current.parsed_item_text:
            self._catalog.learn_alias(
                current.parsed_item_text, updated.item_name, timestamp=timestamp
            )
            self.recalculate_all()
            updated = self._entries[index]
        else:
            self._recompute_totals()
            self._revision += 1

        return updated

    def learn_alias_and_recalculate(
        self,
        raw_item_text: str,
        canonical_name: str,
        timestamp: Optional[float] = None,
    ) -> SessionValuationSummary:
        self._catalog.learn_alias(raw_item_text, canonical_name, timestamp=timestamp)
        return self.recalculate_all()

    def recalculate_all(self) -> SessionValuationSummary:
        recomputed: list[ValuatedLootItem] = []
        for entry in self._entries:
            if entry.kind == LootKind.CASH.value:
                recomputed.append(entry)
                continue
            forced = entry.item_name if entry.corrected else None
            updated = self._evaluate_item(
                parsed_item_text=entry.parsed_item_text,
                raw_ocr_text=entry.raw_ocr_text,
                quantity=entry.quantity,
                timestamp=entry.timestamp,
                crop_path=entry.crop_path,
                corrected=entry.corrected,
                forced_canonical_name=forced,
                event_id=entry.event_id,
            )
            updated = replace(updated, discarded=entry.discarded)
            recomputed.append(updated)
            if updated != entry:
                self._persist_updated_entry(updated)
        self._entries = recomputed
        self._recompute_totals()
        self._revision += 1
        return self.summary()

    def summary(self) -> SessionValuationSummary:
        if self._summary_cache is None:
            self._summary_cache = SessionValuationSummary(
                cash_total=self._cash_total,
                scrap_total=self._scrap_total,
                market_sell_total=self._market_sell_total,
                best_loot_total=self._best_loot_total,
                best_combined_total=self._cash_total + self._best_loot_total,
                item_count=self._item_count,
                cash_drop_count=self._cash_drop_count,
                unknown_count=self._unknown_count,
            )
        return self._summary_cache
