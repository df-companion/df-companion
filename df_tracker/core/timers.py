from __future__ import annotations

import math
from dataclasses import replace
import time
from typing import Callable, Optional, Protocol

from df_tracker.core.models import (
    TimerAlert,
    TimerPreset,
    TimerRecord,
    TimerState,
)

THRESHOLD_5M_SECONDS = 300
THRESHOLD_1M_SECONDS = 60
THRESHOLD_EXPIRED_SECONDS = 0

PRESET_DEFINITIONS: dict[TimerPreset, tuple[str, str, Optional[float]]] = {
    TimerPreset.BOOST_1H: ("1h Exp Boost", "boost", 3_600.0),
    TimerPreset.BOOST_2H: ("2h Exp Boost", "boost", 7_200.0),
    TimerPreset.BOOST_3H: ("3h Exp Boost", "boost", 10_800.0),
    TimerPreset.DRUG_BUFF: ("Drug / Buff", "buff", 1_800.0),
    TimerPreset.OUTPOST_ATTACK: ("Outpost Attack", "outpost_attack", 900.0),
    TimerPreset.BOSS_CYCLE: ("Boss Cycle Reset", "boss_cycle", None),
}


class TimerStore(Protocol):
    def create_timer(self, timer: TimerRecord) -> TimerRecord: ...

    def list_timers(self, active_only: bool = False) -> list[TimerRecord]: ...

    def update_timer(self, timer: TimerRecord) -> bool: ...

    def delete_timer(self, timer_id: int) -> bool: ...


def seconds_until_next_boss_cycle(now: float) -> float:
    # Dead Frontier 1 boss cycles reset every UTC top of the hour (:00:00).
    current = float(now)
    if not math.isfinite(current):
        return 3_600.0
    remainder = current % 3_600.0
    if remainder <= 0.0 or remainder >= 3_600.0:
        return 3_600.0
    return 3_600.0 - remainder


class TimerManager:
    def __init__(
        self,
        db: Optional[TimerStore] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = db
        self._clock = clock
        self._timers: dict[int, TimerRecord] = {}
        self._next_local_id = 1
        if self._db is not None:
            self.reload()

    def reload(self) -> list[TimerRecord]:
        self._timers.clear()
        if self._db is None:
            return []
        loaded = self._db.list_timers(active_only=True)
        for timer in loaded:
            if timer.id is not None:
                self._timers[timer.id] = timer
                if timer.id >= self._next_local_id:
                    self._next_local_id = timer.id + 1
        return list(self._timers.values())

    def _create_record(
        self,
        *,
        name: str,
        category: str,
        duration_seconds: float,
        started_at: Optional[float] = None,
    ) -> TimerRecord:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Timer name must not be empty")
        duration = float(duration_seconds)
        if duration <= 0.0:
            raise ValueError("Timer duration_seconds must be positive")

        now = self._clock() if started_at is None else float(started_at)
        record = TimerRecord(
            name=cleaned_name,
            category=category,
            duration_seconds=duration,
            started_at=now,
            expires_at=now + duration,
            is_active=True,
            alerted_5m=duration <= float(THRESHOLD_5M_SECONDS),
            alerted_1m=duration <= float(THRESHOLD_1M_SECONDS),
            alerted_expired=False,
        )
        if self._db is not None:
            record = self._db.create_timer(record)
        else:
            record = replace(record, id=self._next_local_id)
            self._next_local_id += 1
        assert record.id is not None
        self._timers[record.id] = record
        return record

    def start_preset(
        self,
        preset: TimerPreset | str,
        *,
        name: Optional[str] = None,
        duration_seconds: Optional[float] = None,
        started_at: Optional[float] = None,
    ) -> TimerRecord:
        resolved = preset if isinstance(preset, TimerPreset) else TimerPreset(preset)
        default_name, category, default_duration = PRESET_DEFINITIONS[resolved]
        now = self._clock() if started_at is None else float(started_at)
        if duration_seconds is not None:
            duration = float(duration_seconds)
        elif resolved == TimerPreset.BOSS_CYCLE:
            duration = seconds_until_next_boss_cycle(now)
        else:
            assert default_duration is not None
            duration = default_duration

        return self._create_record(
            name=name if name is not None else default_name,
            category=category,
            duration_seconds=duration,
            started_at=now,
        )

    def add_custom_timer(
        self,
        name: str,
        duration_seconds: float,
        *,
        category: str = "custom",
        started_at: Optional[float] = None,
    ) -> TimerRecord:
        return self._create_record(
            name=name,
            category=category,
            duration_seconds=duration_seconds,
            started_at=started_at,
        )

    def remove_timer(self, timer_id: int) -> bool:
        existed = self._timers.pop(timer_id, None) is not None
        if self._db is not None:
            existed = self._db.delete_timer(timer_id) or existed
        return existed

    def reset_timer(
        self, timer_id: int, started_at: Optional[float] = None
    ) -> Optional[TimerRecord]:
        existing = self._timers.get(timer_id)
        if existing is None:
            return None
        now = self._clock() if started_at is None else float(started_at)
        duration = (
            seconds_until_next_boss_cycle(now)
            if existing.category == "boss_cycle"
            else existing.duration_seconds
        )
        updated = replace(
            existing,
            duration_seconds=duration,
            started_at=now,
            expires_at=now + duration,
            is_active=True,
            alerted_5m=duration <= float(THRESHOLD_5M_SECONDS),
            alerted_1m=duration <= float(THRESHOLD_1M_SECONDS),
            alerted_expired=False,
        )
        self._timers[timer_id] = updated
        if self._db is not None:
            self._db.update_timer(updated)
        return updated

    def get_active_states(self, now: Optional[float] = None) -> list[TimerState]:
        current = self._clock() if now is None else float(now)
        states: list[TimerState] = []
        for timer in self._timers.values():
            if not timer.is_active:
                continue
            remaining = max(0.0, timer.expires_at - current)
            states.append(
                TimerState(
                    timer=timer,
                    remaining_seconds=remaining,
                    is_expired=(timer.expires_at <= current),
                )
            )
        states.sort(key=lambda s: (s.remaining_seconds, s.timer.id or 0))
        return states

    def next_expiring(self, now: Optional[float] = None) -> Optional[TimerState]:
        states = self.get_active_states(now=now)
        return states[0] if states else None

    def tick(self, now: Optional[float] = None) -> list[TimerAlert]:
        current = self._clock() if now is None else float(now)
        alerts: list[TimerAlert] = []

        for timer_id in list(self._timers.keys()):
            timer = self._timers[timer_id]
            if not timer.is_active:
                continue

            remaining = timer.expires_at - current
            updated = timer
            emitted: Optional[TimerAlert] = None

            if remaining <= 0.0 and not timer.alerted_expired:
                emitted = TimerAlert(
                    timer_id=timer_id,
                    timer_name=timer.name,
                    category=timer.category,
                    threshold_seconds=THRESHOLD_EXPIRED_SECONDS,
                    label="expired",
                    remaining_seconds=0.0,
                    triggered_at=current,
                )
                updated = replace(
                    timer,
                    is_active=False,
                    alerted_5m=True,
                    alerted_1m=True,
                    alerted_expired=True,
                )
            elif 0.0 < remaining <= float(THRESHOLD_1M_SECONDS) and not timer.alerted_1m:
                emitted = TimerAlert(
                    timer_id=timer_id,
                    timer_name=timer.name,
                    category=timer.category,
                    threshold_seconds=THRESHOLD_1M_SECONDS,
                    label="1m",
                    remaining_seconds=remaining,
                    triggered_at=current,
                )
                updated = replace(
                    timer,
                    alerted_5m=True,
                    alerted_1m=True,
                )
            elif (
                float(THRESHOLD_1M_SECONDS) < remaining <= float(THRESHOLD_5M_SECONDS)
                and not timer.alerted_5m
            ):
                emitted = TimerAlert(
                    timer_id=timer_id,
                    timer_name=timer.name,
                    category=timer.category,
                    threshold_seconds=THRESHOLD_5M_SECONDS,
                    label="5m",
                    remaining_seconds=remaining,
                    triggered_at=current,
                )
                updated = replace(
                    timer,
                    alerted_5m=True,
                )

            if updated != timer:
                self._timers[timer_id] = updated
                if self._db is not None:
                    self._db.update_timer(updated)

            if emitted is not None:
                alerts.append(emitted)

        alerts.sort(key=lambda a: (a.threshold_seconds, a.timer_id))
        return alerts
