from __future__ import annotations

from collections import deque
import functools
import math
import threading
import time
from typing import Deque, Optional

from df_tracker.core.models import (
    CashReading,
    OutpostSidebarReading,
    SampleRecord,
    SessionRecord,
    SessionSnapshot,
    XpReading,
)

# Ordinary pickups stay below this; a digit inserted by OCR (10,000 -> 100,000) does not.
_CASH_JUMP_MIN = 5_000
_CASH_JUMP_FRACTION = 0.25

# OCR often misses one line, so a detected boost only ends after several misses in a row.
_BOOST_MISSES_TO_CLEAR = 5


def _synchronized(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class SessionEngine:
    def __init__(
        self,
        boost_multiplier: float = 1.0,
        rolling_window_seconds: float = 300.0,
        live_window_seconds: float = 60.0,
    ) -> None:
        if not math.isfinite(boost_multiplier) or boost_multiplier <= 0:
            raise ValueError("boost_multiplier must be positive and finite")
        if not math.isfinite(rolling_window_seconds) or rolling_window_seconds <= 0:
            raise ValueError("rolling_window_seconds must be positive and finite")
        if not math.isfinite(live_window_seconds) or live_window_seconds <= 0:
            raise ValueError("live_window_seconds must be positive and finite")
        self._lock = threading.RLock()
        self._boost_multiplier = float(boost_multiplier)
        self._manual_boost_multiplier = float(boost_multiplier)
        self._boost_detected = False
        self._boost_misses = 0
        self._rolling_window_seconds = float(rolling_window_seconds)
        self._live_window_seconds = float(live_window_seconds)
        self._started_at: Optional[float] = None
        self._segment_started_at: Optional[float] = None
        self._active_accumulated: float = 0.0
        self._is_paused: bool = False

        self._start_level: Optional[int] = None
        self._last_xp: Optional[XpReading] = None
        self._pending_xp_drop: Optional[XpReading] = None
        self._pending_level: Optional[int] = None
        self._xp_gained: int = 0
        self._xp_lost: int = 0
        self._deaths: int = 0
        self._level_ups: int = 0

        self._last_cash: Optional[int] = None
        self._pending_cash_drop: Optional[int] = None
        self._pending_cash_jump: Optional[int] = None
        self._cash_gained: int = 0
        self._loot_scrap_total: int = 0
        self._loot_market_total: int = 0
        self._events: Deque[tuple[float, int, int]] = deque()
        self._rolling_q: Deque[tuple[float, int, int]] = deque()
        self._live_q: Deque[tuple[float, int, int]] = deque()
        self._rolling_xp_sum: int = 0
        self._rolling_cash_sum: int = 0
        self._live_xp_sum: int = 0
        self._live_cash_sum: int = 0

    def reset(self) -> None:
        with self._lock:
            self._started_at = None
            self._segment_started_at = None
            self._active_accumulated = 0.0
            self._is_paused = False
            self._start_level = None
            self._last_xp = None
            self._pending_xp_drop = None
            self._pending_level = None
            self._xp_gained = 0
            self._xp_lost = 0
            self._deaths = 0
            self._level_ups = 0
            self._last_cash = None
            self._pending_cash_drop = None
            self._pending_cash_jump = None
            self._cash_gained = 0
            self._loot_scrap_total = 0
            self._loot_market_total = 0
            self._events.clear()
            self._rolling_q.clear()
            self._live_q.clear()
            self._rolling_xp_sum = 0
            self._rolling_cash_sum = 0
            self._live_xp_sum = 0
            self._live_cash_sum = 0

    @_synchronized
    def start(self, timestamp: Optional[float] = None) -> None:
        self.reset()
        now = time.time() if timestamp is None else float(timestamp)
        self._started_at = now
        self._segment_started_at = now
        self._active_accumulated = 0.0
        self._is_paused = False

    @_synchronized
    def pause(self, timestamp: Optional[float] = None) -> None:
        if self._started_at is None or self._is_paused:
            return
        now = time.time() if timestamp is None else float(timestamp)
        if self._segment_started_at is not None:
            self._active_accumulated += max(0.0, now - self._segment_started_at)
        self._segment_started_at = None
        self._is_paused = True

    @_synchronized
    def resume(self, timestamp: Optional[float] = None) -> None:
        if self._started_at is None or not self._is_paused:
            return
        now = time.time() if timestamp is None else float(timestamp)
        self._segment_started_at = now
        self._is_paused = False

    @_synchronized
    def set_boost_multiplier(self, multiplier: float) -> None:
        if not math.isfinite(multiplier) or multiplier <= 0:
            raise ValueError("boost_multiplier must be positive and finite")
        self._boost_multiplier = float(multiplier)
        self._manual_boost_multiplier = float(multiplier)
        self._boost_detected = False
        self._boost_misses = 0

    @_synchronized
    def observe_boost(self, multiplier: Optional[float]) -> None:
        """Apply a boost read from the screen; None means no boost text was found."""
        if self._is_paused:
            return
        if multiplier is not None and math.isfinite(multiplier) and multiplier > 0:
            self._boost_multiplier = float(multiplier)
            self._boost_detected = True
            self._boost_misses = 0
        elif self._boost_detected:
            self._boost_misses += 1
            if self._boost_misses >= _BOOST_MISSES_TO_CLEAR:
                self._boost_multiplier = self._manual_boost_multiplier
                self._boost_detected = False

    def _active_seconds_at(self, now: float) -> float:
        with self._lock:
            if self._started_at is None:
                return 0.0
            if self._is_paused or self._segment_started_at is None:
                return self._active_accumulated
            return self._active_accumulated + max(0.0, now - self._segment_started_at)

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def boost_multiplier(self) -> float:
        return self._boost_multiplier

    @property
    def live_window_seconds(self) -> float:
        return self._live_window_seconds

    @property
    def rolling_window_seconds(self) -> float:
        return self._rolling_window_seconds

    def _rebuild_window_queues(self, active_seconds: Optional[float] = None) -> None:
        ref = (
            active_seconds
            if active_seconds is not None
            else (self._events[-1][0] if self._events else 0.0)
        )
        roll_cutoff = ref - self._rolling_window_seconds
        live_cutoff = ref - self._live_window_seconds
        self._rolling_q.clear()
        self._live_q.clear()
        r_xp = r_cash = l_xp = l_cash = 0
        for ev in self._events:
            t, xp, cash = ev
            if t > roll_cutoff:
                self._rolling_q.append(ev)
                r_xp += xp
                r_cash += cash
            if t > live_cutoff:
                self._live_q.append(ev)
                l_xp += xp
                l_cash += cash
        self._rolling_xp_sum = r_xp
        self._rolling_cash_sum = r_cash
        self._live_xp_sum = l_xp
        self._live_cash_sum = l_cash

    @_synchronized
    def set_live_window_seconds(self, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("live_window_seconds must be positive and finite")
        self._live_window_seconds = float(seconds)
        self._rebuild_window_queues()

    @_synchronized
    def set_rolling_window_seconds(self, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("rolling_window_seconds must be positive and finite")
        self._rolling_window_seconds = float(seconds)
        self._rebuild_window_queues()

    def _record_event(
        self, active_time: float, xp_net_delta: int = 0, cash_gain: int = 0
    ) -> None:
        if xp_net_delta == 0 and cash_gain == 0:
            return
        if self._events and self._events[-1][0] == active_time:
            _, prev_xp, prev_cash = self._events[-1]
            ev = (active_time, prev_xp + xp_net_delta, prev_cash + cash_gain)
            self._events[-1] = ev
            if self._rolling_q and self._rolling_q[-1][0] == active_time:
                self._rolling_q[-1] = ev
            else:
                self._rolling_q.append(ev)
            if self._live_q and self._live_q[-1][0] == active_time:
                self._live_q[-1] = ev
            else:
                self._live_q.append(ev)
        else:
            ev = (active_time, xp_net_delta, cash_gain)
            self._events.append(ev)
            self._rolling_q.append(ev)
            self._live_q.append(ev)
        self._rolling_xp_sum += xp_net_delta
        self._rolling_cash_sum += cash_gain
        self._live_xp_sum += xp_net_delta
        self._live_cash_sum += cash_gain

        max_window = max(self._live_window_seconds, self._rolling_window_seconds)
        max_cutoff = active_time - max_window
        while self._events and self._events[0][0] <= max_cutoff:
            self._events.popleft()
        self._prune_rolling(active_time)
        self._prune_live(active_time)

    def _prune_rolling(self, active_seconds: float) -> None:
        cutoff = active_seconds - self._rolling_window_seconds
        while self._rolling_q and self._rolling_q[0][0] <= cutoff:
            _, xp, cash = self._rolling_q.popleft()
            self._rolling_xp_sum -= xp
            self._rolling_cash_sum -= cash

    def _prune_live(self, active_seconds: float) -> None:
        cutoff = active_seconds - self._live_window_seconds
        while self._live_q and self._live_q[0][0] <= cutoff:
            _, xp, cash = self._live_q.popleft()
            self._live_xp_sum -= xp
            self._live_cash_sum -= cash

    def _window_totals(
        self, active_seconds: float, window_seconds: float
    ) -> tuple[int, int, float]:
        if active_seconds <= 0.0:
            return 0, 0, 0.0
        if window_seconds == self._rolling_window_seconds:
            if active_seconds <= window_seconds:
                return self._rolling_xp_sum, self._rolling_cash_sum, active_seconds
            self._prune_rolling(active_seconds)
            return self._rolling_xp_sum, self._rolling_cash_sum, window_seconds
        if window_seconds == self._live_window_seconds:
            if active_seconds <= window_seconds:
                return self._live_xp_sum, self._live_cash_sum, active_seconds
            self._prune_live(active_seconds)
            return self._live_xp_sum, self._live_cash_sum, window_seconds
        if active_seconds <= window_seconds:
            xp_sum = sum(ev[1] for ev in self._events)
            cash_sum = sum(ev[2] for ev in self._events)
            return xp_sum, cash_sum, active_seconds
        cutoff = active_seconds - window_seconds
        xp_sum = sum(ev[1] for ev in self._events if ev[0] > cutoff)
        cash_sum = sum(ev[2] for ev in self._events if ev[0] > cutoff)
        return xp_sum, cash_sum, window_seconds

    def _rolling_totals(self, active_seconds: float) -> tuple[int, int, float]:
        return self._window_totals(active_seconds, self._rolling_window_seconds)

    @_synchronized
    def ingest_xp(
        self, reading: XpReading, timestamp: Optional[float] = None
    ) -> SessionSnapshot:
        now = time.time() if timestamp is None else float(timestamp)
        if self._started_at is None:
            self.start(now)
        if self._is_paused:
            return self.snapshot(now)

        active_now = self._active_seconds_at(now)
        if self._last_xp is None:
            self._start_level = reading.level
            self._last_xp = reading
            return self.snapshot(now)

        if reading.level == self._last_xp.level:
            self._pending_level = None
            delta = reading.current_xp - self._last_xp.current_xp
            if -reading.precision_step < delta < 0:
                # '5,117K' after an exact 5,117,625 is display rounding, not XP loss.
                self._pending_xp_drop = None
            elif delta >= 0:
                self._pending_xp_drop = None
                self._xp_gained += delta
                self._record_event(active_now, xp_net_delta=delta)
                self._last_xp = reading
            else:
                self._handle_xp_drop(reading, active_now)
        else:
            self._handle_level_change(reading, active_now)

        return self.snapshot(now)

    def _handle_level_change(self, reading: XpReading, active_now: float) -> None:
        assert self._last_xp is not None
        last = self._last_xp
        is_next_level = reading.level == last.level + 1
        # XP restarts on level-up; a new level with XP still climbing is usually a misread digit.
        xp_restarted = reading.current_xp < last.current_xp
        if not (is_next_level and xp_restarted) and self._pending_level != reading.level:
            self._pending_level = reading.level
            return

        self._pending_level = None
        self._pending_xp_drop = None
        if is_next_level and (xp_restarted or reading.target_xp != last.target_xp):
            # Banked XP was already counted, so this goes to ~0 when levelling up with it.
            delta = max(0, last.target_xp - last.current_xp + reading.current_xp)
            self._xp_gained += delta
            self._level_ups += 1
            self._record_event(active_now, xp_net_delta=delta)
        elif not (self._xp_gained or self._xp_lost or self._level_ups):
            self._start_level = reading.level
        self._last_xp = reading

    def _handle_xp_drop(self, reading: XpReading, active_now: float) -> None:
        assert self._last_xp is not None
        if self._pending_xp_drop is None:
            self._pending_xp_drop = reading
            return

        # Allow small rounding/post-death kill deltas while rejecting unrelated OCR glitches.
        tolerance = max(
            reading.precision_step,
            self._pending_xp_drop.precision_step,
            int(0.02 * max(self._last_xp.target_xp, 1)),
        )
        if abs(reading.current_xp - self._pending_xp_drop.current_xp) > tolerance:
            self._pending_xp_drop = reading
            return

        if reading.current_xp > self._pending_xp_drop.current_xp:
            loss = self._last_xp.current_xp - self._pending_xp_drop.current_xp
            post_gain = reading.current_xp - self._pending_xp_drop.current_xp
            self._xp_lost += loss
            self._xp_gained += post_gain
            self._record_event(active_now, xp_net_delta=post_gain - loss)
        else:
            loss = self._last_xp.current_xp - reading.current_xp
            self._xp_lost += loss
            self._record_event(active_now, xp_net_delta=-loss)

        self._deaths += 1
        self._last_xp = reading
        self._pending_xp_drop = None

    @_synchronized
    def ingest_cash(
        self, reading: CashReading | int, timestamp: Optional[float] = None
    ) -> SessionSnapshot:
        now = time.time() if timestamp is None else float(timestamp)
        if self._started_at is None:
            self.start(now)
        if self._is_paused:
            return self.snapshot(now)

        amount = reading.amount if isinstance(reading, CashReading) else int(reading)
        if amount < 0:
            return self.snapshot(now)

        active_now = self._active_seconds_at(now)
        if self._last_cash is None:
            self._last_cash = amount
            return self.snapshot(now)

        delta = amount - self._last_cash
        if delta >= 0:
            self._pending_cash_drop = None
            if self._is_unconfirmed_cash_jump(amount, delta):
                return self.snapshot(now)
            if delta > 0:
                self._cash_gained += delta
                self._record_event(active_now, cash_gain=delta)
            self._last_cash = amount
        else:
            self._pending_cash_jump = None
            self._handle_cash_drop(amount, active_now)

        return self.snapshot(now)

    def _is_unconfirmed_cash_jump(self, amount: int, delta: int) -> bool:
        assert self._last_cash is not None
        pending = self._pending_cash_jump
        self._pending_cash_jump = None
        if delta <= max(_CASH_JUMP_MIN, int(_CASH_JUMP_FRACTION * self._last_cash)):
            return False
        if pending is not None and abs(amount - pending) <= max(1_000, int(0.05 * pending)):
            return False
        self._pending_cash_jump = amount
        return True

    def _handle_cash_drop(self, amount: int, active_now: float) -> None:
        assert self._last_cash is not None
        if self._pending_cash_drop is None:
            self._pending_cash_drop = amount
            return

        # Require two consistent lower readings before accepting banking/spending drops.
        tolerance = max(100, int(0.05 * max(self._last_cash, 1)))
        if abs(amount - self._pending_cash_drop) > tolerance:
            self._pending_cash_drop = amount
            return

        if amount > self._pending_cash_drop:
            post_gain = amount - self._pending_cash_drop
            self._cash_gained += post_gain
            self._record_event(active_now, cash_gain=post_gain)

        self._last_cash = amount
        self._pending_cash_drop = None

    @_synchronized
    def ingest_outpost_sidebar(
        self, reading: OutpostSidebarReading, timestamp: Optional[float] = None
    ) -> SessionSnapshot:
        now = time.time() if timestamp is None else float(timestamp)
        if self._started_at is None:
            self.start(now)
        if self._is_paused:
            return self.snapshot(now)
        self.observe_boost(
            reading.boost_multiplier if reading.exp_boost_percent > 0 else None
        )
        xp_reading = reading.to_xp_reading()
        if xp_reading is not None:
            self.ingest_xp(xp_reading, timestamp=now)
        if reading.cash is not None:
            self.ingest_cash(
                CashReading(amount=reading.cash, raw_text=reading.raw_text),
                timestamp=now,
            )
        return self.snapshot(now)

    @_synchronized
    def record_loot(
        self,
        scrap_value: int = 0,
        market_value: int = 0,
        timestamp: Optional[float] = None,
    ) -> SessionSnapshot:
        now = time.time() if timestamp is None else float(timestamp)
        if self._started_at is None:
            self.start(now)
        if not self._is_paused:
            self._loot_scrap_total += max(0, int(scrap_value))
            self._loot_market_total += max(0, int(market_value))
        return self.snapshot(now)

    @_synchronized
    def to_session_record(
        self,
        ended_at: Optional[float] = None,
        tag: str = "",
        notes: str = "",
        session_id: Optional[int] = None,
        snapshot: Optional[SessionSnapshot] = None,
    ) -> SessionRecord:
        now = time.time() if ended_at is None else float(ended_at)
        snap = snapshot if snapshot is not None else self.snapshot(now)
        started_at = snap.started_at if snap.started_at is not None else now
        return SessionRecord(
            id=session_id,
            started_at=started_at,
            ended_at=ended_at,
            active_seconds=snap.active_seconds,
            tag=tag,
            notes=notes,
            start_level=self._start_level,
            end_level=snap.level,
            xp_gained=snap.xp_gained,
            xp_lost=snap.xp_lost,
            net_xp=snap.net_xp,
            deaths=snap.deaths,
            level_ups=snap.level_ups,
            boost_multiplier=snap.boost_multiplier,
            session_xp_per_hour=snap.session_xp_per_hour,
            base_xp_per_hour=snap.base_xp_per_hour,
            cash_gained=snap.cash_gained,
            session_cash_per_hour=snap.session_cash_per_hour,
            loot_scrap_total=snap.loot_scrap_total,
            loot_market_total=snap.loot_market_total,
        )

    @_synchronized
    def to_sample_record(
        self,
        session_id: int,
        timestamp: Optional[float] = None,
        snapshot: Optional[SessionSnapshot] = None,
    ) -> SampleRecord:
        now = time.time() if timestamp is None else float(timestamp)
        snap = snapshot if snapshot is not None else self.snapshot(now)
        return SampleRecord(
            session_id=session_id,
            timestamp=now,
            active_seconds=snap.active_seconds,
            level=snap.level,
            current_xp=snap.current_xp,
            target_xp=snap.target_xp,
            xp_gained=snap.xp_gained,
            xp_lost=snap.xp_lost,
            net_xp=snap.net_xp,
            session_xp_per_hour=snap.session_xp_per_hour,
            rolling_xp_per_hour=snap.rolling_xp_per_hour,
            cash=snap.current_cash,
            cash_gained=snap.cash_gained,
            session_cash_per_hour=snap.session_cash_per_hour,
            rolling_cash_per_hour=snap.rolling_cash_per_hour,
        )

    @_synchronized
    def snapshot(self, timestamp: Optional[float] = None) -> SessionSnapshot:
        now = time.time() if timestamp is None else float(timestamp)
        active_seconds = self._active_seconds_at(now)
        net_xp = self._xp_gained - self._xp_lost

        if active_seconds > 0.0:
            active_hours = active_seconds / 3600.0
            session_xp_per_hour = net_xp / active_hours
            session_cash_per_hour = self._cash_gained / active_hours
            rolling_xp_sum, rolling_cash_sum, window_span = self._window_totals(
                active_seconds, self._rolling_window_seconds
            )
            window_hours = window_span / 3600.0
            rolling_xp_per_hour = rolling_xp_sum / window_hours
            rolling_cash_per_hour = rolling_cash_sum / window_hours

            live_xp_sum, live_cash_sum, live_span = self._window_totals(
                active_seconds, self._live_window_seconds
            )
            live_hours = live_span / 3600.0
            live_xp_per_hour = live_xp_sum / live_hours
            live_cash_per_hour = live_cash_sum / live_hours
        else:
            session_xp_per_hour = 0.0
            session_cash_per_hour = 0.0
            rolling_xp_per_hour = 0.0
            rolling_cash_per_hour = 0.0
            live_xp_per_hour = 0.0
            live_cash_per_hour = 0.0

        base_xp_per_hour = session_xp_per_hour / self._boost_multiplier
        rolling_base_xp_per_hour = rolling_xp_per_hour / self._boost_multiplier
        live_base_xp_per_hour = live_xp_per_hour / self._boost_multiplier

        level_up_eta_seconds: Optional[float] = None
        if self._last_xp is not None and self._last_xp.current_xp >= self._last_xp.target_xp:
            level_up_eta_seconds = 0.0
        elif self._last_xp is not None and session_xp_per_hour > 0.0:
            remaining_xp = self._last_xp.target_xp - self._last_xp.current_xp
            level_up_eta_seconds = (remaining_xp / session_xp_per_hour) * 3600.0

        return SessionSnapshot(
            started_at=self._started_at,
            active_seconds=active_seconds,
            is_paused=self._is_paused,
            level=self._last_xp.level if self._last_xp else None,
            current_xp=self._last_xp.current_xp if self._last_xp else None,
            target_xp=self._last_xp.target_xp if self._last_xp else None,
            xp_gained=self._xp_gained,
            xp_lost=self._xp_lost,
            net_xp=net_xp,
            deaths=self._deaths,
            level_ups=self._level_ups,
            boost_multiplier=self._boost_multiplier,
            session_xp_per_hour=session_xp_per_hour,
            rolling_xp_per_hour=rolling_xp_per_hour,
            base_xp_per_hour=base_xp_per_hour,
            rolling_base_xp_per_hour=rolling_base_xp_per_hour,
            level_up_eta_seconds=level_up_eta_seconds,
            current_cash=self._last_cash,
            cash_gained=self._cash_gained,
            session_cash_per_hour=session_cash_per_hour,
            rolling_cash_per_hour=rolling_cash_per_hour,
            loot_scrap_total=self._loot_scrap_total,
            loot_market_total=self._loot_market_total,
            live_xp_per_hour=live_xp_per_hour,
            live_base_xp_per_hour=live_base_xp_per_hour,
            live_cash_per_hour=live_cash_per_hour,
            live_window_seconds=self._live_window_seconds,
            rolling_window_seconds=self._rolling_window_seconds,
        )
