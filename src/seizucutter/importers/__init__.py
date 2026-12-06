"""Importers for motifs (SVG, DXF)."""


class ImportFailed(Exception):
    """Import failed. key is the message key for the UI."""

    def __init__(self, key: str, message: str = "") -> None:
        super().__init__(message or key)
        self.key = key
