"""Available languages of the UI, read from the folder web/i18n.

A new language only needs a new file <code>.json with all keys from de.json,
including "lang.name" with the display name of the language (e.g. "Français"). Code: two or three
lower case letters, optionally with a region (e.g. pt-BR).
"""
import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

I18N_DIR = Path(__file__).with_name("web") / "i18n"
DEFAULT_LANGUAGE = "de"
NAME_KEY = "lang.name"
PROFILE_NAME_KEY = "printer.default_name"
_CODE = re.compile(r"[a-z]{2,3}(?:-[A-Z]{2})?")


def available_languages(directory: Path = I18N_DIR) -> list[dict]:
    """List of {"code", "name"}, default language first, then sorted by code.

    Files with an invalid name, unreadable content or without a display name are skipped.
    """
    if not directory.is_dir():
        return []
    languages = []
    for path in directory.glob("*.json"):
        code = path.stem
        if not _CODE.fullmatch(code):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("language file %s not readable: %s", path.name, exc)
            continue
        name = data.get(NAME_KEY) if isinstance(data, dict) else None
        if not isinstance(name, str) or not name.strip():
            log.warning("language file %s without %s", path.name, NAME_KEY)
            continue
        languages.append({"code": code, "name": name.strip()})
    languages.sort(key=lambda lang: (lang["code"] != DEFAULT_LANGUAGE, lang["code"]))
    return languages


def _text(directory: Path, code: str, key: str) -> str | None:
    """Text of key in the language file code, None if the file or the key is missing or unusable."""
    if not _CODE.fullmatch(code or ""):
        return None
    try:
        data = json.loads((directory / f"{code}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, str) and "{n}" in value and value.strip() else None


def profile_name(language: str, n: int = 1, directory: Path = I18N_DIR) -> str:
    """Name of a new printer profile in the language, for example "Profile 1" (04.12.2026).

    Falls back to the default language and finally to "Profil N" if no usable text exists.
    """
    for code in (language, DEFAULT_LANGUAGE):
        pattern = _text(directory, code, PROFILE_NAME_KEY)
        if pattern is not None:
            return pattern.replace("{n}", str(n)).strip()
    return f"Profil {n}"
