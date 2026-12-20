"""Builds the azcopy invocation from Config. Pure: no I/O, no environment reads.

Contract: specs/001-cross-env-blob-upload/contracts/azcopy-invocation.md
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .config import Config

BLOB_ENDPOINT_SUFFIX = "blob.core.windows.net"

# The only place the azcopy flags are defined. See the contract for why each is (not) here.
SYNC_FLAGS: tuple[str, ...] = (
    "--recursive=true",
    "--delete-destination=false",
    "--put-md5",
    "--output-type=json",
    "--log-level=WARNING",
)

# Removed from the child environment once mapped, so the secret lives under one name only.
_SOURCE_SECRET_VARS = ("CERT_PASSWORD",)


def normalize_prefix(raw: str | None) -> str | None:
    """Return the destination prefix without surrounding slashes, or None if empty.

    Raises ValueError for backslashes, empty segments and '.'/'..' segments.
    The result is not percent-encoded; destination_url() does that.
    """
    if raw is None:
        return None
    if "\\" in raw:
        raise ValueError("backslash in prefix")
    stripped = raw.strip("/")
    if not stripped:
        return None
    for segment in stripped.split("/"):
        if segment in ("", ".", ".."):
            raise ValueError("invalid prefix segment")
    return stripped


def destination_url(config: Config) -> str:
    url = f"https://{config.storage_account}.{BLOB_ENDPOINT_SUFFIX}/{config.container}"
    if config.destination_prefix:
        url += "/" + "/".join(quote(seg, safe="") for seg in config.destination_prefix.split("/"))
    return url


@dataclass(frozen=True)
class AzcopyInvocation:
    argv: tuple[str, ...]
    # Holds the certificate password: excluded from repr and never logged.
    env_overrides: Mapping[str, str] = field(repr=False)
    destination_url: str

    def __repr__(self) -> str:
        keys = ", ".join(sorted(self.env_overrides))
        return f"AzcopyInvocation(argv={self.argv!r}, env_overrides=<keys: {keys}>, destination_url={self.destination_url!r})"


def build(config: Config, azcopy: str = "azcopy") -> AzcopyInvocation:
    url = destination_url(config)
    argv = (azcopy, "sync", str(config.source_path), url, *SYNC_FLAGS)
    env = {
        "AZCOPY_AUTO_LOGIN_TYPE": "SPN",
        "AZCOPY_SPA_APPLICATION_ID": config.client_id,
        "AZCOPY_TENANT_ID": config.tenant_id,
        "AZCOPY_SPA_CERT_PATH": str(config.cert_path),
        "AZCOPY_DISABLE_SYSLOG": "true",
    }
    if config.cert_password:
        env["AZCOPY_SPA_CERT_PASSWORD"] = config.cert_password.reveal()
    return AzcopyInvocation(argv=argv, env_overrides=MappingProxyType(env), destination_url=url)


def child_env(base_env: Mapping[str, str], invocation: AzcopyInvocation) -> dict[str, str]:
    """Environment for the azcopy process: base env without source secrets, plus the overrides."""
    env = {k: v for k, v in base_env.items() if k not in _SOURCE_SECRET_VARS}
    env.update(invocation.env_overrides)
    return env


def jobs_show_argv(job_id: str, azcopy: str = "azcopy") -> tuple[str, ...]:
    return (azcopy, "jobs", "show", job_id, "--with-status=Failed", "--output-type=json")
