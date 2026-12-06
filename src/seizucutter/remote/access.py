"""Access protection of the phone remote control.

A random key (contained in the QR code) and exactly one connected device
(the slot). The slot becomes free after SLOT_TIMEOUT seconds without a sign of life.
Keys and session ids are never logged.
"""
import hmac
import secrets
import threading
import time
from typing import Callable

SLOT_TIMEOUT = 30.0


class SlotTaken(Exception):
    """The slot is taken by another device."""


class NotConnected(Exception):
    """The session id is unknown or expired."""


class Kicked(NotConnected):
    """The PC has disconnected this device."""


class RemoteAccess:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self.key = secrets.token_hex(16)
        self._sid: str | None = None
        self._since = 0.0
        self._last = 0.0
        self._kicked: set[str] = set()

    def key_matches(self, key: str) -> bool:
        return hmac.compare_digest(str(key).encode(), self.key.encode())

    def _expire(self) -> None:
        # Call only while holding the lock
        if self._sid is not None and self._clock() - self._last > SLOT_TIMEOUT:
            self._sid = None

    def claim(self, key: str) -> str:
        if not self.key_matches(key):
            raise NotConnected("wrong key")
        with self._lock:
            self._expire()
            if self._sid is not None:
                raise SlotTaken("slot taken")
            self._sid = secrets.token_hex(16)
            self._since = self._last = self._clock()
            return self._sid

    def touch(self, sid: str) -> None:
        with self._lock:
            self._expire()
            if self._sid is not None and hmac.compare_digest(
                str(sid).encode(), self._sid.encode()
            ):
                self._last = self._clock()
                return
            if sid in self._kicked:
                raise Kicked("disconnected")
            raise NotConnected("not connected")

    def release(self, sid: str) -> None:
        with self._lock:
            if self._sid is not None and hmac.compare_digest(
                str(sid).encode(), self._sid.encode()
            ):
                self._sid = None

    def disconnect(self) -> None:
        with self._lock:
            self._expire()
            if self._sid is not None:
                self._kicked.add(self._sid)
                self._sid = None

    @property
    def connected_since(self) -> float | None:
        with self._lock:
            self._expire()
            return self._since if self._sid is not None else None
