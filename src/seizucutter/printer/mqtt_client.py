"""MQTT connection to the printer (LAN mode, TLS with fingerprint check)."""
import json
import logging
import ssl
import threading
from collections.abc import Callable

import paho.mqtt.client as mqtt

from seizucutter.printer.status import PrinterStatus, merge_report
from seizucutter.printer.tls import check_pin

log = logging.getLogger(__name__)

PORT = 8883
USER = "bblp"


class CertificateChangedError(Exception):
    """The printer certificate differs from the saved fingerprint."""

    def __init__(self, fingerprint: str):
        super().__init__(f"printer certificate has changed: {fingerprint}")
        self.fingerprint = fingerprint


class MqttConnectError(Exception):
    """Connection failed (login rejected, no socket, timeout)."""

    def __init__(self, reason: str):
        super().__init__(f"MQTT connection failed: {reason}")
        self.reason = reason


def paho_factory():
    # No automatic reconnect by paho: SeizuCutter reconnects by itself (spec 13.1).
    return mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)


class BambuMqtt:
    def __init__(self, host: str, serial: str, access_code: str, stored_fingerprint: str | None,
                 on_status: Callable[[PrinterStatus], None], client_factory=paho_factory,
                 connect_timeout: float = 10.0,
                 on_report: Callable[[dict], None] | None = None,
                 on_connection: Callable[[bool], None] | None = None):
        # on_status, on_report and on_connection run on the network thread of paho.
        # on_connection gets True after a successful CONNACK and False on disconnect.
        self._on_report = on_report
        self._on_connection = on_connection
        self._host = host
        self._access_code = access_code
        self._stored = stored_fingerprint
        self._on_status = on_status
        self._report_topic = f"device/{serial}/report"
        self._request_topic = f"device/{serial}/request"
        self._connect_timeout = connect_timeout
        self._connack = threading.Event()
        self._connect_error: str | None = None
        self._client = client_factory()
        self._status = PrinterStatus()
        self.connected = False

    def connect(self) -> str:
        """Connects, checks the fingerprint, waits for CONNACK and returns the fingerprint."""
        self._connack.clear()
        self._connect_error = None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        c = self._client
        c.username_pw_set(USER, self._access_code)
        c.tls_set_context(ctx)
        c.on_connect = self._handle_connect
        c.on_disconnect = self._handle_disconnect
        c.on_message = self._handle_message
        c.connect(self._host, PORT, 60)
        # Read the certificate before loop_start: the TLS handshake is already done,
        # otherwise the network thread could close the socket on rejection.
        sock = c.socket()
        if sock is None:
            self.close()
            raise MqttConnectError("no socket")
        fp, changed = check_pin(sock.getpeercert(binary_form=True), self._stored)
        if changed:
            self.close()
            raise CertificateChangedError(fp)
        c.loop_start()
        if not self._connack.wait(self._connect_timeout):
            self.close()
            raise MqttConnectError("timeout")
        if self._connect_error is not None:
            reason = self._connect_error
            self.close()
            raise MqttConnectError(reason)
        return fp

    def publish(self, payload: dict) -> None:
        self._client.publish(self._request_topic, json.dumps(payload))

    def close(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()
        self.connected = False

    def _handle_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            self._connect_error = str(reason_code)
        else:
            self.connected = True
            client.subscribe(self._report_topic)
            self._notify_connection(True)
        self._connack.set()

    def _handle_disconnect(self, client, userdata, *args):
        self.connected = False
        self._notify_connection(False)

    def _notify_connection(self, connected: bool) -> None:
        if self._on_connection is None:
            return
        try:
            self._on_connection(connected)
        except Exception:
            log.warning("connection callback failed, discarded", exc_info=True)

    def _handle_message(self, client, userdata, msg):
        try:
            report = json.loads(msg.payload)
        except (ValueError, TypeError):
            return
        if not isinstance(report, dict):
            return
        if self._on_report is not None:
            try:
                self._on_report(report)
            except Exception:
                log.warning("report callback failed, discarded", exc_info=True)
        try:
            self._status = merge_report(self._status, report)
            self._on_status(self._status)
        except Exception:
            log.warning("report or status callback failed, discarded", exc_info=True)
