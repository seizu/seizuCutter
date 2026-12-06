"""X1 camera: RTSPS stream via ffmpeg as MJPEG."""

import shutil
import subprocess
import threading
from collections.abc import Iterator

from seizucutter.camera.base import JPEG_EOI, JPEG_SOI, CameraError, is_jpeg

CHUNK_SIZE = 65536
MAX_PENDING = 16 * 1024 * 1024
_AUTO = object()


class FfmpegMissingError(CameraError):
    """ffmpeg was not found."""


def split_jpegs(buf: bytes) -> tuple[list[bytes], bytes]:
    """Splits a data stream at SOI and EOI.

    Returns the complete images and the remainder, which is prepended on the
    next call.
    """
    frames: list[bytes] = []
    pos = 0
    while True:
        start = buf.find(JPEG_SOI, pos)
        if start < 0:
            # a single FF at the end may be the start of SOI
            return frames, (b"\xff" if buf.endswith(b"\xff") else b"")
        end = buf.find(JPEG_EOI, start + 2)
        if end < 0:
            return frames, buf[start:]
        frames.append(buf[start : end + 2])
        pos = end + 2


class X1Camera:
    """Image source of the X1."""

    def __init__(self, host: str, access_code: str, ffmpeg=_AUTO):
        self.host = host
        self._access_code = access_code
        self._ffmpeg = shutil.which("ffmpeg") if ffmpeg is _AUTO else ffmpeg
        if not self._ffmpeg:
            raise FfmpegMissingError("ffmpeg was not found")
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def __repr__(self) -> str:
        return f"X1Camera(host={self.host!r})"

    def _command(self) -> list[str]:
        url = f"rtsps://bblp:{self._access_code}@{self.host}:322/streaming/live/1"
        return [
            self._ffmpeg, "-rtsp_transport", "tcp", "-i", url,
            "-f", "mjpeg", "-q:v", "5", "-r", "10", "pipe:1",
        ]  # fmt: skip

    def frames(self) -> Iterator[bytes]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with self._lock:
            if self._stopped.is_set():
                return
            try:
                proc = subprocess.Popen(
                    self._command(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            except OSError as exc:
                raise CameraError(
                    f"ffmpeg cannot be started: {exc.__class__.__name__}"
                ) from None
            self._proc = proc
        pending = b""
        try:
            while not self._stopped.is_set():
                chunk = proc.stdout.read(CHUNK_SIZE)
                if not chunk:
                    if self._stopped.is_set():
                        return
                    raise CameraError(f"ffmpeg ended, exit code {self._exit_code(proc)}")
                found, pending = split_jpegs(pending + chunk)
                if len(pending) > MAX_PENDING:
                    pending = b""
                for frame in found:
                    if self._stopped.is_set():
                        return
                    if is_jpeg(frame):
                        yield frame
        finally:
            self._terminate()

    @staticmethod
    def _exit_code(proc) -> int | None:
        try:
            return proc.wait(timeout=3)
        except (subprocess.TimeoutExpired, OSError):
            return None

    def _terminate(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stopped.set()
        self._terminate()
