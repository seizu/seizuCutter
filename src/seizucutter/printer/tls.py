"""Fingerprint of the self-signed printer certificate."""
import hashlib


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def check_pin(der: bytes, stored: str | None) -> tuple[str, bool]:
    """Returns (fingerprint, changed). Without a saved value nothing counts as changed."""
    fp = fingerprint(der)
    return fp, stored is not None and stored != fp
