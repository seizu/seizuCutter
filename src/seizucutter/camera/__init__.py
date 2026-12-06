"""Camera: image sources for X1 and P1 and the local MJPEG endpoint."""

from seizucutter.camera.base import CameraError, FrameSource
from seizucutter.camera.mjpeg_server import MjpegServer
from seizucutter.camera.p1 import P1Camera
from seizucutter.camera.x1 import FfmpegMissingError, X1Camera, split_jpegs

__all__ = [
    "CameraError",
    "FfmpegMissingError",
    "FrameSource",
    "MjpegServer",
    "P1Camera",
    "X1Camera",
    "open_camera",
    "split_jpegs",
]


def open_camera(settings) -> FrameSource:
    """Selects the image source based on the printer model."""
    printer = settings.printer
    # The A1 series sends the same JPEG stream on port 6000 as the P1 (up to 1080p, 04.12.2026)
    if printer.model in ("P1", "A1", "A1M"):
        return P1Camera(printer.host, printer.access_code)
    if printer.model == "X1":
        return X1Camera(printer.host, printer.access_code)
    raise ValueError(f"Unknown printer model: {printer.model}")
