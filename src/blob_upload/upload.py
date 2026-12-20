"""Syncs a mounted folder into an Azure Blob container with `azcopy sync`.

Flow: read env vars -> build the azcopy command -> run it once -> log a JSON summary -> exit code.
azcopy does the real work: certificate sign-in, skipping unchanged files, per-request retries.

Contracts: specs/001-cross-env-blob-upload/contracts/
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TextIO
from urllib.parse import quote

EXIT_OK = 0  # every file uploaded or already up to date
EXIT_INTERNAL = 1  # unexpected error, or azcopy missing
EXIT_CONFIG = 2  # missing or invalid setting
EXIT_TRANSFER = 3  # azcopy reported a failure, or timed out

DEFAULT_CERT_PATH = "/var/run/secrets/blob-upload/cert.pfx"
DEFAULT_TIMEOUT_SECONDS = 900
REQUIRED = ("AZURE_CLIENT_ID", "AZURE_TENANT_ID", "STORAGE_ACCOUNT_NAME", "STORAGE_CONTAINER_NAME", "SOURCE_PATH")
SYNC_FLAGS = ("--recursive=true", "--delete-destination=false", "--put-md5", "--output-type=json", "--log-level=WARNING")
SUCCESS_STATUSES = ("Completed", "CompletedWithSkipped")
MASK = "***"


# --- Settings -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    client_id: str
    tenant_id: str
    account: str
    container: str
    source_path: str
    prefix: str  # "" means the container root
    cert_path: str
    timeout_seconds: int
    cert_password: str = field(repr=False, default="")


class ConfigError(Exception):
    def __init__(self, problems: list[tuple[str, str]]) -> None:
        self.problems = problems  # (variable name, reason); never the value
        super().__init__("invalid configuration: " + ", ".join(f"{n} ({r})" for n, r in problems))


def read_config(env: Mapping[str, str]) -> Config:
    problems: list[tuple[str, str]] = []
    value = {name: (env.get(name) or "").strip() for name in REQUIRED}
    problems += [(name, "missing") for name, v in value.items() if not v]

    if value["SOURCE_PATH"] and not os.path.isdir(value["SOURCE_PATH"]):
        problems.append(("SOURCE_PATH", "not a directory"))

    cert_path = (env.get("CERT_PATH") or "").strip() or DEFAULT_CERT_PATH
    if not os.path.isfile(cert_path):
        problems.append(("CERT_PATH", "not found"))

    prefix = (env.get("DESTINATION_PREFIX") or "").strip().strip("/")
    if "\\" in prefix or (prefix and any(s in ("", ".", "..") for s in prefix.split("/"))):
        problems.append(("DESTINATION_PREFIX", "invalid"))

    timeout = DEFAULT_TIMEOUT_SECONDS
    raw_timeout = (env.get("AZCOPY_TIMEOUT_SECONDS") or "").strip()
    if raw_timeout:
        timeout = int(raw_timeout) if raw_timeout.isdigit() else 0
        if timeout <= 0:
            problems.append(("AZCOPY_TIMEOUT_SECONDS", "invalid"))

    if problems:
        raise ConfigError(problems)
    return Config(
        client_id=value["AZURE_CLIENT_ID"],
        tenant_id=value["AZURE_TENANT_ID"],
        account=value["STORAGE_ACCOUNT_NAME"],
        container=value["STORAGE_CONTAINER_NAME"],
        source_path=value["SOURCE_PATH"],
        prefix=prefix,
        cert_path=cert_path,
        timeout_seconds=timeout,
        cert_password=env.get("CERT_PASSWORD", ""),  # not stripped: spaces may be part of it
    )


# --- Command (pure) -------------------------------------------------------------------------


def destination_url(cfg: Config) -> str:
    url = f"https://{cfg.account}.blob.core.windows.net/{cfg.container}"
    if cfg.prefix:
        url += "/" + "/".join(quote(segment, safe="") for segment in cfg.prefix.split("/"))
    return url


def build_command(cfg: Config) -> tuple[list[str], dict[str, str]]:
    """Return (argv, env overrides). Credentials go only in the env overrides, never in argv."""
    argv = ["azcopy", "sync", cfg.source_path, destination_url(cfg), *SYNC_FLAGS]
    env = {
        "AZCOPY_AUTO_LOGIN_TYPE": "SPN",
        "AZCOPY_SPA_APPLICATION_ID": cfg.client_id,
        "AZCOPY_TENANT_ID": cfg.tenant_id,
        "AZCOPY_SPA_CERT_PATH": cfg.cert_path,
        "AZCOPY_DISABLE_SYSLOG": "true",
    }
    if cfg.cert_password:
        env["AZCOPY_SPA_CERT_PASSWORD"] = cfg.cert_password
    return argv, env


# --- azcopy output --------------------------------------------------------------------------


@dataclass
class AzcopyResult:
    job_status: str | None = None
    uploaded: int = 0
    skipped: int = 0
    failed: int = 0
    bytes_uploaded: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def parse_output(stdout: str) -> AzcopyResult:
    """Read azcopy's --output-type=json lines: collect Error messages and the EndOfJob totals."""
    result = AzcopyResult()
    for line in stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        kind, content = message.get("MessageType"), message.get("MessageContent", "")
        if kind == "Error":
            result.errors.append(str(content))
        elif kind == "EndOfJob":
            try:
                end = json.loads(content) if isinstance(content, str) else content
            except ValueError:
                continue
            if not isinstance(end, dict):
                continue
            result.job_status = end.get("JobStatus")
            result.uploaded = int(end.get("TransfersCompleted") or 0)
            result.skipped = int(end.get("TransfersSkipped") or 0)
            result.failed = int(end.get("TransfersFailed") or 0)
            result.bytes_uploaded = int(end.get("TotalBytesTransferred") or 0)
            result.failures = [
                {"path": str(f.get("Src") or f.get("Dst") or "?"), "reason": str(f.get("ErrorCode") or "failed")}
                for f in end.get("FailedTransfers") or []
                if isinstance(f, dict)
            ]
    return result


# --- Logging --------------------------------------------------------------------------------


class JsonLog:
    """Writes one JSON object per line to stdout. Every string is masked before it is written."""

    def __init__(self, secrets: list[str], stream: TextIO | None = None) -> None:
        self.secrets = [s for s in secrets if s]
        self.stream = stream

    def mask(self, value: Any) -> Any:
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, MASK)
            return value
        if isinstance(value, dict):
            return {k: self.mask(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.mask(v) for v in value]
        return value

    def __call__(self, level: str, event: str, msg: str, **fields: Any) -> None:
        ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        record = {"ts": ts, "level": level, "event": event, "msg": msg, **fields}
        print(json.dumps(self.mask(record), ensure_ascii=False, default=str), file=self.stream or sys.stdout, flush=True)


# --- Run ------------------------------------------------------------------------------------


def count_files(root: str) -> int:
    return sum(len(files) for _, _, files in os.walk(root))


def main(
    environ: Mapping[str, str] | None = None,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    stream: TextIO | None = None,
) -> int:
    environ = os.environ if environ is None else environ
    started = time.monotonic()
    log = JsonLog([environ.get("CERT_PASSWORD", "")], stream)
    summary: dict[str, Any] = {
        "files_found": 0, "uploaded": 0, "skipped": 0, "failed": 0, "bytes_uploaded": 0, "failures": [], "error": None,
    }
    try:
        code = _run(environ, run, log, summary)
    except Exception as exc:  # noqa: BLE001 - any surprise must still end in a non-zero exit
        summary["error"] = f"unexpected error: {type(exc).__name__}: {exc}"
        code = EXIT_INTERNAL
    ok = code == EXIT_OK
    log(
        "INFO" if ok else "ERROR", "run.summary", "Upload succeeded" if ok else "Upload failed",
        status="success" if ok else "failure", exit_code=code,
        duration_seconds=round(time.monotonic() - started, 3), **summary,
    )
    return code


def _run(environ: Mapping[str, str], run: Callable[..., Any], log: JsonLog, summary: dict[str, Any]) -> int:
    try:
        cfg = read_config(environ)
    except ConfigError as exc:
        problems = [{"variable": name, "reason": reason} for name, reason in exc.problems]
        log("ERROR", "config.invalid", "Configuration is invalid", problems=problems)
        summary["error"] = str(exc)
        return EXIT_CONFIG

    argv, overrides = build_command(cfg)
    summary["files_found"] = count_files(cfg.source_path)
    log("INFO", "run.start", "Starting upload", source_path=cfg.source_path,
        destination_url=argv[3], files_found=summary["files_found"], argv=argv)

    # The password lives under one name only in the child: AZCOPY_SPA_CERT_PASSWORD.
    child_env = {k: v for k, v in environ.items() if k != "CERT_PASSWORD"} | overrides
    try:
        proc = run(argv, env=child_env, capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=cfg.timeout_seconds, check=False)
    except subprocess.TimeoutExpired:
        summary["error"] = f"azcopy did not finish within {cfg.timeout_seconds} seconds"
        return EXIT_TRANSFER
    except OSError:
        summary["error"] = "azcopy executable not found or not runnable"
        return EXIT_INTERNAL

    # Mask whole streams before splitting them, so a password containing a newline is still caught.
    result = parse_output(log.mask(proc.stdout or ""))
    stderr_lines = [line for line in log.mask(proc.stderr or "").splitlines() if line.strip()]
    for error in result.errors:
        log("ERROR", "azcopy.error", error)
    for line in stderr_lines:
        log("WARNING", "azcopy.stderr", line)

    summary.update(uploaded=result.uploaded, failed=result.failed,
                   bytes_uploaded=result.bytes_uploaded, failures=result.failures)
    # azcopy sync does not count unchanged files, so work them out from the file count.
    summary["skipped"] = result.skipped or max(summary["files_found"] - result.uploaded - result.failed, 0)

    if proc.returncode == 0 and result.failed == 0 and result.job_status in (None, *SUCCESS_STATUSES):
        return EXIT_OK
    summary["error"] = (result.errors or stderr_lines or [f"azcopy exited with code {proc.returncode}"])[0][:500]
    return EXIT_TRANSFER
