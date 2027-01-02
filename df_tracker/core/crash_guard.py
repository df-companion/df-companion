from __future__ import annotations

from dataclasses import dataclass
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
import traceback
from typing import Any, Callable, Optional, TextIO

from df_tracker.core.diagnostics import sanitize_text

LOG_FILENAME = "df_companion.log"
NATIVE_CRASH_FILENAME = "crash_native.log"
MAX_LOG_BYTES = 512 * 1024
LOG_BACKUP_COUNT = 3


_HOOK_LOCK = threading.Lock()
_HOOK_STACK: list[CrashGuardHandle] = []


@dataclass
class CrashGuardHandle:
    log_path: Path
    logger: logging.Logger
    _handler: RotatingFileHandler
    _prev_sys_hook: Any
    _prev_thread_hook: Any
    _fault_file: Optional[TextIO]
    _sys_hook: Any = None
    _thread_hook: Any = None
    _installed: bool = True

    def uninstall(self) -> None:
        if not self._installed:
            return
        self._installed = False
        with _HOOK_LOCK:
            if self in _HOOK_STACK:
                idx = _HOOK_STACK.index(self)
                is_top = idx == len(_HOOK_STACK) - 1
                _HOOK_STACK.pop(idx)
                if is_top:
                    if sys.excepthook is self._sys_hook:
                        sys.excepthook = self._prev_sys_hook
                    if (
                        hasattr(threading, "excepthook")
                        and threading.excepthook is self._thread_hook
                    ):
                        threading.excepthook = self._prev_thread_hook
                elif idx < len(_HOOK_STACK):
                    _HOOK_STACK[idx]._prev_sys_hook = self._prev_sys_hook
                    _HOOK_STACK[idx]._prev_thread_hook = self._prev_thread_hook
            else:
                if sys.excepthook is self._sys_hook:
                    sys.excepthook = self._prev_sys_hook
                if (
                    hasattr(threading, "excepthook")
                    and threading.excepthook is self._thread_hook
                ):
                    threading.excepthook = self._prev_thread_hook
        if self._fault_file is not None:
            try:
                faulthandler.disable()
            except Exception:
                pass
            try:
                self._fault_file.close()
            except Exception:
                pass
            self._fault_file = None
        try:
            self.logger.removeHandler(self._handler)
            self._handler.close()
        except Exception:
            pass


def install_crash_handlers(
    log_dir: Path | str,
    *,
    on_error: Optional[Callable[[str], None]] = None,
    enable_faulthandler: bool = True,
) -> CrashGuardHandle:
    """Install rotating sanitized file logging and global exception hooks."""
    target_dir = Path(log_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / LOG_FILENAME

    logger = logging.getLogger(f"df_companion.crash.{id(target_dir)}")
    logger.setLevel(logging.ERROR)
    logger.propagate = False

    handler = RotatingFileHandler(
        log_path,
        maxBytes=MAX_LOG_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    )
    logger.addHandler(handler)

    fault_file: Optional[TextIO] = None
    if enable_faulthandler:
        try:
            fault_file = open(
                target_dir / NATIVE_CRASH_FILENAME, "a", encoding="utf-8"
            )
            faulthandler.enable(file=fault_file, all_threads=True)
        except Exception:
            if fault_file is not None:
                try:
                    fault_file.close()
                except Exception:
                    pass
                fault_file = None

    prev_sys_hook = sys.excepthook
    prev_thread_hook = getattr(threading, "excepthook", None)

    def _format_and_record(prefix: str, exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        raw_tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        clean_tb = sanitize_text(raw_tb).strip()
        logger.error("%s\n%s", prefix, clean_tb)
        handler.flush()
        if on_error is not None:
            summary = sanitize_text(
                f"{prefix}: {getattr(exc_type, '__name__', exc_type)}: {exc_value}"
            )[:300]
            try:
                on_error(summary)
            except Exception:
                pass

    handle_ref: list[CrashGuardHandle] = []

    def _sys_hook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        _format_and_record("Unhandled exception", exc_type, exc_value, exc_tb)
        target = handle_ref[0]._prev_sys_hook if handle_ref else prev_sys_hook
        if target is not None:
            target(exc_type, exc_value, exc_tb)

    def _thread_hook(args: Any) -> None:
        thread_name = getattr(getattr(args, "thread", None), "name", "worker")
        _format_and_record(
            f"Unhandled thread exception ({thread_name})",
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
        )
        target = handle_ref[0]._prev_thread_hook if handle_ref else prev_thread_hook
        if target is not None:
            target(args)

    handle = CrashGuardHandle(
        log_path=log_path,
        logger=logger,
        _handler=handler,
        _prev_sys_hook=prev_sys_hook,
        _prev_thread_hook=prev_thread_hook,
        _fault_file=fault_file,
        _sys_hook=_sys_hook,
        _thread_hook=_thread_hook,
    )
    handle_ref.append(handle)
    with _HOOK_LOCK:
        handle._prev_sys_hook = sys.excepthook
        handle._prev_thread_hook = getattr(threading, "excepthook", None)
        _HOOK_STACK.append(handle)
        sys.excepthook = _sys_hook
        if hasattr(threading, "excepthook"):
            threading.excepthook = _thread_hook
    return handle
