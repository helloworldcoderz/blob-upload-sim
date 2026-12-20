"""Runs azcopy, parses its JSON-lines output and decides the outcome of each attempt.

Contracts: specs/001-cross-env-blob-upload/contracts/azcopy-invocation.md,
           specs/001-cross-env-blob-upload/data-model.md § AttemptResult
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import redact as _redact
from .command import AzcopyInvocation, child_env, jobs_show_argv

if TYPE_CHECKING:
    from .config import Config

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# azcopy output mapping. Adjust here after checking the pinned release (quickstart §6).
# ---------------------------------------------------------------------------

#: EndOfJob summary field -> candidate azcopy names, first match wins.
#: Checked against the azcopy 10.34.2 binary on 2026-12-20 (quickstart §6 item 2).
SUMMARY_FIELDS: dict[str, tuple[str, ...]] = {
    "job_status": ("JobStatus",),
    "transferred": ("TransfersCompleted",),
    "failed": ("TransfersFailed",),
    "skipped": ("TransfersSkipped",),
    "bytes_transferred": ("TotalBytesTransferred", "BytesOverWire"),
}
JOB_ID_FIELDS: tuple[str, ...] = ("JobID", "JobId", "jobId")
FAILED_TRANSFERS_FIELDS: tuple[str, ...] = ("FailedTransfers",)

#: Job statuses that mean "nothing went wrong". Skips are deliberate, not failures.
SUCCESS_STATUSES = frozenset({"Completed", "CompletedWithSkipped"})

#: Output azcopy sync prints when there is nothing to transfer (it may omit EndOfJob then).
#: azcopy 10.34.2 says "No transfers were scheduled."; the other phrases are defensive.
ALREADY_IN_SYNC = re.compile(r"(?i)no transfers? (?:were|was) scheduled|already in sync|nothing to sync")

#: Lists of per-transfer details in `azcopy jobs show` output.
TRANSFER_LIST_FIELDS: tuple[str, ...] = ("Details", "Transfers", "FailedTransfers")

JOBS_SHOW_TIMEOUT_SECONDS = 60


class ErrorClass(Enum):
    NONE = "none"
    TRANSIENT = "transient"
    AUTH = "auth"
    PERMISSION = "permission"
    CONTAINER_NOT_FOUND = "container_not_found"
    TIMEOUT = "timeout"
    AZCOPY_MISSING = "azcopy_missing"


RETRYABLE = frozenset({ErrorClass.TRANSIENT, ErrorClass.TIMEOUT})

#: Failures that will not go away by retrying (FR-011). Matched against redacted output, in order.
ERROR_PATTERNS: tuple[tuple[ErrorClass, re.Pattern[str]], ...] = (
    (
        ErrorClass.AUTH,
        re.compile(
            r"(?i)AADSTS\d+|failed to perform (?:auto[- ]?)?login|login failed"
            r"|failed to (?:read|parse|decode|load) (?:the )?certificate|pkcs12"
        ),
    ),
    (
        ErrorClass.PERMISSION,
        re.compile(
            r"(?i)AuthorizationPermissionMismatch|AuthorizationFailure|AuthorizationFailed"
            r"|RESPONSE STATUS: 403|This request is not authorized"
        ),
    ),
    (
        ErrorClass.CONTAINER_NOT_FOUND,
        re.compile(r"(?i)ContainerNotFound|The specified container does not exist"),
    ),
)


@dataclass(frozen=True)
class FailedFile:
    path: str
    reason: str


@dataclass
class ParsedOutput:
    job_id: str | None = None
    job_status: str | None = None
    transferred: int = 0
    failed: int = 0
    skipped: int = 0
    bytes_transferred: int = 0
    has_summary: bool = False
    errors: list[str] = field(default_factory=list)
    failed_files: tuple[FailedFile, ...] = ()


@dataclass(frozen=True)
class AttemptResult:
    attempt: int
    exit_code: int | None
    job_id: str | None
    job_status: str | None
    transferred: int
    skipped: int
    failed: int
    bytes_transferred: int
    failed_files: tuple[FailedFile, ...]
    error_class: ErrorClass
    duration_seconds: float
    error: str | None = None


# ---------------------------------------------------------------------------
# Parsing (pure)
# ---------------------------------------------------------------------------


def parse_line(raw: str) -> tuple[str, str, dict[str, Any] | None]:
    """Return (message_type, content_text, content_object) for one stdout line."""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return "Raw", raw, None
    if not isinstance(obj, dict):
        return "Raw", raw, None
    message_type = str(obj.get("MessageType") or "Unknown")
    content = obj.get("MessageContent", "")
    if isinstance(content, dict):
        return message_type, json.dumps(content), content
    text = content if isinstance(content, str) else json.dumps(content)
    if text.lstrip().startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return message_type, text, parsed
        except ValueError:
            pass
    return message_type, text, None


def _first(obj: Mapping[str, Any], names: Iterable[str], default: Any = None) -> Any:
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return default


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _failed_files(
    summary: Mapping[str, Any],
    source_root: Path | None,
    fields: tuple[str, ...] = FAILED_TRANSFERS_FIELDS,
) -> tuple[FailedFile, ...]:
    items = _first(summary, fields, []) or []
    out: list[FailedFile] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        src = str(item.get("Src") or item.get("Source") or item.get("Dst") or "?")
        reason = str(item.get("ErrorCode") or item.get("ErrorMsg") or item.get("TransferStatus") or "failed")
        out.append(FailedFile(_relative(src, source_root), reason))
    return tuple(out)


def _relative(path: str, source_root: Path | None) -> str:
    if source_root is not None:
        try:
            return Path(os.path.relpath(path, source_root)).as_posix()
        except ValueError:
            pass
    return path


def parse_output(lines: Iterable[str], source_root: Path | None = None) -> ParsedOutput:
    parsed = ParsedOutput()
    for raw in lines:
        if not raw.strip():
            continue
        message_type, text, obj = parse_line(raw)
        if message_type == "Init" and obj:
            parsed.job_id = _first(obj, JOB_ID_FIELDS, parsed.job_id)
        elif message_type == "EndOfJob" and obj is not None:
            parsed.has_summary = True
            parsed.job_id = _first(obj, JOB_ID_FIELDS, parsed.job_id)
            parsed.job_status = _first(obj, SUMMARY_FIELDS["job_status"])
            parsed.transferred = _as_int(_first(obj, SUMMARY_FIELDS["transferred"], 0))
            parsed.failed = _as_int(_first(obj, SUMMARY_FIELDS["failed"], 0))
            parsed.skipped = _as_int(_first(obj, SUMMARY_FIELDS["skipped"], 0))
            parsed.bytes_transferred = _as_int(_first(obj, SUMMARY_FIELDS["bytes_transferred"], 0))
            parsed.failed_files = _failed_files(obj, source_root)
        elif message_type == "Error":
            parsed.errors.append(text)
    return parsed


def is_success(exit_code: int | None, parsed: ParsedOutput) -> bool:
    """All three signals must agree (research R5). A missing summary is never a success."""
    return (
        exit_code == 0
        and parsed.has_summary
        and parsed.job_status in SUCCESS_STATUSES
        and parsed.failed == 0
    )


def classify(exit_code: int | None, parsed: ParsedOutput, output_text: str) -> ErrorClass:
    """data-model.md AttemptResult.error_class rule. Success is decided first."""
    if is_success(exit_code, parsed):
        return ErrorClass.NONE
    for error_class, pattern in ERROR_PATTERNS:
        if pattern.search(output_text):
            return error_class
    return ErrorClass.TRANSIENT


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

RunProcess = Callable[..., subprocess.CompletedProcess]


def _output_level(message_type: str, from_stderr: bool) -> int:
    if message_type == "Error":
        return logging.ERROR
    if from_stderr:
        return logging.WARNING
    return logging.DEBUG


def run_once(
    invocation: AzcopyInvocation,
    attempt: int,
    timeout: float,
    *,
    base_env: Mapping[str, str] | None = None,
    run_process: RunProcess = subprocess.run,
    source_root: Path | None = None,
    redactor: _redact.Redactor | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AttemptResult:
    r = redactor or _redact.default
    env = child_env(os.environ if base_env is None else base_env, invocation)
    log.info(
        "Starting azcopy (attempt %d)",
        attempt,
        extra={"event": "azcopy.start", "attempt": attempt, "argv": [r.redact(a) for a in invocation.argv]},
    )
    started = clock()
    timed_out = False
    try:
        completed = run_process(
            list(invocation.argv), env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
        exit_code: int | None = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout, stderr = exc.stdout, exc.stderr
    except OSError:
        # The binary is missing or not executable. Not retried.
        return _finish(
            attempt, None, ParsedOutput(), ErrorClass.AZCOPY_MISSING, clock() - started, "",
            error="azcopy executable not found or not runnable",
        )

    # Redact each stream as a whole, not line by line: a multi-line PEM block only matches
    # the BEGIN...END pattern when its lines are seen together.
    stdout_lines = r.redact(_text(stdout)).splitlines()
    stderr_lines = r.redact(_text(stderr)).splitlines()

    for line in stdout_lines:
        if not line.strip():
            continue
        message_type, text, _ = parse_line(line)
        log.log(
            _output_level(message_type, False),
            text[:2000],
            extra={"event": "azcopy.output", "attempt": attempt, "message_type": message_type, "content": text[:2000]},
        )
    for line in stderr_lines:
        if line.strip():
            log.warning(
                line[:2000],
                extra={"event": "azcopy.output", "attempt": attempt, "message_type": "Stderr", "content": line[:2000]},
            )

    parsed = parse_output(stdout_lines, source_root)
    all_text = "\n".join(stdout_lines + stderr_lines)
    if exit_code == 0 and not parsed.has_summary and ALREADY_IN_SYNC.search(all_text):
        parsed.has_summary = True
        parsed.job_status = "Completed"

    if timed_out:
        error_class = ErrorClass.TIMEOUT
        error = f"azcopy did not finish within {timeout:g} seconds"
    else:
        error_class = classify(exit_code, parsed, all_text)
        error = None

    if error_class is not ErrorClass.NONE and parsed.failed and not parsed.failed_files and parsed.job_id:
        parsed.failed_files = fetch_failed_files(
            parsed.job_id, env, run_process=run_process, source_root=source_root,
            azcopy=invocation.argv[0], redactor=r,
        )
    return _finish(attempt, exit_code, parsed, error_class, clock() - started, all_text, error)


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def fetch_failed_files(
    job_id: str,
    env: Mapping[str, str],
    *,
    run_process: RunProcess = subprocess.run,
    source_root: Path | None = None,
    azcopy: str = "azcopy",
    redactor: _redact.Redactor | None = None,
) -> tuple[FailedFile, ...]:
    """List the failed transfers of a job. Never raises: on any problem it returns ()."""
    r = redactor or _redact.default
    try:
        completed = run_process(
            list(jobs_show_argv(job_id, azcopy)), env=dict(env), capture_output=True, text=True,
            timeout=JOBS_SHOW_TIMEOUT_SECONDS, check=False,
        )
        files: list[FailedFile] = []
        for line in r.redact(_text(completed.stdout)).splitlines():
            _, _, obj = parse_line(line)
            if obj:
                files.extend(_failed_files(obj, source_root, TRANSFER_LIST_FIELDS))
        return tuple(files)
    except Exception as exc:  # noqa: BLE001 - per contract, this lookup must not fail the run
        log.warning(
            "Could not list failed files: %s",
            type(exc).__name__,
            extra={"event": "azcopy.jobs_show_failed", "job_id": job_id},
        )
        return ()


def run_with_retries(
    invocation: AzcopyInvocation,
    config: Config,
    *,
    run_once_fn: Callable[[AzcopyInvocation, int, float], AttemptResult] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[AttemptResult]:
    """Up to 1 + config.max_retries attempts; backoff base * 2^(n-1). Permanent failures stop at once."""
    attempt_fn = run_once_fn or run_once
    results: list[AttemptResult] = []
    for attempt in range(1, config.max_retries + 2):
        result = attempt_fn(invocation, attempt, config.azcopy_timeout_seconds)
        results.append(result)
        if result.error_class not in RETRYABLE or attempt > config.max_retries:
            break
        delay = config.retry_backoff_seconds * 2 ** (attempt - 1)
        log.warning(
            "Attempt %d failed (%s); retrying in %gs",
            attempt,
            result.error_class.value,
            delay,
            extra={
                "event": "retry.wait",
                "attempt": attempt,
                "next_attempt": attempt + 1,
                "sleep_seconds": delay,
                "reason": result.error_class.value,
            },
        )
        sleep(delay)
    return results


def _first_error(parsed: ParsedOutput, all_text: str) -> str | None:
    if parsed.errors:
        return parsed.errors[0][:500]
    lines = [line for line in all_text.splitlines() if line.strip()]
    return lines[-1][:500] if lines else None


def _finish(
    attempt: int,
    exit_code: int | None,
    parsed: ParsedOutput,
    error_class: ErrorClass,
    duration: float,
    all_text: str,
    error: str | None = None,
) -> AttemptResult:
    result = AttemptResult(
        attempt=attempt,
        exit_code=exit_code,
        job_id=parsed.job_id,
        job_status=parsed.job_status,
        transferred=parsed.transferred,
        skipped=parsed.skipped,
        failed=parsed.failed,
        bytes_transferred=parsed.bytes_transferred,
        failed_files=parsed.failed_files,
        error_class=error_class,
        duration_seconds=round(duration, 3),
        error=None if error_class is ErrorClass.NONE else (error or _first_error(parsed, all_text)),
    )
    log.log(
        logging.INFO if error_class is ErrorClass.NONE else logging.WARNING,
        "azcopy attempt %d finished: %s",
        attempt,
        error_class.value,
        extra={
            "event": "azcopy.end",
            "attempt": attempt,
            "exit_code": exit_code,
            "job_status": result.job_status,
            "transferred": result.transferred,
            "skipped": result.skipped,
            "failed": result.failed,
            "error_class": error_class.value,
        },
    )
    return result
