"""Typed settings from environment variables.

Mirrors ``libs/go/config``: a :class:`Loader` collects every problem it finds, so a
service reports all missing or invalid variables at once and exits before doing work
(fail fast)::

    env = Loader.from_env()
    queue = env.required("TRANSCODE_QUEUE_URL")
    timeout = env.integer("VISIBILITY_TIMEOUT", 300)
    env.raise_if_errors()
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping

__all__ = ["ConfigError", "Loader"]

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)")
_DURATION_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_TRUE = {"1", "t", "true", "yes", "on"}
_FALSE = {"0", "f", "false", "no", "off"}


class ConfigError(Exception):
    """One or more settings are missing or invalid. ``errors`` lists each problem."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("invalid configuration:\n  " + "\n  ".join(errors))
        self.errors = errors


class Loader:
    """Reads values through a lookup function and records errors."""

    def __init__(self, lookup: Callable[[str], str | None]) -> None:
        self._lookup = lookup
        self._errors: list[str] = []

    @classmethod
    def from_env(cls) -> Loader:
        return cls(os.environ.get)

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> Loader:
        """A loader backed by a mapping. Intended for tests."""
        return cls(values.get)

    @property
    def errors(self) -> list[str]:
        return list(self._errors)

    def fail(self, key: str, message: str) -> None:
        self._errors.append(f"{key}: {message}")

    def _raw(self, key: str) -> str | None:
        value = self._lookup(key)
        if value is None:
            return None
        value = value.strip()
        return value or None

    def string(self, key: str, default: str = "") -> str:
        value = self._raw(key)
        return default if value is None else value

    def required(self, key: str) -> str:
        value = self._raw(key)
        if value is None:
            self.fail(key, "is required")
            return ""
        return value

    def integer(
        self, key: str, default: int, *, minimum: int | None = None, maximum: int | None = None
    ) -> int:
        value = self._raw(key)
        if value is None:
            return default
        try:
            number = int(value)
        except ValueError:
            self.fail(key, f"must be an integer, got {value!r}")
            return default
        if minimum is not None and number < minimum:
            self.fail(key, f"must be >= {minimum}, got {number}")
        if maximum is not None and number > maximum:
            self.fail(key, f"must be <= {maximum}, got {number}")
        return number

    def boolean(self, key: str, default: bool) -> bool:
        value = self._raw(key)
        if value is None:
            return default
        lowered = value.lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        self.fail(key, f"must be a boolean, got {value!r}")
        return default

    def duration(self, key: str, default: float) -> float:
        """A duration in seconds. Accepts Go-style values (``90s``, ``5m``, ``1h30m``)
        or a plain number of seconds."""
        value = self._raw(key)
        if value is None:
            return default
        try:
            return parse_duration(value)
        except ValueError:
            self.fail(key, f"must be a duration such as 30s or 15m, got {value!r}")
            return default

    def string_list(self, key: str, default: list[str]) -> list[str]:
        value = self._raw(key)
        if value is None:
            return list(default)
        return [item.strip() for item in value.split(",") if item.strip()]

    def raise_if_errors(self) -> None:
        if self._errors:
            raise ConfigError(self.errors)


def parse_duration(value: str) -> float:
    """Parses ``1h30m``, ``250ms``, ``45s`` or a plain number of seconds."""
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        if seconds < 0:
            raise ValueError(value)
        return seconds
    pos = 0
    total = 0.0
    for match in _DURATION_RE.finditer(value):
        if match.start() != pos:
            raise ValueError(value)
        total += float(match.group(1)) * _DURATION_UNITS[match.group(2)]
        pos = match.end()
    if pos == 0 or pos != len(value):
        raise ValueError(value)
    return total
