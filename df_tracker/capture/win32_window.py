from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Iterable, Optional, Protocol, Sequence, Union

GWL_STYLE = -16
GWL_EXSTYLE = -20

WS_BORDER = 0x00800000
WS_DLGFRAME = 0x00400000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_POPUP = 0x80000000

BORDERLESS_STRIP_MASK = (
    WS_CAPTION
    | WS_THICKFRAME
    | WS_MINIMIZEBOX
    | WS_MAXIMIZEBOX
    | WS_SYSMENU
    | WS_BORDER
    | WS_DLGFRAME
)

WS_EX_DLGMODALFRAME = 0x00000001
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_WINDOWEDGE = 0x00000100
WS_EX_CLIENTEDGE = 0x00000200
WS_EX_STATICEDGE = 0x00020000
WS_EX_LAYERED = 0x00080000

BORDERLESS_EX_STRIP_MASK = (
    WS_EX_DLGMODALFRAME | WS_EX_CLIENTEDGE | WS_EX_STATICEDGE | WS_EX_WINDOWEDGE
)

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200

MONITOR_DEFAULTTONEAREST = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

VK_LBUTTON = 0x01
VK_E = 0x45
VK_F = 0x46
VK_T = 0x54

_NAMED_VIRTUAL_KEYS: dict[str, int] = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "SHIFT": 0x10,
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "ALT": 0x12,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "F1": 0x70,
    "F2": 0x71,
    "F3": 0x72,
    "F4": 0x73,
    "F5": 0x74,
    "F6": 0x75,
    "F7": 0x76,
    "F8": 0x77,
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
    "F12": 0x7B,
}

DEFAULT_TITLE_PATTERNS: tuple[str, ...] = ("dead frontier",)
DEFAULT_PROCESS_PATTERNS: tuple[str, ...] = (
    "deadfrontier",
    "dead frontier",
    "dfstandalone",
    "df_standalone",
    "dfclient",
)
DEFAULT_EXCLUDE_TITLE_PATTERNS: tuple[str, ...] = ("df companion", "df tracker")

# Forum, wiki and market pages carry "Dead Frontier" in their titles, so a title alone
# must never select one of these apps as the game.
NON_GAME_PROCESSES: frozenset[str] = frozenset(
    {
        "applicationframehost",
        "brave",
        "chrome",
        "chromium",
        "code",
        "cursor",
        "discord",
        "explorer",
        "firefox",
        "librewolf",
        "msedge",
        "notepad",
        "obs64",
        "opera",
        "steam",
        "steamwebhelper",
        "vivaldi",
        "windowsterminal",
        "zen",
    }
)


def virtual_key_code(key: Union[str, int]) -> int:
    if isinstance(key, bool):
        raise TypeError("Boolean is not a valid virtual key code")
    if isinstance(key, int):
        if not (0 < key <= 0xFF):
            raise ValueError(f"Virtual key code out of range: {key}")
        return key
    token = key.strip().upper()
    if not token:
        raise ValueError("Virtual key must not be empty")
    if token.startswith("0X"):
        return virtual_key_code(int(token, 16))
    if token in _NAMED_VIRTUAL_KEYS:
        return _NAMED_VIRTUAL_KEYS[token]
    if len(token) == 1 and ("A" <= token <= "Z" or "0" <= token <= "9"):
        return ord(token)
    raise ValueError(f"Unsupported virtual key specifier: {key!r}")


@dataclass(frozen=True)
class WindowRect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def is_valid(self) -> bool:
        return self.width > 0 and self.height > 0

    def to_mss_monitor(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    process_name: str
    pid: int
    client_rect: WindowRect
    window_rect: WindowRect
    is_foreground: bool
    is_visible: bool = True


@dataclass(frozen=True)
class SavedWindowStyle:
    hwnd: int
    style: int
    ex_style: int
    window_rect: WindowRect


class Win32Backend(Protocol):
    def enum_windows(self) -> list[int]: ...

    def is_window(self, hwnd: int) -> bool: ...

    def is_window_visible(self, hwnd: int) -> bool: ...

    def get_window_text(self, hwnd: int) -> str: ...

    def get_window_pid(self, hwnd: int) -> int: ...

    def get_process_name(self, pid: int) -> str: ...

    def get_client_rect_screen(self, hwnd: int) -> Optional[WindowRect]: ...

    def get_window_rect(self, hwnd: int) -> Optional[WindowRect]: ...

    def get_foreground_window(self) -> int: ...

    def get_window_long(self, hwnd: int, index: int) -> int: ...

    def set_window_long(self, hwnd: int, index: int, value: int) -> int: ...

    def set_window_pos(
        self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
    ) -> bool: ...

    def get_monitor_rect_for_window(self, hwnd: int) -> Optional[WindowRect]: ...

    def is_key_down(self, vk_code: int) -> bool: ...

    def get_cursor_pos(self) -> tuple[int, int]: ...


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class CtypesWin32Backend:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("CtypesWin32Backend is only supported on Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._enum_proc_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
        )
        self._user32.EnumWindows.argtypes = [self._enum_proc_type, wintypes.LPARAM]
        self._user32.EnumWindows.restype = wintypes.BOOL

        # 64-bit Windows uses GetWindowLongPtrW/SetWindowLongPtrW; 32-bit uses GetWindowLongW/SetWindowLongW.
        self._get_window_long = getattr(
            self._user32, "GetWindowLongPtrW", self._user32.GetWindowLongW
        )
        self._get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
        self._get_window_long.restype = ctypes.c_ssize_t

        self._set_window_long = getattr(
            self._user32, "SetWindowLongPtrW", self._user32.SetWindowLongW
        )
        self._set_window_long.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_ssize_t,
        ]
        self._set_window_long.restype = ctypes.c_ssize_t

        self._user32.IsWindow.argtypes = [wintypes.HWND]
        self._user32.IsWindow.restype = wintypes.BOOL

        self._user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self._user32.IsWindowVisible.restype = wintypes.BOOL

        self._user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self._user32.GetWindowTextLengthW.restype = ctypes.c_int

        self._user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        self._user32.GetWindowTextW.restype = ctypes.c_int

        self._user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        self._user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        self._user32.GetClientRect.restype = wintypes.BOOL

        self._user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
        self._user32.ClientToScreen.restype = wintypes.BOOL

        self._user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        self._user32.GetWindowRect.restype = wintypes.BOOL

        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND

        self._user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        self._user32.SetWindowPos.restype = wintypes.BOOL

        self._user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self._user32.MonitorFromWindow.restype = wintypes.HMONITOR

        self._user32.GetMonitorInfoW.argtypes = [
            wintypes.HMONITOR,
            ctypes.POINTER(_MONITORINFO),
        ]
        self._user32.GetMonitorInfoW.restype = wintypes.BOOL

        self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self._user32.GetAsyncKeyState.restype = ctypes.c_short

        self._kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        self._kernel32.OpenProcess.restype = wintypes.HANDLE

        self._kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

    def enum_windows(self) -> list[int]:
        hwnds: list[int] = []

        def _callback(hwnd: int, _lparam: int) -> bool:
            hwnds.append(int(hwnd))
            return True

        cb = self._enum_proc_type(_callback)
        self._user32.EnumWindows(cb, 0)
        return hwnds

    def is_window(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindow(hwnd))

    def is_window_visible(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindowVisible(hwnd))

    def get_window_text(self, hwnd: int) -> str:
        length = self._user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def get_window_pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def get_process_name(self, pid: int) -> str:
        if pid <= 0:
            return ""
        handle = self._kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not self._kernel32.QueryFullProcessImageNameW(
                handle, 0, buf, ctypes.byref(size)
            ):
                return ""
            return Path(buf.value).name
        finally:
            self._kernel32.CloseHandle(handle)

    def get_client_rect_screen(self, hwnd: int) -> Optional[WindowRect]:
        rect = _RECT()
        if not self._user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        top_left = _POINT(rect.left, rect.top)
        bottom_right = _POINT(rect.right, rect.bottom)
        if not self._user32.ClientToScreen(hwnd, ctypes.byref(top_left)):
            return None
        if not self._user32.ClientToScreen(hwnd, ctypes.byref(bottom_right)):
            return None
        return WindowRect(
            left=int(top_left.x),
            top=int(top_left.y),
            right=int(bottom_right.x),
            bottom=int(bottom_right.y),
        )

    def get_window_rect(self, hwnd: int) -> Optional[WindowRect]:
        rect = _RECT()
        if not self._user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return WindowRect(
            left=int(rect.left),
            top=int(rect.top),
            right=int(rect.right),
            bottom=int(rect.bottom),
        )

    def get_foreground_window(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def get_window_long(self, hwnd: int, index: int) -> int:
        return int(self._get_window_long(hwnd, index))

    def set_window_long(self, hwnd: int, index: int, value: int) -> int:
        return int(self._set_window_long(hwnd, index, value))

    def set_window_pos(
        self, hwnd: int, x: int, y: int, width: int, height: int, flags: int
    ) -> bool:
        return bool(self._user32.SetWindowPos(hwnd, 0, x, y, width, height, flags))

    def get_monitor_rect_for_window(self, hwnd: int) -> Optional[WindowRect]:
        hmon = self._user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not self._user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        rc = info.rcMonitor
        return WindowRect(
            left=int(rc.left),
            top=int(rc.top),
            right=int(rc.right),
            bottom=int(rc.bottom),
        )

    def is_key_down(self, vk_code: int) -> bool:
        # High-order bit (0x8000) indicates the key is currently held down.
        return bool(self._user32.GetAsyncKeyState(int(vk_code)) & 0x8000)

    def get_cursor_pos(self) -> tuple[int, int]:
        pt = _POINT()
        if not self._user32.GetCursorPos(ctypes.byref(pt)):
            return (0, 0)
        return (int(pt.x), int(pt.y))


def set_process_below_normal_priority() -> bool:
    """Lower DF Companion priority so Windows always schedules DeadFrontier.exe first."""
    if sys.platform != "win32":
        return False
    try:
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        return bool(
            kernel32.SetPriorityClass(
                kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS
            )
        )
    except Exception:
        return False


class KeyReleasePoller:
    def __init__(
        self,
        backend: Optional[Win32Backend] = None,
        key: Union[str, int] = VK_F,
        require_foreground: bool = False,
    ) -> None:
        self._backend: Win32Backend = backend or CtypesWin32Backend()
        self._vk_code = virtual_key_code(key)
        self._require_foreground = bool(require_foreground)
        self._was_down = False

    @property
    def vk_code(self) -> int:
        return self._vk_code

    def set_key(self, key: Union[str, int]) -> None:
        self._vk_code = virtual_key_code(key)
        self._was_down = False

    def reset(self) -> None:
        self._was_down = False

    def poll(self, is_target_foreground: bool = True) -> bool:
        if self._require_foreground and not is_target_foreground:
            self._was_down = False
            return False
        is_down = bool(self._backend.is_key_down(self._vk_code))
        released = self._was_down and not is_down
        self._was_down = is_down
        return released


class Win32WindowHelper:
    def __init__(
        self,
        backend: Optional[Win32Backend] = None,
        title_patterns: Sequence[str] = DEFAULT_TITLE_PATTERNS,
        process_patterns: Sequence[str] = DEFAULT_PROCESS_PATTERNS,
        exclude_title_patterns: Sequence[str] = DEFAULT_EXCLUDE_TITLE_PATTERNS,
    ) -> None:
        self._backend: Win32Backend = backend or CtypesWin32Backend()
        self._title_patterns = tuple(p.lower() for p in title_patterns if p)
        self._process_patterns = tuple(p.lower() for p in process_patterns if p)
        self._exclude_title_patterns = tuple(
            p.lower() for p in exclude_title_patterns if p
        )
        self._saved_borderless: dict[int, SavedWindowStyle] = {}
        self._cached_game_hwnd: Optional[int] = None

    @property
    def backend(self) -> Win32Backend:
        return self._backend

    def _matches_window(self, title: str, process_name: str) -> bool:
        title_low = title.lower()
        for excluded in self._exclude_title_patterns:
            if excluded in title_low:
                return False

        if self._matches_process(process_name):
            return True
        if process_name.lower().removesuffix(".exe") in NON_GAME_PROCESSES:
            return False
        return any(pat in title_low for pat in self._title_patterns)

    def _matches_process(self, process_name: str) -> bool:
        proc_low = process_name.lower()
        return any(pat in proc_low for pat in self._process_patterns)

    def find_matching_windows(self) -> list[WindowInfo]:
        fg_hwnd = self._backend.get_foreground_window()
        matches: list[WindowInfo] = []
        for hwnd in self._backend.enum_windows():
            try:
                if not self._backend.is_window_visible(hwnd):
                    continue
                title = self._backend.get_window_text(hwnd)
                pid = self._backend.get_window_pid(hwnd)
                process_name = self._backend.get_process_name(pid)
                if not self._matches_window(title, process_name):
                    continue
                client_rect = self._backend.get_client_rect_screen(hwnd)
                window_rect = self._backend.get_window_rect(hwnd)
            except OSError:
                continue
            if client_rect is None or not client_rect.is_valid:
                continue
            if window_rect is None:
                window_rect = client_rect
            matches.append(
                WindowInfo(
                    hwnd=hwnd,
                    title=title,
                    process_name=process_name,
                    pid=pid,
                    client_rect=client_rect,
                    window_rect=window_rect,
                    is_foreground=(hwnd == fg_hwnd),
                    is_visible=True,
                )
            )
        matches.sort(
            key=lambda info: (
                self._matches_process(info.process_name),
                info.is_foreground,
                info.client_rect.area,
            ),
            reverse=True,
        )
        return matches

    def find_game_window(self) -> Optional[WindowInfo]:
        if self._cached_game_hwnd is not None:
            cached = self.get_window_info(self._cached_game_hwnd)
            if (
                cached is not None
                and cached.is_visible
                and self._matches_window(cached.title, cached.process_name)
            ):
                return cached
            self._cached_game_hwnd = None
        matches = self.find_matching_windows()
        if not matches:
            return None
        self._cached_game_hwnd = matches[0].hwnd
        return matches[0]

    def get_window_info(self, hwnd: int) -> Optional[WindowInfo]:
        if not self._backend.is_window(hwnd):
            return None
        client_rect = self._backend.get_client_rect_screen(hwnd)
        if client_rect is None or not client_rect.is_valid:
            return None
        window_rect = self._backend.get_window_rect(hwnd) or client_rect
        pid = self._backend.get_window_pid(hwnd)
        return WindowInfo(
            hwnd=hwnd,
            title=self._backend.get_window_text(hwnd),
            process_name=self._backend.get_process_name(pid),
            pid=pid,
            client_rect=client_rect,
            window_rect=window_rect,
            is_foreground=(hwnd == self._backend.get_foreground_window()),
            is_visible=self._backend.is_window_visible(hwnd),
        )

    def get_client_rect(self, hwnd: int) -> Optional[WindowRect]:
        return self._backend.get_client_rect_screen(hwnd)

    def is_window_foreground(self, hwnd: int) -> bool:
        return hwnd != 0 and self._backend.get_foreground_window() == hwnd

    def is_borderless(self, hwnd: int) -> bool:
        return hwnd in self._saved_borderless

    def enable_borderless(self, hwnd: int) -> bool:
        if not self._backend.is_window(hwnd):
            return False
        if hwnd in self._saved_borderless:
            return True

        current_style = self._backend.get_window_long(hwnd, GWL_STYLE)
        current_ex_style = self._backend.get_window_long(hwnd, GWL_EXSTYLE)
        current_rect = self._backend.get_window_rect(hwnd)
        monitor_rect = self._backend.get_monitor_rect_for_window(hwnd)
        if current_rect is None or monitor_rect is None or not monitor_rect.is_valid:
            return False

        self._saved_borderless[hwnd] = SavedWindowStyle(
            hwnd=hwnd,
            style=current_style,
            ex_style=current_ex_style,
            window_rect=current_rect,
        )

        new_style = (current_style & ~BORDERLESS_STRIP_MASK) | WS_POPUP
        new_ex_style = current_ex_style & ~BORDERLESS_EX_STRIP_MASK
        self._backend.set_window_long(hwnd, GWL_STYLE, new_style)
        self._backend.set_window_long(hwnd, GWL_EXSTYLE, new_ex_style)
        self._backend.set_window_pos(
            hwnd,
            monitor_rect.left,
            monitor_rect.top,
            monitor_rect.width,
            monitor_rect.height,
            SWP_FRAMECHANGED | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_SHOWWINDOW,
        )
        return True

    def restore_borderless(self, hwnd: int) -> bool:
        saved = self._saved_borderless.pop(hwnd, None)
        if saved is None or not self._backend.is_window(hwnd):
            return False
        self._backend.set_window_long(hwnd, GWL_STYLE, saved.style)
        self._backend.set_window_long(hwnd, GWL_EXSTYLE, saved.ex_style)
        self._backend.set_window_pos(
            hwnd,
            saved.window_rect.left,
            saved.window_rect.top,
            saved.window_rect.width,
            saved.window_rect.height,
            SWP_FRAMECHANGED | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_SHOWWINDOW,
        )
        return True

    def toggle_borderless(self, hwnd: int) -> bool:
        if hwnd in self._saved_borderless:
            self.restore_borderless(hwnd)
            return False
        return self.enable_borderless(hwnd)

    def set_click_through(self, hwnd: int, enabled: bool) -> int:
        ex_style = self._backend.get_window_long(hwnd, GWL_EXSTYLE)
        if enabled:
            new_ex_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            # Keep WS_EX_LAYERED intact so translucent overlay opacity remains valid when unlocked.
            new_ex_style = (ex_style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
        self._backend.set_window_long(hwnd, GWL_EXSTYLE, new_ex_style)
        self._backend.set_window_pos(
            hwnd,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return new_ex_style

    def is_click_through(self, hwnd: int) -> bool:
        ex_style = self._backend.get_window_long(hwnd, GWL_EXSTYLE)
        required = WS_EX_TRANSPARENT | WS_EX_LAYERED
        return (ex_style & required) == required

    def create_key_poller(
        self,
        key: Union[str, int] = VK_F,
        require_foreground: bool = False,
    ) -> KeyReleasePoller:
        return KeyReleasePoller(
            backend=self._backend,
            key=key,
            require_foreground=require_foreground,
        )


def enable_dpi_awareness() -> bool:
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # -4 == DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return True
        if hasattr(user32, "SetProcessDPIAware"):
            return bool(user32.SetProcessDPIAware())
    except Exception:
        return False
    return False


def set_app_user_model_id(app_id: str = "DFCompanion.Desktop.App") -> bool:
    """Detach this process from python.exe's taskbar group so Windows uses our window icon."""
    if sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.windll.shell32
        return shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id)) == 0
    except Exception:
        return False


def enable_dark_title_bar(hwnd: int) -> bool:
    """Opt a top-level Win32 window into the dark DWM title bar on Windows 10/11."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        enabled = ctypes.c_int(1)
        for attr in (20, 19):
            hr = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(int(hwnd)),
                ctypes.c_uint(attr),
                ctypes.byref(enabled),
                ctypes.sizeof(enabled),
            )
            if hr == 0:
                return True
        return False
    except Exception:
        return False


class WindowsSingleInstanceMutex:
    """Named Win32 mutex preventing duplicate DF Companion instances."""

    ERROR_ALREADY_EXISTS = 183

    def __init__(self, name: str = "Local\\DFCompanion.SingleInstance") -> None:
        self._name = str(name)
        self._handle: Optional[int] = None
        self.acquired: bool = True
        if sys.platform != "win32":
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [
                ctypes.c_void_p,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.CreateMutexW(None, False, self._name)
            last_error = ctypes.get_last_error()
            if not handle:
                self.acquired = False
                return
            self._handle = int(handle)
            self._kernel32 = kernel32
            if last_error == self.ERROR_ALREADY_EXISTS:
                self.acquired = False
        except Exception:
            self.acquired = True

    def release(self) -> None:
        if self._handle is not None:
            try:
                self._kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:
                pass
            self._handle = None


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def get_process_memory_mb() -> float:
    """Return current process working-set RAM in MiB, or 0.0 if unavailable."""
    if sys.platform != "win32":
        return 0.0
    try:
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        handle = kernel32.GetCurrentProcess()
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return 0.0
        return float(counters.WorkingSetSize) / (1024.0 * 1024.0)
    except Exception:
        return 0.0
