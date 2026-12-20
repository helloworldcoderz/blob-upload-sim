"""Loads and validates job settings from environment variables (Constitution Principle II).

Contract: specs/001-cross-env-blob-upload/contracts/environment.md
Field rules: specs/001-cross-env-blob-upload/data-model.md § Config
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .command import normalize_prefix

DEFAULT_CERT_PATH = "/var/run/secrets/blob-upload/cert.pfx"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

_GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
_CONTAINER = re.compile(r"^(?!.*--)[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")

# Reasons reported in ConfigError. Values are never included.
MISSING = "missing"
INVALID = "invalid format"
OUT_OF_RANGE = "out of range"
NOT_FOUND = "not found"
NOT_DIR = "not a directory"
NOT_FILE = "not a file"
NOT_READABLE = "not readable"


class Secret:
    """Holds a secret value. Its repr and str never show the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "***"


@dataclass(frozen=True)
class Config:
    client_id: str
    tenant_id: str
    storage_account: str
    container: str
    source_path: Path
    destination_prefix: str | None
    cert_path: Path
    cert_password: Secret
    max_retries: int
    retry_backoff_seconds: float
    azcopy_timeout_seconds: int
    log_level: str


class ConfigError(Exception):
    """One or more settings are missing or invalid. Lists variable names and reasons only."""

    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = problems
        detail = ", ".join(f"{name} ({reason})" for name, reason in problems)
        super().__init__(f"invalid configuration: {detail}")


def load(environ: Mapping[str, str]) -> Config:
    problems: list[tuple[str, str]] = []

    def get(name: str) -> str | None:
        value = environ.get(name)
        if value is None or not value.strip():
            return None
        return value.strip()

    def required(name: str, pattern: re.Pattern[str]) -> str:
        value = get(name)
        if value is None:
            problems.append((name, MISSING))
            return ""
        if not pattern.match(value):
            problems.append((name, INVALID))
        return value

    def number(name: str, default: float, low: float, high: float, cast: type) -> float:
        raw = get(name)
        if raw is None:
            return default
        try:
            value = cast(raw)
        except ValueError:
            problems.append((name, INVALID))
            return default
        if not low <= value <= high:
            problems.append((name, OUT_OF_RANGE))
        return value

    client_id = required("AZURE_CLIENT_ID", _GUID)
    tenant_id = required("AZURE_TENANT_ID", _GUID)
    account = required("STORAGE_ACCOUNT_NAME", _ACCOUNT)
    container = required("STORAGE_CONTAINER_NAME", _CONTAINER)

    source_raw = get("SOURCE_PATH")
    source_path = Path(source_raw) if source_raw else Path()
    if source_raw is None:
        problems.append(("SOURCE_PATH", MISSING))
    elif not source_path.exists():
        problems.append(("SOURCE_PATH", NOT_FOUND))
    elif not source_path.is_dir():
        problems.append(("SOURCE_PATH", NOT_DIR))
    elif not os.access(source_path, os.R_OK | os.X_OK):
        problems.append(("SOURCE_PATH", NOT_READABLE))

    prefix: str | None = None
    prefix_raw = environ.get("DESTINATION_PREFIX")
    if prefix_raw is not None:
        try:
            prefix = normalize_prefix(prefix_raw)
        except ValueError:
            problems.append(("DESTINATION_PREFIX", INVALID))

    cert_path = Path(get("CERT_PATH") or DEFAULT_CERT_PATH)
    if not cert_path.exists():
        problems.append(("CERT_PATH", NOT_FOUND))
    elif not cert_path.is_file():
        problems.append(("CERT_PATH", NOT_FILE))
    elif not os.access(cert_path, os.R_OK):
        problems.append(("CERT_PATH", NOT_READABLE))

    # The password is taken as-is (no stripping): whitespace may be part of it.
    password = Secret(environ.get("CERT_PASSWORD", ""))

    max_retries = number("MAX_RETRIES", 3, 0, 10, int)
    backoff = number("RETRY_BACKOFF_SECONDS", 10.0, 0, 300, float)
    timeout = number("AZCOPY_TIMEOUT_SECONDS", 900, 30, 21600, int)

    log_level = (get("LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        problems.append(("LOG_LEVEL", INVALID))

    if problems:
        raise ConfigError(problems)

    return Config(
        client_id=client_id,
        tenant_id=tenant_id,
        storage_account=account,
        container=container,
        source_path=source_path,
        destination_prefix=prefix,
        cert_path=cert_path,
        cert_password=password,
        max_retries=int(max_retries),
        retry_backoff_seconds=float(backoff),
        azcopy_timeout_seconds=int(timeout),
        log_level=log_level,
    )
