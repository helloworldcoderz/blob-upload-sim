"""Coordinates one run: config -> scan -> azcopy attempts -> summary -> exit code.

Exit codes and log events: specs/001-cross-env-blob-upload/contracts/cli-contract.md
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess
import time
from collections.abc import Callable, Mapping
from typing import Any

from . import command, config, logging_setup, redact, runner, scan
from .runner import ErrorClass

log = logging.getLogger("blob_upload")

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_CONFIG = 2
EXIT_TRANSFER = 3
EXIT_REMOTE = 4

_EXIT_FOR_CLASS = {
    ErrorClass.NONE: EXIT_OK,
    ErrorClass.TRANSIENT: EXIT_TRANSFER,
    ErrorClass.TIMEOUT: EXIT_TRANSFER,
    ErrorClass.AUTH: EXIT_REMOTE,
    ErrorClass.PERMISSION: EXIT_REMOTE,
    ErrorClass.CONTAINER_NOT_FOUND: EXIT_REMOTE,
    ErrorClass.AZCOPY_MISSING: EXIT_INTERNAL,
}


def main(
    environ: Mapping[str, str] | None = None,
    *,
    run_process: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    environ = os.environ if environ is None else environ
    started = time.monotonic()

    # Register the raw password before anything can be logged, so even the
    # config-error path cannot leak it (Principle I).
    redact.register(environ.get("CERT_PASSWORD"))
    level = (environ.get("LOG_LEVEL") or "INFO").strip().upper()
    logging_setup.configure(level if level in config.LOG_LEVELS else "INFO")

    summary: dict[str, Any] = {
        "files_found": 0,
        "uploaded": 0,
        "skipped": 0,
        "failed": 0,
        "skipped_symlinks": 0,
        "bytes_uploaded": 0,
        "attempts": 0,
        "failures": [],
        "error": None,
    }
    exit_code = EXIT_INTERNAL
    try:
        exit_code = _run(environ, summary, run_process, sleep)
    except Exception as exc:  # noqa: BLE001 - any unexpected error must still exit non-zero
        log.error("Unexpected error: %s", exc, exc_info=True, extra={"event": "run.error"})
        summary["error"] = f"unexpected error: {type(exc).__name__}: {exc}"
        exit_code = EXIT_INTERNAL
    finally:
        _emit_summary(summary, exit_code, time.monotonic() - started)
    return exit_code


def _run(
    environ: Mapping[str, str],
    summary: dict[str, Any],
    run_process: Callable[..., subprocess.CompletedProcess],
    sleep: Callable[[float], None],
) -> int:
    try:
        cfg = config.load(environ)
    except config.ConfigError as exc:
        log.error(
            "Configuration is invalid",
            extra={
                "event": "config.invalid",
                "problems": [{"variable": name, "reason": reason} for name, reason in exc.problems],
            },
        )
        summary["error"] = str(exc)
        return EXIT_CONFIG
    redact.register(cfg.cert_password.reveal())

    invocation = command.build(cfg)
    log.info(
        "Starting upload",
        extra={
            "event": "run.start",
            "source_path": str(cfg.source_path),
            "destination_url": invocation.destination_url,
            "max_retries": cfg.max_retries,
        },
    )

    try:
        found = scan.scan(cfg.source_path)
    except scan.SourceError as exc:
        log.error(
            "Source path cannot be read",
            extra={"event": "config.invalid", "problems": [{"variable": "SOURCE_PATH", "reason": str(exc)}]},
        )
        summary["error"] = f"SOURCE_PATH: {exc}"
        return EXIT_CONFIG
    summary["files_found"] = found.file_count
    summary["skipped_symlinks"] = len(found.skipped_symlinks)
    log.info(
        "Source scanned",
        extra={
            "event": "scan.done",
            "files_found": found.file_count,
            "total_bytes": found.total_bytes,
            "skipped_symlinks": len(found.skipped_symlinks),
        },
    )

    attempt_fn = functools.partial(
        runner.run_once, base_env=environ, run_process=run_process, source_root=cfg.source_path
    )
    attempts = runner.run_with_retries(invocation, cfg, run_once_fn=attempt_fn, sleep=sleep)
    last = attempts[-1]

    summary["attempts"] = len(attempts)
    summary["uploaded"] = last.transferred
    summary["failed"] = last.failed
    summary["bytes_uploaded"] = last.bytes_transferred
    # azcopy sync may not count unchanged files at all; derive them from the scan when it doesn't.
    summary["skipped"] = last.skipped or max(found.file_count - last.transferred - last.failed, 0)
    summary["failures"] = [{"path": f.path, "reason": f.reason} for f in last.failed_files]
    summary["error"] = last.error

    exit_code = _EXIT_FOR_CLASS[last.error_class]
    if exit_code == EXIT_OK and found.unreadable:
        # Files under these folders were never seen, so "every file is present" is unproven (FR-012).
        summary["failures"] += [{"path": p, "reason": "directory not readable"} for p in found.unreadable]
        summary["error"] = f"{len(found.unreadable)} source folder(s) could not be read"
        exit_code = EXIT_TRANSFER
    return exit_code


def _emit_summary(summary: dict[str, Any], exit_code: int, duration: float) -> None:
    ok = exit_code == EXIT_OK
    log.log(
        logging.INFO if ok else logging.ERROR,
        "Upload succeeded" if ok else "Upload failed",
        extra={
            "event": "run.summary",
            "status": "success" if ok else "failure",
            "exit_code": exit_code,
            "duration_seconds": round(duration, 3),
            **summary,
        },
    )
