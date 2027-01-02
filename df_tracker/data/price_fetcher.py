from __future__ import annotations

import queue
import threading
import time
from typing import Callable, Optional

from df_tracker.data.database import Database
from df_tracker.data.market_client import DFProfilerMarketClient, HttpTransport

_PriceKey = tuple[str, str]


class BackgroundPriceFetcher:
    """Runs every marketplace request on one thread so lookups never block the caller."""

    def __init__(
        self,
        db_path: str,
        *,
        on_price: Callable[[], None],
        transport: Optional[HttpTransport] = None,
        clock: Callable[[], float] = time.time,
        retry_after_seconds: float = 1800.0,
    ) -> None:
        self._db_path = db_path
        self._on_price = on_price
        self._transport = transport
        self._clock = clock
        self._retry_after = float(retry_after_seconds)
        self._queue: queue.Queue[Optional[tuple[_PriceKey, bool]]] = queue.Queue()
        self._lock = threading.Lock()
        self._requested_at: dict[_PriceKey, float] = {}
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def request(self, item_name: str, trade_zone: str, *, force: bool = False) -> None:
        key = (item_name, trade_zone)
        now = self._clock()
        with self._lock:
            if self._stop_event.is_set():
                return
            # Unlisted items never reach the price cache, so remember attempts to avoid re-asking on every recalculation.
            last = self._requested_at.get(key)
            if not force and last is not None and now - last < self._retry_after:
                return
            self._requested_at[key] = now
            self._queue.put((key, force))
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="df-tracker-prices", daemon=True
                )
                self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
        self._queue.put(None)
        if thread is not None:
            thread.join(timeout=timeout)

    def _forget(self, key: _PriceKey) -> None:
        with self._lock:
            self._requested_at.pop(key, None)

    def _run(self) -> None:
        # sqlite3 connections are bound to their creating thread, so the worker opens its own.
        db = Database(self._db_path)
        try:
            # One client for all zones keeps the 1.5s DFProfiler spacing global.
            client = DFProfilerMarketClient(
                db=db,
                transport=self._transport,
                clock=self._clock,
                sleep_fn=lambda seconds: self._stop_event.wait(seconds),
            )
            while not self._stop_event.is_set():
                job = self._queue.get()
                if job is None:
                    break
                key, force = job
                try:
                    self._fetch(client, key, force)
                except Exception:
                    self._forget(key)
        finally:
            db.close()

    def _fetch(
        self, client: DFProfilerMarketClient, key: _PriceKey, force: bool
    ) -> None:
        if client.is_in_cooldown():
            self._forget(key)
            return
        item_name, trade_zone = key
        record = client.lookup_price(
            item_name, trade_zone=trade_zone, force_refresh=force
        )
        if client.is_in_cooldown():
            self._forget(key)
        elif record is not None and not self._stop_event.is_set():
            try:
                self._on_price()
            except Exception:
                return
