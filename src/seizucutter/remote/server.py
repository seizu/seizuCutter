"""Web server of the phone remote control (spec sections 3 and 4).

Routes (all below the key from RemoteAccess):
  GET  /r/<key>/              phone page (ui/web/remote/index.html)
  GET  /r/<key>/<file>        files from ui/web/remote/, i18n/<language>.json
                              from ui/web/i18n/ and the shared files from SHARED_FILES
  POST /r/<key>/api/claim     take the slot, returns the session id or 409
  POST /r/<key>/api/<command> command from COMMANDS with JSON and header X-Seizu-Session
                              (only leave may send the id in the JSON field "session")

Other methods (PUT, DELETE, OPTIONS, HEAD, PATCH) go through the same checks of the
address and the key and then get 404.

Order of the checks: private source address (otherwise 403), key (otherwise 404),
size (otherwise 413), session id (401 expired, 410 disconnected on the PC), command
(otherwise 404). Every command calls the same method of the bridge as the PC UI,
so locks and error keys are the same. Key, session id and paths
(they contain the key) never go into the log.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import socketserver
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from seizucutter.remote.access import Kicked, NotConnected, RemoteAccess, SlotTaken
from seizucutter.remote.state import remote_state

if TYPE_CHECKING:
    # Only for types: the session starts the server later itself (no circular import).
    from seizucutter.ui.bridge import Api
    from seizucutter.ui.session import Session

log = logging.getLogger(__name__)

PORT = 8765
WEB_ROOT = Path(__file__).resolve().parent.parent / "ui" / "web"
SESSION_HEADER = "X-Seizu-Session"
MAX_BODY = 16 * 1024
# Up to this size a body that is too large is still read and discarded so that
# the client reliably gets the answer 413 (otherwise Windows resets the connection).
DRAIN_LIMIT = 64 * 1024

# Private networks according to the global constraints
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7")
)

# Shared files of the PC UI that the phone page loads as well (path relative to ui/web).
# If a file is missing (locks.js only comes with the phone page), the server answers with 404.
SHARED_FILES = frozenset({"js/i18n.js", "js/locks.js"})

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

# Answers without a command, in the form of the bridge
NOT_FOUND = "remote.not_found"
FORBIDDEN = "remote.forbidden"
TOO_LARGE = "remote.too_large"
BUSY = "remote.busy"
NOT_CONNECTED = "remote.not_connected"
KICKED = "remote.kicked"
INVALID = "error.invalid_argument"
INTERNAL = "error.internal"


def is_private(address: str) -> bool:
    """True for addresses from private networks, loopback and IPv6 unique local."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == net.version and ip in net for net in PRIVATE_NETWORKS)


def _state(api: Api, body: dict) -> dict:
    result = api.get_state()
    if not result["ok"]:
        return result
    return {"ok": True, "data": remote_state(result["data"]), "error": None}


def _leave(api: Api, body: dict) -> dict:
    # The server frees the slot itself, nothing needs to be done on the session here.
    return {"ok": True, "data": None, "error": None}


# Z calibration and offset measurement always use the default point, never a point from the phone.
COMMANDS: dict[str, Callable[[Api, dict], dict]] = {
    "state": _state,
    "jog": lambda api, body: api.jog(body.get("axis"), body.get("delta")),
    "lift": lambda api, body: api.lift(),
    # Since 29.11.2026 on the phone as on the PC (locks from locks.js, check in the session).
    "park": lambda api, body: api.park(),
    "goto_maintenance": lambda api, body: api.goto_maintenance(),
    "guide_start": lambda api, body: api.guide_start(),
    "home_start": lambda api, body: api.home_start(),
    "home_confirm_removed": lambda api, body: api.home_confirm_removed(),
    "home_confirm_still": lambda api, body: api.home_confirm_still(),
    "cal_z_start": lambda api, body: api.cal_z_start(),
    "cal_z_confirm": lambda api, body: api.cal_z_confirm(),
    "cal_z_finish": lambda api, body: api.cal_z_finish(),
    "cal_cross_start": lambda api, body: api.cal_cross_start(),
    "cal_cross_ready": lambda api, body: api.cal_cross_ready(),
    "cal_cross_confirm": lambda api, body: api.cal_cross_confirm(body.get("safety")),
    "cal_offset_start": lambda api, body: api.cal_offset_start(),
    "cal_offset_confirm_removed": lambda api, body: api.cal_offset_confirm_removed(),
    "cal_offset_unlock_z": lambda api, body: api.cal_offset_unlock_z(),
    "cal_offset_finish": lambda api, body: api.cal_offset_finish(),
    "cal_limits_start": lambda api, body: api.cal_limits_start(),
    "cal_limits_take": lambda api, body: api.cal_limits_take(),
    "cal_ack": lambda api, body: api.cal_ack(),
    "cal_cancel": lambda api, body: api.cal_cancel(),
    "stop": lambda api, body: api.stop(),
    "leave": _leave,
}


def _failure(key: str) -> dict:
    return {"ok": False, "data": None, "error": key}


def _is_step(data) -> bool:
    return isinstance(data, dict) and isinstance(data.get("key"), str) and isinstance(data.get("actions"), list)


def _safe_segment(segment: str) -> bool:
    """A path part after decoding: no directory change, no special Windows forms."""
    if not segment or segment.startswith(".") or segment.endswith((".", " ")):
        return False
    return not any(ch in segment for ch in ("/", "\\", ":", "\x00"))


class _Httpd(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR allows a second server on the same port, there
    # SO_EXCLUSIVEADDRUSE applies instead. On Linux SO_REUSEADDR is harmless.
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address):
        # Aborted clients (the phone leaves the WLAN) are normal: no traceback on stderr,
        # and neither address nor path (key) in the log.
        log.debug("remote control: connection aborted", exc_info=True)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Without HTTPServer.server_bind: its getfqdn can take seconds on Windows.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class _Handler(BaseHTTPRequestHandler):
    server_version = "SeizuCutter"
    sys_version = ""
    timeout = 10  # a client that stops sending does not hold the thread forever

    def log_message(self, format, *args):  # noqa: A002
        # The standard output would contain the path and with it the key.
        pass

    @property
    def remote(self) -> RemoteServer:
        return self.server.remote

    @property
    def address(self) -> str:
        return str(self.client_address[0])

    # Answers

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self._drain()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # The key is in the address, it must never be passed on as referer.
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, result: dict) -> None:
        self._send(status, json.dumps(result).encode("utf-8"), CONTENT_TYPES[".json"])

    def _reject(self, status: int, key: str, reason: str) -> None:
        log.warning("remote control: access rejected (%s) from %s", reason, self.address)
        self._json(status, _failure(key))

    # Common beginning

    def _parts(self) -> list[str] | None:
        """Checks source address and key, returns the path parts after the key."""
        if not is_private(self.address):
            self._reject(403, FORBIDDEN, "not a private address")
            return None
        parts = urlsplit(self.path).path.split("/")
        if len(parts) < 3 or parts[0] != "" or parts[1] != "r" or not self.remote.access.key_matches(parts[2]):
            self._reject(404, NOT_FOUND, "wrong key or path")
            return None
        return parts[3:]

    # GET: static files

    def do_GET(self):
        rest = self._parts()
        if rest is None:
            return
        if not rest:
            # /r/<key> without a slash: relative paths of the page need it
            self._send(301, b"", "text/plain", {"Location": f"/r/{self.remote.access.key}/"})
            return
        target = self.remote.resolve_file(rest)
        if target is None:
            self._json(404, _failure(NOT_FOUND))
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._json(404, _failure(NOT_FOUND))
            return
        self._send(200, body, CONTENT_TYPES[target.suffix.lower()])

    # POST: commands

    def _length(self) -> int:
        """Content-Length, -1 if invalid."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return -1
        return length if length >= 0 else -1

    def _drain(self) -> None:
        """Discard the unread body before answering.

        If the server closes with unread data, Windows resets the connection
        and the client does not see the answer (403, 404, 413).
        """
        if getattr(self, "_consumed", False):
            return
        self._consumed = True
        length = self._length()
        if 0 < length <= DRAIN_LIMIT:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    def _read_body(self) -> bytes | None:
        """Reads the body, None means: the answer has already been sent."""
        length = self._length()
        if length < 0:
            self._json(400, _failure(INVALID))
            return None
        if length > MAX_BODY:
            self._reject(413, TOO_LARGE, "request too large")
            return None
        self._consumed = True
        return self.rfile.read(length) if length else b""

    def do_POST(self):
        rest = self._parts()
        if rest is None:
            return
        if len(rest) != 2 or rest[0] != "api":
            self._json(404, _failure(NOT_FOUND))
            return
        raw = self._read_body()
        if raw is None:
            return
        try:
            body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (UnicodeDecodeError, ValueError):
            body = None
        if not isinstance(body, dict):
            self._json(400, _failure(INVALID))
            return
        name = rest[1]
        if name == "claim":
            self._claim()
            return
        # Header. Only leave may send the id in the body (navigator.sendBeacon cannot
        # set a header), all other commands need the header.
        sid = self.headers.get(SESSION_HEADER)
        if not sid and name == "leave":
            sid = body.get("session")
        if not isinstance(sid, str) or not sid:
            self._json(401, _failure(NOT_CONNECTED))
            return
        try:
            self.remote.access.touch(sid)
        except Kicked:
            self._reject(410, KICKED, "disconnected on the PC")
            return
        except NotConnected:
            log.info("remote control: request without a valid session from %s", self.address)
            self._json(401, _failure(NOT_CONNECTED))
            return
        command = COMMANDS.get(name)
        if command is None:
            self._json(404, _failure(NOT_FOUND))
            return
        self._json(200, self.remote.run(name, command, body, sid, self.address))

    # Other methods: the same checks as GET and POST (403, 404), then 404 instead of 501.

    def _other(self):
        if self._parts() is None:
            return
        self._json(404, _failure(NOT_FOUND))

    do_PUT = do_DELETE = do_OPTIONS = do_HEAD = do_PATCH = _other

    def _claim(self) -> None:
        try:
            sid = self.remote.access.claim(self.remote.access.key)
        except SlotTaken:
            self._reject(409, BUSY, "Platz belegt")
            return
        log.info("remote control: device connected from %s", self.address)
        self.remote.session.publish("remote.changed", {})
        self._json(200, {"ok": True, "data": {"session": sid}, "error": None})


class RemoteServer:
    """Starts and stops the web server of the remote control.

    host is left empty for operation (all IPv4 addresses), tests use 127.0.0.1
    and port=0. After stop() start() can bind a new server.
    """

    def __init__(
        self,
        api: Api,
        session: Session,
        access: RemoteAccess,
        port: int = PORT,
        web_root: Path = WEB_ROOT,
        host: str = "0.0.0.0",
    ):
        self.api = api
        self.session = session
        self.access = access
        self._host = host
        self._requested_port = port
        self._web_root = Path(web_root).resolve()
        self._httpd: _Httpd | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def port(self) -> int:
        httpd = self._httpd
        return self._requested_port if httpd is None else httpd.server_address[1]

    def start(self) -> None:
        """Binds the port, OSError if it is in use."""
        with self._lock:
            if self._httpd is not None:
                raise RuntimeError("server already running")
            httpd = _Httpd((self._host, self._requested_port), _Handler)
            httpd.remote = self
            thread = threading.Thread(target=httpd.serve_forever, name="seizucutter-remote", daemon=True)
            thread.start()
            self._httpd, self._thread = httpd, thread
        log.info("remote control: server started on port %d", httpd.server_address[1])

    def stop(self) -> None:
        with self._lock:
            httpd, thread = self._httpd, self._thread
            self._httpd = self._thread = None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)
        log.info("remote control: server stopped")

    # For the handler

    def resolve_file(self, rest: list[str]) -> Path | None:
        """Path of an allowed file or None (unknown, outside the folders, no type)."""
        if rest == [""]:
            rest = ["index.html"]
        segments = [unquote(part) for part in rest]
        if not all(_safe_segment(part) for part in segments):
            return None
        joined = "/".join(segments)
        if joined in SHARED_FILES:
            base, relative = self._web_root, segments
        elif segments[0] == "i18n":
            if len(segments) != 2 or not segments[1].endswith(".json"):
                return None
            base, relative = self._web_root / "i18n", segments[1:]
        else:
            base, relative = self._web_root / "remote", segments
        base = base.resolve()
        target = base.joinpath(*relative).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return None
        if joined in SHARED_FILES and target != (self._web_root / joined).resolve():
            return None
        if target.suffix.lower() not in CONTENT_TYPES:
            return None
        return target

    def run(self, name: str, command: Callable[[Api, dict], dict], body: dict, sid: str, address: str) -> dict:
        try:
            result = command(self.api, body)
        except Exception:
            # The bridge catches errors itself, this here is a program error.
            log.exception("remote control: command %s failed", name)
            result = _failure(INTERNAL)
        if name == "leave":
            self.access.release(sid)
            log.info("remote control: device logged off from %s", address)
        if name != "state":
            self.session.publish("remote.changed", {})
            if result.get("ok") and _is_step(result.get("data")):
                self.session.publish("cal.step", result["data"])
        return result
