from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
from typing import Callable, Mapping, Optional, Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal
from PySide6.QtGui import QGuiApplication

from df_tracker.capture.win32_window import virtual_key_code

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312

HOTKEY_ACTION_ORDER: tuple[str, ...] = (
    "toggle_overlay",
    "minimize_overlay",
    "toggle_dashboard",
    "toggle_pause",
    "toggle_lock",
    "manual_loot",
    "loot_pass",
    "loot_fail",
)

HOTKEY_ACTION_LABELS: dict[str, str] = {
    "toggle_overlay": "Toggle Mini Overlay",
    "minimize_overlay": "Minimize / Expand Overlay",
    "toggle_dashboard": "Toggle Dashboard",
    "toggle_pause": "Pause / Resume Session",
    "toggle_lock": "Lock / Unlock Overlay",
    "manual_loot": "Manual Loot Snapshot",
    "loot_pass": "Mark Last Loot Pass",
    "loot_fail": "Mark Last Loot Fail (Remove)",
}

DEFAULT_HOTKEYS: dict[str, str] = {
    "toggle_overlay": "Alt+Shift+O",
    "minimize_overlay": "Alt+Shift+M",
    "toggle_dashboard": "Alt+Shift+D",
    "toggle_pause": "Alt+Shift+P",
    "toggle_lock": "Alt+Shift+L",
    "manual_loot": "Alt+Shift+F",
    "loot_pass": "Alt+Shift+Y",
    "loot_fail": "Alt+Shift+N",
}

# Windows swallows a registered hotkey everywhere, so the old default blocked typing a capital F.
RETIRED_DEFAULT_HOTKEYS: dict[str, str] = {"manual_loot": "Shift+F"}

_MODIFIER_TOKENS: dict[str, int] = {
    "ALT": MOD_ALT,
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
    "META": MOD_WIN,
    "SUPER": MOD_WIN,
}


class HotkeyBackend(Protocol):
    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool: ...

    def unregister_hotkey(self, hotkey_id: int) -> bool: ...


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _POINT),
    ]


class CtypesHotkeyBackend:
    def __init__(self) -> None:
        self._user32 = (
            ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        )
        if self._user32 is not None:
            self._user32.RegisterHotKey.argtypes = [
                wintypes.HWND,
                ctypes.c_int,
                wintypes.UINT,
                wintypes.UINT,
            ]
            self._user32.RegisterHotKey.restype = wintypes.BOOL
            self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            self._user32.UnregisterHotKey.restype = wintypes.BOOL

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        if self._user32 is None:
            return False
        try:
            return bool(self._user32.RegisterHotKey(None, int(hotkey_id), int(modifiers), int(vk)))
        except Exception:
            return False

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        if self._user32 is None:
            return False
        try:
            return bool(self._user32.UnregisterHotKey(None, int(hotkey_id)))
        except Exception:
            return False


class NoOpHotkeyBackend:
    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        return False

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        return True


def parse_hotkey_string(combo: str) -> tuple[int, int]:
    raw = str(combo or "").strip()
    if not raw:
        raise ValueError("Hotkey combination must not be empty")

    tokens = [part.strip().upper() for part in raw.split("+") if part.strip()]
    if not tokens:
        raise ValueError(f"Invalid hotkey combination: {combo!r}")

    modifiers = 0
    key_token: Optional[str] = None
    for token in tokens:
        if token in _MODIFIER_TOKENS:
            modifiers |= _MODIFIER_TOKENS[token]
        else:
            if key_token is not None:
                raise ValueError(f"Multiple main keys in hotkey combination: {combo!r}")
            key_token = token

    if key_token is None:
        raise ValueError(f"Missing main key in hotkey combination: {combo!r}")

    vk = virtual_key_code(key_token)
    return modifiers | MOD_NOREPEAT, vk


class _Win32HotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey_id: Callable[[int], bool]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, event_type, message) -> tuple[bool, int]:
        if sys.platform != "win32":
            return False, 0
        if event_type not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        try:
            msg_ptr = ctypes.cast(int(message), ctypes.POINTER(_MSG))
            msg = msg_ptr.contents
            if int(msg.message) == WM_HOTKEY:
                handled = self._on_hotkey_id(int(msg.wParam))
                return handled, 0
        except Exception:
            return False, 0
        return False, 0


class GlobalHotkeyManager(QObject):
    hotkey_triggered = Signal(str)

    def __init__(
        self,
        *,
        backend: Optional[HotkeyBackend] = None,
        install_native_filter: bool = True,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        is_offscreen = QGuiApplication.platformName().lower() == "offscreen"
        if backend is not None:
            self._backend = backend
        elif sys.platform == "win32" and not is_offscreen:
            self._backend = CtypesHotkeyBackend()
        else:
            self._backend = NoOpHotkeyBackend()

        self._id_to_action: dict[int, str] = {}
        self._action_to_id: dict[str, int] = {}
        self._bindings: dict[str, str] = {}
        self._failed_actions: list[str] = []
        self._next_id = 0x4446  # Base Win32 hotkey ID ("DF").
        self._event_filter: Optional[_Win32HotkeyEventFilter] = None

        if install_native_filter and sys.platform == "win32" and not is_offscreen:
            app = QCoreApplication.instance()
            if app is not None:
                self._event_filter = _Win32HotkeyEventFilter(self.dispatch_hotkey_id)
                app.installNativeEventFilter(self._event_filter)

    @property
    def bindings(self) -> dict[str, str]:
        return dict(self._bindings)

    @property
    def failed_actions(self) -> list[str]:
        return list(self._failed_actions)

    def hotkey_id_for_action(self, action: str) -> Optional[int]:
        return self._action_to_id.get(action)

    def register_bindings(self, bindings: Mapping[str, str]) -> dict[str, bool]:
        self.unregister_all()
        results: dict[str, bool] = {}
        self._failed_actions.clear()

        for action, combo in bindings.items():
            cleaned_combo = str(combo or "").strip()
            self._bindings[action] = cleaned_combo
            if not cleaned_combo:
                results[action] = False
                self._failed_actions.append(action)
                continue
            try:
                modifiers, vk = parse_hotkey_string(cleaned_combo)
            except ValueError:
                results[action] = False
                self._failed_actions.append(action)
                continue

            hotkey_id = self._next_id
            self._next_id += 1
            ok = False
            try:
                ok = bool(self._backend.register_hotkey(hotkey_id, modifiers, vk))
            except Exception:
                ok = False

            results[action] = ok
            if ok:
                self._id_to_action[hotkey_id] = action
                self._action_to_id[action] = hotkey_id
            else:
                self._failed_actions.append(action)

        return results

    def dispatch_hotkey_id(self, hotkey_id: int) -> bool:
        action = self._id_to_action.get(int(hotkey_id))
        if action is None:
            return False
        self.hotkey_triggered.emit(action)
        return True

    def unregister_all(self) -> None:
        for hotkey_id in list(self._id_to_action.keys()):
            try:
                self._backend.unregister_hotkey(hotkey_id)
            except Exception:
                pass
        self._id_to_action.clear()
        self._action_to_id.clear()

    def close(self) -> None:
        self.unregister_all()
        if self._event_filter is not None:
            app = QCoreApplication.instance()
            if app is not None:
                try:
                    app.removeNativeEventFilter(self._event_filter)
                except Exception:
                    pass
            self._event_filter = None


_ALERT_SEQUENCES: dict[str, tuple[tuple[int, int], ...]] = {
    "5m": ((660, 120),),
    "1m": ((880, 110), (880, 110)),
    "expired": ((988, 130), (784, 130), (1175, 220)),
    "test": ((784, 100), (1047, 150)),
}


def _default_windows_beep(freq_hz: int, duration_ms: int) -> None:
    if sys.platform != "win32":
        return
    if QGuiApplication.platformName().lower() == "offscreen":
        return
    try:
        import winsound

        winsound.Beep(max(37, min(32767, int(freq_hz))), max(20, int(duration_ms)))
    except Exception:
        pass


class AlertAudioPlayer:
    def __init__(
        self,
        *,
        muted: bool = False,
        beep_fn: Optional[Callable[[int, int], None]] = None,
        async_playback: bool = True,
    ) -> None:
        self._muted = bool(muted)
        self._beep_fn = beep_fn or _default_windows_beep
        self._async = bool(async_playback)

    @property
    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    def play_alert(self, level: str = "test") -> bool:
        if self._muted:
            return False
        tones = _ALERT_SEQUENCES.get(str(level).strip().lower(), _ALERT_SEQUENCES["test"])

        def _play() -> None:
            for freq, dur in tones:
                try:
                    self._beep_fn(freq, dur)
                except Exception:
                    return

        if self._async:
            thread = threading.Thread(target=_play, name="df-tracker-chime", daemon=True)
            thread.start()
        else:
            _play()
        return True
