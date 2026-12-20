from __future__ import annotations

import json

import pytest

from blob_upload import config, runner
from blob_upload.command import build
from blob_upload.runner import ErrorClass, parse_output, run_once

from . import azcopy_samples as az
from .conftest import FAKE_PASSWORD


@pytest.fixture
def inv(base_env):
    return build(config.load(base_env))


# --- parsing (US1) ----------------------------------------------------------


def test_parse_full_run():
    parsed = parse_output(az.output(az.init(), az.progress(), az.end(transferred=3, bytes_=999)).splitlines())
    assert parsed.job_id == az.JOB_ID
    assert parsed.job_status == "Completed"
    assert (parsed.transferred, parsed.failed, parsed.skipped) == (3, 0, 0)
    assert parsed.bytes_transferred == 999
    assert parsed.has_summary


def test_parse_tolerates_non_json_lines():
    lines = ["INFO: starting", "", "{not json", az.init(), "[1, 2]", az.end()]
    parsed = parse_output(lines)
    assert parsed.job_id == az.JOB_ID and parsed.has_summary


def test_parse_message_content_as_object():
    raw = json.dumps({"MessageType": "EndOfJob", "MessageContent": {"JobStatus": "Completed", "TransfersCompleted": 2}})
    parsed = parse_output([raw])
    assert parsed.job_status == "Completed" and parsed.transferred == 2


def test_parse_copy_style_field_names():
    raw = az.line("EndOfJob", {"JobStatus": "Completed", "TransfersCompleted": 4, "TransfersFailed": 1, "TransfersSkipped": 2, "BytesOverWire": 7})
    parsed = parse_output([raw])
    assert (parsed.transferred, parsed.failed, parsed.skipped, parsed.bytes_transferred) == (4, 1, 2, 7)


def test_parse_no_summary():
    parsed = parse_output([az.init(), az.progress()])
    assert not parsed.has_summary
    assert parsed.job_status is None


def test_parse_collects_error_messages():
    parsed = parse_output([az.error("failed to perform auto-login: AADSTS700027")])
    assert "AADSTS700027" in parsed.errors[0]


def test_parse_failed_transfers_from_summary(source_dir):
    failed = [{"Src": str(source_dir / "sub" / "f.txt"), "Dst": "https://x/f.txt", "ErrorCode": 403}]
    parsed = parse_output([az.end(status="CompletedWithErrors", failed=1, failed_transfers=failed)])
    assert parsed.failed_files[0].reason == "403"
    assert parsed.failed_files[0].path.endswith("f.txt")


# --- run_once (US1) ---------------------------------------------------------


def test_run_once_success(inv):
    proc = az.FakeProcess((0, az.output(az.init(), az.end(transferred=3, bytes_=50)), ""))
    result = run_once(inv, attempt=1, timeout=900, base_env={"PATH": "/bin"}, run_process=proc)
    assert result.attempt == 1
    assert result.exit_code == 0
    assert result.job_id == az.JOB_ID
    assert result.job_status == "Completed"
    assert (result.transferred, result.skipped, result.failed) == (3, 0, 0)
    assert result.bytes_transferred == 50
    assert result.error_class is ErrorClass.NONE
    assert result.duration_seconds >= 0


def test_run_once_passes_argv_env_and_timeout(inv):
    proc = az.FakeProcess((0, az.output(az.end()), ""))
    run_once(inv, attempt=1, timeout=123, base_env={"PATH": "/bin", "HOME": "/tmp"}, run_process=proc)
    call = proc.calls[0]
    assert call["argv"] == list(inv.argv)
    assert call["timeout"] == 123
    assert call["env"]["PATH"] == "/bin"
    assert call["env"]["HOME"] == "/tmp"
    assert call["env"]["AZCOPY_AUTO_LOGIN_TYPE"] == "SPN"


def test_run_once_logs_output(inv, caplog):
    caplog.set_level("DEBUG")
    proc = az.FakeProcess((0, az.output(az.init(), az.end()), "a warning on stderr"))
    run_once(inv, attempt=1, timeout=900, base_env={}, run_process=proc)
    events = [r.event for r in caplog.records if hasattr(r, "event")]
    assert events[0] == "azcopy.start"
    assert events.count("azcopy.output") == 3
    assert "azcopy.end" in events


def test_run_once_relativises_failed_paths(inv, source_dir):
    failed = [{"Src": str(source_dir / "sub" / "f.txt"), "ErrorCode": "BlobAccessTierNotSupported"}]
    proc = az.FakeProcess((1, az.output(az.init(), az.end("CompletedWithErrors", 2, 1, failed_transfers=failed)), ""))
    result = run_once(inv, attempt=1, timeout=900, base_env={}, run_process=proc, source_root=source_dir)
    assert result.failed_files == (runner.FailedFile("sub/f.txt", "BlobAccessTierNotSupported"),)


def test_success_requires_all_three_signals(inv):
    # exit 0 but no summary -> not a success
    proc = az.FakeProcess((0, az.output(az.init()), ""))
    assert run_once(inv, 1, 900, base_env={}, run_process=proc).error_class is not ErrorClass.NONE


def test_password_env_not_in_logged_argv(inv, caplog):
    caplog.set_level("DEBUG")
    proc = az.FakeProcess((0, az.output(az.end()), ""))
    run_once(inv, 1, 900, base_env={}, run_process=proc)
    start = next(r for r in caplog.records if getattr(r, "event", "") == "azcopy.start")
    assert FAKE_PASSWORD not in json.dumps(start.argv)


# --- classification (US2) ---------------------------------------------------

import subprocess  # noqa: E402

from blob_upload.runner import AttemptResult, ParsedOutput, classify, run_with_retries  # noqa: E402


def parsed(status="Completed", failed=0, summary=True):
    return ParsedOutput(job_status=status, failed=failed, has_summary=summary)


@pytest.mark.parametrize(
    "exit_code,p,text,expected",
    [
        (0, parsed(), "", ErrorClass.NONE),
        (0, parsed("CompletedWithSkipped"), "", ErrorClass.NONE),
        (0, parsed(summary=False), "", ErrorClass.TRANSIENT),  # missing summary never succeeds
        (0, parsed("CompletedWithErrors"), "", ErrorClass.TRANSIENT),
        (0, parsed(failed=1), "", ErrorClass.TRANSIENT),
        (1, parsed(), "", ErrorClass.TRANSIENT),
        (1, parsed("Failed"), "network unreachable", ErrorClass.TRANSIENT),
        (1, parsed("Failed"), "failed to perform auto-login: AADSTS700027: Client assertion failed", ErrorClass.AUTH),
        (1, parsed(summary=False), "AADSTS7000215: Invalid client secret", ErrorClass.AUTH),
        (1, parsed(summary=False), "failed to perform login: pkcs12: decryption password incorrect", ErrorClass.AUTH),
        (1, parsed("Failed"), "RESPONSE STATUS: 403 This request is not authorized to perform this operation using this permission. AuthorizationPermissionMismatch", ErrorClass.PERMISSION),
        (1, parsed("Failed"), "ErrorCode=AuthorizationFailure", ErrorClass.PERMISSION),
        (1, parsed("Failed"), "RESPONSE 404: ContainerNotFound The specified container does not exist.", ErrorClass.CONTAINER_NOT_FOUND),
    ],
)
def test_classify(exit_code, p, text, expected):
    assert classify(exit_code, p, text) is expected


def test_success_wins_over_patterns():
    # A clean summary is success even if a log line happens to mention 403.
    assert classify(0, parsed(), "retried after 403 once") is ErrorClass.NONE


def test_run_once_auth_failure(inv):
    proc = az.FakeProcess((1, az.output(az.init(), az.error("failed to perform auto-login: AADSTS700027 client assertion")), ""))
    result = run_once(inv, 1, 900, base_env={}, run_process=proc)
    assert result.error_class is ErrorClass.AUTH
    assert "AADSTS700027" in result.error


def test_run_once_timeout(inv):
    proc = az.FakeProcess(subprocess.TimeoutExpired(cmd="azcopy", timeout=5, output=az.init().encode()))
    result = run_once(inv, 1, 5, base_env={}, run_process=proc)
    assert result.error_class is ErrorClass.TIMEOUT
    assert result.exit_code is None
    assert result.job_id == az.JOB_ID


def test_run_once_azcopy_missing(inv):
    proc = az.FakeProcess(FileNotFoundError(2, "No such file", "azcopy"))
    result = run_once(inv, 1, 900, base_env={}, run_process=proc)
    assert result.error_class is ErrorClass.AZCOPY_MISSING
    assert result.exit_code is None


def test_run_once_already_in_sync_without_summary(inv):
    proc = az.FakeProcess((0, az.output(az.init(), az.line("Info", "No transfers were scheduled.")), ""))
    assert run_once(inv, 1, 900, base_env={}, run_process=proc).error_class is ErrorClass.NONE


# --- failed paths via `azcopy jobs show` (US2) ------------------------------


def jobs_show_output(source_dir):
    details = {"JobID": az.JOB_ID, "Details": [
        {"Src": str(source_dir / "a.txt"), "Dst": "https://x/a.txt", "TransferStatus": "Failed", "ErrorCode": 403},
        {"Src": str(source_dir / "d" / "b.txt"), "Dst": "https://x/d/b.txt", "TransferStatus": "Failed"},
    ]}
    return az.output(az.line("ListJobTransfers", details))


def test_failed_paths_fetched_when_summary_has_none(inv, source_dir):
    proc = az.FakeProcess(
        (1, az.output(az.init(), az.end("CompletedWithErrors", transferred=1, failed=2)), ""),
        (0, jobs_show_output(source_dir), ""),
    )
    result = run_once(inv, 1, 900, base_env={}, run_process=proc, source_root=source_dir)
    assert proc.calls[1]["argv"] == ["azcopy", "jobs", "show", az.JOB_ID, "--with-status=Failed", "--output-type=json"]
    assert proc.calls[1]["timeout"] == 60
    assert [f.path for f in result.failed_files] == ["a.txt", "d/b.txt"]
    assert result.failed_files[0].reason == "403"


def test_failed_paths_lookup_errors_are_swallowed(inv, caplog):
    proc = az.FakeProcess(
        (1, az.output(az.init(), az.end("CompletedWithErrors", transferred=1, failed=2)), ""),
        subprocess.TimeoutExpired(cmd="azcopy", timeout=60),
    )
    result = run_once(inv, 1, 900, base_env={}, run_process=proc)
    assert result.failed_files == ()
    assert result.error_class is ErrorClass.TRANSIENT
    assert any(r.levelname == "WARNING" and "failed files" in r.getMessage() for r in caplog.records)


def test_failed_paths_not_fetched_on_success(inv):
    proc = az.FakeProcess((0, az.output(az.init(), az.end()), ""))
    run_once(inv, 1, 900, base_env={}, run_process=proc)
    assert len(proc.calls) == 1


# --- retries (US2) ----------------------------------------------------------


def result_of(cls, attempt=1):
    return AttemptResult(attempt, 0 if cls is ErrorClass.NONE else 1, None, None, 0, 0, 0, 0, (), cls, 0.0)


class FakeRunOnce:
    def __init__(self, *classes):
        self.classes = list(classes)
        self.attempts: list[int] = []

    def __call__(self, invocation, attempt, timeout):
        self.attempts.append(attempt)
        return result_of(self.classes[min(attempt - 1, len(self.classes) - 1)], attempt)


@pytest.fixture
def cfg(base_env):
    return config.load(base_env)


def test_retry_backoff_sequence(inv, cfg, caplog):
    sleeps: list[float] = []
    fake = FakeRunOnce(ErrorClass.TRANSIENT)
    results = run_with_retries(inv, cfg, run_once_fn=fake, sleep=sleeps.append)
    assert fake.attempts == [1, 2, 3, 4]  # 1 + MAX_RETRIES(3)
    assert sleeps == [10, 20, 40]
    assert len(results) == 4
    waits = [r for r in caplog.records if getattr(r, "event", "") == "retry.wait"]
    assert [(w.attempt, w.next_attempt, w.sleep_seconds, w.reason) for w in waits] == [
        (1, 2, 10, "transient"), (2, 3, 20, "transient"), (3, 4, 40, "transient"),
    ]


def test_retry_stops_on_success(inv, cfg):
    sleeps: list[float] = []
    fake = FakeRunOnce(ErrorClass.TIMEOUT, ErrorClass.NONE)
    results = run_with_retries(inv, cfg, run_once_fn=fake, sleep=sleeps.append)
    assert fake.attempts == [1, 2]
    assert sleeps == [10]
    assert results[-1].error_class is ErrorClass.NONE


@pytest.mark.parametrize(
    "cls", [ErrorClass.AUTH, ErrorClass.PERMISSION, ErrorClass.CONTAINER_NOT_FOUND, ErrorClass.AZCOPY_MISSING]
)
def test_no_retry_for_permanent_failures(inv, cfg, cls):
    sleeps: list[float] = []
    fake = FakeRunOnce(cls)
    run_with_retries(inv, cfg, run_once_fn=fake, sleep=sleeps.append)
    assert fake.attempts == [1] and sleeps == []


def test_zero_retries(inv, base_env):
    cfg0 = config.load({**base_env, "MAX_RETRIES": "0"})
    fake = FakeRunOnce(ErrorClass.TRANSIENT)
    run_with_retries(inv, cfg0, run_once_fn=fake, sleep=lambda s: None)
    assert fake.attempts == [1]


def test_custom_backoff_base(inv, base_env):
    cfg1 = config.load({**base_env, "RETRY_BACKOFF_SECONDS": "1.5", "MAX_RETRIES": "2"})
    sleeps: list[float] = []
    run_with_retries(inv, cfg1, run_once_fn=FakeRunOnce(ErrorClass.TRANSIENT), sleep=sleeps.append)
    assert sleeps == [1.5, 3.0]


# --- US3: all-skipped re-run --------------------------------------------------


def test_all_skipped_rerun_is_success(inv):
    proc = az.FakeProcess((0, az.output(az.init(), az.end(transferred=0, skipped=5, bytes_=0)), ""))
    result = run_once(inv, 1, 900, base_env={}, run_process=proc)
    assert (result.transferred, result.skipped, result.failed) == (0, 5, 0)
    assert result.error_class is ErrorClass.NONE
