"""Common interface of the image sources."""

from collections.abc import Iterator
from typing import Protocol

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"


class CameraError(Exception):
    """The camera is unreachable or delivers unusable data."""


class FrameSource(Protocol):
    """Yields JPEG images until stop() is called or the source ends."""

    def frames(self) -> Iterator[bytes]: ...

    def stop(self) -> None: ...


def is_jpeg(data: bytes) -> bool:
    """Starts with SOI and ends with EOI."""
    return len(data) >= 4 and data.startswith(JPEG_SOI) and data.endswith(JPEG_EOI)
