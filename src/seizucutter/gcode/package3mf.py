"""Packaging of the G-code as a Bambu-style .gcode.3mf file.

Note: the exact content (structure, metadata, slice_info.config) is adapted to the
template that works after the hardware test. Until then a minimal structure modelled
on Bambu Studio is used.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime

CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
    ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
    ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
    ' <Default Extension="gcode" ContentType="text/x.gcode"/>\n'
    "</Types>\n"
)

RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
    ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
    "</Relationships>\n"
)

MODEL_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<model unit="millimeter" xml:lang="en-US" '
    'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
    " <resources/>\n"
    " <build/>\n"
    "</model>\n"
)

SLICE_INFO_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    "<config>\n"
    "  <header>\n"
    '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
    '    <header_item key="X-BBL-Client-Version" value="01.09.00.00"/>\n'
    "  </header>\n"
    "  <plate>\n"
    '    <metadata key="index" value="1"/>\n'
    "  </plate>\n"
    "</config>\n"
)

# Fixed timestamp so that the same input yields the same bytes
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)


def _add(z: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    z.writestr(info, data)


def build_3mf(gcode: str) -> bytes:
    """Creates the .gcode.3mf as bytes (ZIP, deflate, deterministic)."""
    gcode_bytes = gcode.encode("utf-8")
    md5 = hashlib.md5(gcode_bytes).hexdigest().upper()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        _add(z, "[Content_Types].xml", CONTENT_TYPES_XML.encode("utf-8"))
        _add(z, "_rels/.rels", RELS_XML.encode("utf-8"))
        _add(z, "3D/3dmodel.model", MODEL_XML.encode("utf-8"))
        _add(z, "Metadata/plate_1.gcode", gcode_bytes)
        _add(z, "Metadata/plate_1.gcode.md5", md5.encode("ascii"))
        _add(z, "Metadata/slice_info.config", SLICE_INFO_XML.encode("utf-8"))
    return buf.getvalue()


def job_file_name(now: datetime) -> str:
    """File name of the job: SEIZUCUT_YYYYMMDD_HHMMSS.gcode.3mf."""
    return now.strftime("SEIZUCUT_%Y%m%d_%H%M%S.gcode.3mf")
