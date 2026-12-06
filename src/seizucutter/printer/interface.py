"""Common interface for the real and the simulated printer."""
import logging
from collections.abc import Callable, Iterable, Sequence
from typing import Protocol, runtime_checkable

from seizucutter.printer.status import PrinterStatus

log = logging.getLogger(__name__)


class PrinterConnectError(Exception):
    """No connection to the printer. `key` is the text key for the UI."""

    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


@runtime_checkable
class PrinterLink(Protocol):
    """Printer connection. Deliberately without pause and resume (spec 13.1)."""

    @property
    def connected(self) -> bool: ...

    @property
    def status(self) -> PrinterStatus: ...

    def connect(self) -> None:
        """Reconnects. An existing connection is closed first, the subscribers
        then get connected False first, connected True after success (both with full_report False).

        Raises PrinterConnectError or CertificateChangedError (changed fingerprint).
        """

    def close(self) -> None: ...

    def on_status(self, cb: Callable[[PrinterStatus], None]) -> None:
        """Registers another subscriber. Called on every report and every change of connected."""

    def gcode_line(self, lines: Sequence[str]) -> None: ...

    def request_status(self) -> None:
        """Sends pushall."""

    def start_project(self, file_name: str) -> None: ...

    def stop(self) -> None: ...

    def upload(self, name: str, data: bytes) -> None: ...

    def list_files(self) -> list[str]: ...

    def delete_file(self, name: str) -> None: ...


def notify_subscribers(subscribers: Iterable[Callable[[PrinterStatus], None]], status: PrinterStatus) -> None:
    """Calls all subscribers in the order of registration, each one guarded separately."""
    for cb in list(subscribers):
        try:
            cb(status)
        except Exception:
            log.warning("status subscriber failed, skipped", exc_info=True)
