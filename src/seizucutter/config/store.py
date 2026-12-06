"""Storage of the configuration files as JSON in the user directory."""

import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir

# Do not interleave reading, changing and writing in update_json
_update_lock = threading.Lock()


class ConfigDamagedError(ValueError):
    """A configuration file is damaged or has invalid content."""

    key = "config.damaged"

    def __init__(self, file: str, detail: str = ""):
        self.file = file
        text = f"configuration file {file} is damaged"
        super().__init__(f"{text}: {detail}" if detail else text)


def config_dir() -> Path:
    """Configuration directory, can be overridden with SEIZUCUTTER_CONFIG_DIR."""
    override = os.environ.get("SEIZUCUTTER_CONFIG_DIR")
    if override:
        return Path(override)
    # appauthor=False: otherwise a duplicate folder %LOCALAPPDATA%\seizucutter\seizucutter on Windows
    return Path(user_config_dir("seizucutter", appauthor=False))


def _reject_constant(text: str) -> float:
    """NaN, Infinity and -Infinity (a Python extension, not JSON) count as damaged."""
    raise ValueError(f"non-finite number {text}")


def _finite_float(text: str) -> float:
    """Number with decimals or exponent, values that are too large (1e999) would otherwise become inf."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"non-finite number {text}")
    return value


def _float_sized_int(text: str) -> int:
    """Integer that can be represented as float. Larger ones would otherwise raise OverflowError later."""
    value = int(text)
    if not finite_number(value):
        raise ValueError(f"number too large: {text[:20]}...")
    return value


def finite_number(v: Any) -> bool:
    """Number (not a boolean), finite and representable as float."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False   # integer beyond the range of float


def read_json(name: str, default: Any) -> Any:
    """Reads a JSON file from the configuration directory, otherwise default.

    Non-finite numbers yield ConfigDamagedError (final review I2): with NaN as
    z_contact every comparison against the minimum height would otherwise come out wrong. The same
    applies to integers outside the range of float (OverflowError, re-review of the final fix).
    """
    path = config_dir() / name
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f, parse_constant=_reject_constant, parse_float=_finite_float,
                             parse_int=_float_sized_int)
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise ConfigDamagedError(name, str(e)) from e


def write_json(name: str, data: Any) -> None:
    """Writes atomically: first a temporary file, then os.replace."""
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_name, directory / name)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def update_json(name: str, **changes: Any) -> dict:
    """Merges changes into a JSON object and writes it atomically.

    Without a file it starts with {}, a value None removes the key.
    Other keys are kept. Returns the new content.
    """
    with _update_lock:
        data = read_json(name, {})
        if not isinstance(data, dict):
            raise ConfigDamagedError(name, "object expected")
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        write_json(name, data)
        return data
