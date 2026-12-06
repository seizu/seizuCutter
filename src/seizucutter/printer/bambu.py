"""Real Bambu printer: MQTT for commands and status, FTPS for files."""
import itertools
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace

from seizucutter.config.settings import AppSettings
from seizucutter.machine.profile import MachineProfile
from seizucutter.printer import payloads
from seizucutter.printer.ftps import BambuFtp
from seizucutter.printer.interface import PrinterConnectError, notify_subscribers
from seizucutter.printer.mqtt_client import BambuMqtt, MqttConnectError
from seizucutter.printer.status import PrinterStatus, merge_report

log = logging.getLogger(__name__)


class BambuPrinter:
    """PrinterLink for Bambu X1/P1 in LAN mode.

    The status belongs to the BambuPrinter, not to the single MQTT connection: it survives
    a reconnect. The callbacks run on the network thread of paho, passing them on
    to the UI is up to the UI.

    The BambuPrinter takes a new certificate fingerprint into settings and reports
    it to on_fingerprint, saving it in the printer profile is up to the session.
    """

    def __init__(self, settings: AppSettings, profile: MachineProfile,
                 mqtt_factory=BambuMqtt, ftp_factory=BambuFtp,
                 on_fingerprint: Callable[[str], None] | None = None):
        self._settings = settings
        self._profile = profile
        self._on_fingerprint = on_fingerprint
        self._mqtt_factory = mqtt_factory
        self._ftp_factory = ftp_factory
        self._mqtt: BambuMqtt | None = None
        # Identifier of the current connection. Callbacks of an old connection are discarded.
        self._generation: object | None = None
        self._subscribers: list[Callable[[PrinterStatus], None]] = []
        self._status = PrinterStatus()
        self._connected = False
        self._lock = threading.Lock()
        # Serializes connect(). A lock of its own because the callbacks need self._lock.
        self._connect_lock = threading.Lock()
        self._seq = itertools.count(1)

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def status(self) -> PrinterStatus:
        return self._status

    def on_status(self, cb: Callable[[PrinterStatus], None]) -> None:
        self._subscribers.append(cb)

    def connect(self) -> None:
        """Builds a new MQTT connection, an existing one is closed first.

        Simultaneous calls run one after the other. If close() is called while connecting,
        the new connection is discarded (PrinterConnectError).
        """
        with self._connect_lock:
            self._connect()

    def _connect(self) -> None:
        self._drop_mqtt()
        generation = object()
        p = self._settings.printer
        mqtt = self._mqtt_factory(
            p.host, p.serial, p.access_code, self._settings.cert_fingerprint,
            lambda status: None,
            on_report=lambda report: self._handle_report(generation, report),
            on_connection=lambda ok: self._handle_connection(generation, ok),
        )
        # Register before connect(): subscribers may send when switching to connected.
        with self._lock:
            self._generation = generation
            self._mqtt = mqtt
        try:
            fingerprint = mqtt.connect()
        except MqttConnectError as exc:
            self._connect_failed(generation)
            raise PrinterConnectError("printer.connect_failed") from exc
        except (OSError, ValueError) as exc:
            # Errors from paho (rejected, timeout, TLS, "Invalid host.") do not close by themselves.
            self._close_quietly(mqtt)
            self._connect_failed(generation)
            raise PrinterConnectError("printer.connect_failed") from exc
        except Exception:
            # Among others CertificateChangedError: pass it on unchanged.
            self._connect_failed(generation)
            raise
        with self._lock:
            superseded = generation is not self._generation
        if superseded:
            # close() came in between: do not use the new connection any further.
            self._close_quietly(mqtt)
            raise PrinterConnectError("printer.connect_failed")
        if fingerprint != self._settings.cert_fingerprint:
            self._settings.cert_fingerprint = fingerprint
            if self._on_fingerprint is not None:
                try:
                    self._on_fingerprint(fingerprint)
                except Exception:
                    # The connection is up, only saving failed.
                    log.warning("fingerprint could not be saved", exc_info=True)

    def close(self) -> None:
        self._drop_mqtt()

    def gcode_line(self, lines: Sequence[str]) -> None:
        self._publish(payloads.gcode_line(lines, next(self._seq)))

    def request_status(self) -> None:
        self._publish(payloads.pushall(next(self._seq)))

    def start_project(self, file_name: str) -> None:
        url = self._profile.project_url_template.format(name=file_name)
        self._publish(payloads.project_file(file_name, url, next(self._seq)))

    def stop(self) -> None:
        self._publish(payloads.simple("stop", next(self._seq)))

    def upload(self, name: str, data: bytes) -> None:
        self._ftp().upload(name, data)

    def list_files(self) -> list[str]:
        return self._ftp().list_files()

    def delete_file(self, name: str) -> None:
        self._ftp().delete(name)

    def _ftp(self) -> BambuFtp:
        p = self._settings.printer
        return self._ftp_factory(p.host, p.access_code)

    def _publish(self, payload: dict) -> None:
        mqtt = self._mqtt
        if mqtt is None or not self._connected:
            raise PrinterConnectError("printer.not_connected")
        mqtt.publish(payload)

    def _drop_mqtt(self) -> None:
        with self._lock:
            mqtt, self._mqtt = self._mqtt, None
            self._generation = None
        if mqtt is not None:
            self._close_quietly(mqtt)
        self._set_connected(False)

    def _connect_failed(self, generation: object) -> None:
        """Cleans up only if the failed connection is still the current one."""
        with self._lock:
            if generation is not self._generation:
                return
            self._generation = None
            self._mqtt = None
        self._set_connected(False)

    @staticmethod
    def _close_quietly(mqtt: BambuMqtt) -> None:
        try:
            mqtt.close()
        except Exception:
            log.warning("closing the MQTT connection failed", exc_info=True)

    def _handle_report(self, generation: object, report: dict) -> None:
        with self._lock:
            if generation is not self._generation:
                return
            try:
                self._status = merge_report(self._status, report)
            except (TypeError, ValueError):
                log.warning("unusable report discarded", exc_info=True)
                return
            status = self._status
        notify_subscribers(self._subscribers, status)

    def _handle_connection(self, generation: object, connected: bool) -> None:
        self._set_connected(connected, generation)

    def _set_connected(self, connected: bool, generation: object | None = None) -> None:
        """Without generation a change of our own, with generation a callback of a connection."""
        with self._lock:
            if generation is not None and generation is not self._generation:
                return
            if connected == self._connected:
                return
            self._connected = connected
            # After a change the state is no longer a complete report (spec 15.3).
            self._status = replace(self._status, full_report=False)
            status = self._status
        notify_subscribers(self._subscribers, status)
