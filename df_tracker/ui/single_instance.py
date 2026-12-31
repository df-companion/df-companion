from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from df_tracker.capture.win32_window import WindowsSingleInstanceMutex

DEFAULT_INSTANCE_KEY = "DFCompanion.SingleInstance"
_ACTIVATE_MESSAGE = b"ACTIVATE\n"


def build_instance_key(db_path: Optional[str] = None) -> str:
    if not db_path:
        return DEFAULT_INSTANCE_KEY
    resolved = str(Path(db_path).resolve()).lower()
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return f"{DEFAULT_INSTANCE_KEY}.{digest}"


class SingleInstanceGuard(QObject):
    """Prevents multiple concurrent app instances and focuses the existing window."""

    activate_requested = Signal()

    def __init__(
        self,
        instance_key: str = DEFAULT_INSTANCE_KEY,
        *,
        use_win32_mutex: bool = True,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.instance_key = str(instance_key or DEFAULT_INSTANCE_KEY)
        self._use_win32_mutex = bool(use_win32_mutex)
        self._mutex: Optional[WindowsSingleInstanceMutex] = None
        self._server: Optional[QLocalServer] = None
        self._is_primary = False

    @property
    def is_primary(self) -> bool:
        return self._is_primary

    def _notify_existing(self, timeout_ms: int) -> bool:
        sock = QLocalSocket(self)
        sock.connectToServer(self.instance_key)
        if not sock.waitForConnected(max(50, int(timeout_ms))):
            sock.abort()
            return False
        sock.write(_ACTIVATE_MESSAGE)
        sock.flush()
        sock.waitForBytesWritten(max(50, int(timeout_ms)))
        sock.disconnectFromServer()
        return True

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            conn.readyRead.connect(conn.readAll)
            conn.disconnected.connect(conn.deleteLater)
            self.activate_requested.emit()
            conn.disconnectFromServer()

    def acquire_or_activate(self, timeout_ms: int = 400) -> bool:
        if self._is_primary:
            return True

        if self._use_win32_mutex and sys.platform == "win32":
            self._mutex = WindowsSingleInstanceMutex(f"Local\\{self.instance_key}")
            if not self._mutex.acquired:
                self._notify_existing(timeout_ms)
                self._mutex.release()
                self._mutex = None
                return False

        if self._notify_existing(timeout_ms):
            if self._mutex is not None:
                self._mutex.release()
                self._mutex = None
            return False

        QLocalServer.removeServer(self.instance_key)
        server = QLocalServer(self)
        if not server.listen(self.instance_key):
            self._notify_existing(timeout_ms)
            if self._mutex is not None:
                self._mutex.release()
                self._mutex = None
            return False

        server.newConnection.connect(self._on_new_connection)
        self._server = server
        self._is_primary = True
        return True

    def close(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            try:
                QLocalServer.removeServer(self.instance_key)
            except Exception:
                pass
            self._server = None
        if self._mutex is not None:
            self._mutex.release()
            self._mutex = None
        self._is_primary = False
