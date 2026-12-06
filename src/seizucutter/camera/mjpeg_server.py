"""Local MJPEG endpoint, only on 127.0.0.1."""

import logging
import threading
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from seizucutter.camera.base import CameraError, FrameSource

log = logging.getLogger(__name__)

PATH = "/camera.mjpg"
BOUNDARY = "frame"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10  # a client that stops reading does not hold the thread forever

    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_GET(self):
        if urlsplit(self.path).path != PATH:
            self.send_error(404)
            return
        hub: MjpegServer = self.server.hub
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        seen = 0
        try:
            while True:
                frame, seen = hub.wait_frame(seen)
                if frame is None:
                    return
                self.wfile.write(
                    f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                    f"Content-Length: {len(frame)}\r\n\r\n".encode()
                    + frame
                    + b"\r\n"
                )
                self.wfile.flush()
        except OSError:
            return


class MjpegServer:
    """Distributes the latest image of an image source to any number of clients.

    A server is single-use: after stop() no new start() is intended,
    a new MjpegServer is created for a new start.
    error holds the error of the source (class name, with the message for
    CameraError, never the access code), failure the exception itself (for mapping
    to a text key), running tells whether the source is still delivering.
    """

    def __init__(self, source: FrameSource):
        self._source = source
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._done = False
        self._httpd: ThreadingHTTPServer | None = None
        self._threads: list[threading.Thread] = []
        self._pump_thread: threading.Thread | None = None
        self._stopped = False
        self.error: str | None = None
        self.failure: Exception | None = None

    @property
    def running(self) -> bool:
        return (
            self._pump_thread is not None
            and self._pump_thread.is_alive()
            and not self._stopped
        )

    def wait_frame(self, seen: int) -> tuple[bytes | None, int]:
        """Waits for an image newer than seen. (None, seen) means: end."""
        with self._cond:
            while self._seq == seen and not self._done:
                self._cond.wait(timeout=1.0)
            if self._seq == seen:
                return None, seen
            return self._frame, self._seq

    def _pump(self) -> None:
        try:
            for frame in self._source.frames():
                with self._cond:
                    self._frame = frame
                    self._seq += 1
                    self._cond.notify_all()
        except CameraError as exc:
            self.failure = exc
            self.error = f"{type(exc).__name__}: {exc}"
            log.warning("Camera source ended: %s", self.error)
        except Exception as exc:
            self.failure = exc
            self.error = type(exc).__name__
            log.warning("Camera source ended: %s", self.error)
        finally:
            with self._cond:
                self._done = True
                self._cond.notify_all()

    def start(self) -> str:
        if self._httpd is not None:
            raise RuntimeError("Server already running")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.daemon_threads = True
        httpd.hub = self
        self._httpd = httpd
        for target in (self._pump, httpd.serve_forever):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)
            if target == self._pump:
                self._pump_thread = thread
        return f"http://127.0.0.1:{httpd.server_address[1]}{PATH}"

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is None:
            return
        self._stopped = True
        self._source.stop()
        with self._cond:
            self._done = True
            self._cond.notify_all()
        httpd.shutdown()
        httpd.server_close()
        for thread in self._threads:
            thread.join(timeout=5)
        self._threads.clear()
