"""P1 camera: TLS on port 6000, images with a 16 byte header."""

import socket
import ssl
import struct
import threading
from collections.abc import Callable, Iterator

from seizucutter.camera.base import CameraError, is_jpeg

PORT = 6000
HEADER_SIZE = 16
MAX_FRAME_SIZE = 8 * 1024 * 1024
TIMEOUT_S = 10.0


def build_auth_packet(access_code: str) -> bytes:
    """Login packet, 80 bytes: four uint32 (little endian), user and access code 32 bytes each."""
    head = struct.pack("<IIII", 0x40, 0x3000, 0, 0)
    user = b"bblp".ljust(32, b"\x00")
    code = access_code.encode("utf-8")[:32].ljust(32, b"\x00")
    return head + user + code


def _tls_socket(host: str, port: int, timeout: float):
    """TLS connection without certificate check (self-signed printer certificate)."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        return context.wrap_socket(raw, server_hostname=host)
    except BaseException:
        raw.close()
        raise


class P1Camera:
    """Image source of the P1."""

    def __init__(
        self,
        host: str,
        access_code: str,
        socket_factory: Callable[[str, int, float], object] = _tls_socket,
        timeout: float = TIMEOUT_S,
    ):
        self.host = host
        self._access_code = access_code
        self._factory = socket_factory
        self._timeout = timeout
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._sock = None

    def __repr__(self) -> str:
        return f"P1Camera(host={self.host!r})"

    @staticmethod
    def _read_exact(sock, n: int) -> bytes | None:
        """Reads exactly n bytes, None at the end of the connection."""
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf += chunk
        return bytes(buf)

    def frames(self) -> Iterator[bytes]:
        if self._stopped.is_set():
            return
        try:
            sock = self._factory(self.host, PORT, self._timeout)
        except OSError as exc:
            raise CameraError(f"Camera unreachable: {exc.__class__.__name__}") from None
        with self._lock:
            self._sock = sock
        try:
            if self._stopped.is_set():
                return
            sock.sendall(build_auth_packet(self._access_code))
            while not self._stopped.is_set():
                header = self._read_exact(sock, HEADER_SIZE)
                if header is None:
                    return
                (size,) = struct.unpack_from("<I", header)
                if size == 0 or size > MAX_FRAME_SIZE:
                    raise CameraError(f"Invalid image length in header: {size}")
                data = self._read_exact(sock, size)
                if data is None:
                    return
                if is_jpeg(data):
                    yield data
        except OSError as exc:
            if self._stopped.is_set():
                return
            raise CameraError(f"Camera connection broken: {exc.__class__.__name__}") from None
        finally:
            self._close()

    def _close(self) -> None:
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # wakes a blocking recv on Linux as well
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stopped.set()
        self._close()
