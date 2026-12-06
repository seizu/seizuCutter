"""QR code of the remote control as SVG."""
import io

import segno


def qr_svg(text: str) -> str:
    """SVG without XML header, scalable (no fixed width and height)."""
    buffer = io.BytesIO()
    segno.make(text, error="m").save(buffer, kind="svg", xmldecl=False, omitsize=True, scale=1, border=2, nl=False)
    svg = buffer.getvalue().decode("utf-8")
    return svg
