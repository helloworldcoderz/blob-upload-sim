from __future__ import annotations

import json

import pytest

from blob_upload.main import main

from . import azcopy_samples as az
from .conftest import FAKE_PASSWORD

SUMMARY_FIELDS = {
    "status", "exit_code", "files_found", "uploaded", "skipped", "failed", "skipped_symlinks",
    "bytes_uploaded", "attempts", "duration_seconds", "failures", "error",
}


def records(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def summaries(recs):
    return [r for r in recs if r["event"] == "run.summary"]


def run(env, *results, sleeps=None):
    proc = az.FakeProcess(*results)
    code = main(env, run_process=proc, sleep=(sleeps.append if sleeps is not None else lambda s: None))
    return code, proc


@pytest.fixture
def tree(source_dir):
    (source_dir / "sub").mkdir()
    for name in ("a.txt", "b.txt", "sub/c.txt"):
        (source_dir / name).write_bytes(b"data")
    return source_dir


def test_success_exit_0(base_env, tree, capsys):
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=3, bytes_=12)), ""))
    assert code == 0
    recs = records(capsys)
    [summary] = summaries(recs)
    assert set(summary) >= SUMMARY_FIELDS
    assert summary["level"] == "INFO"
    assert summary["status"] == "success"
    assert (summary["files_found"], summary["uploaded"], summary["failed"]) == (3, 3, 0)
    assert summary["bytes_uploaded"] == 12
    assert summary["attempts"] == 1
    assert summary["failures"] == [] and summary["error"] is None
    events = [r["event"] for r in recs]
    assert events.index("run.start") < events.index("scan.done") < events.index("azcopy.start")


def test_config_error_exit_2(base_env, capsys):
    del base_env["STORAGE_CONTAINER_NAME"]
    base_env["AZURE_TENANT_ID"] = "bad"
    code, proc = run(base_env, (0, "", ""))
    assert code == 2
    assert proc.calls == []  # azcopy never runs
    recs = records(capsys)
    [invalid] = [r for r in recs if r["event"] == "config.invalid"]
    assert {p["variable"] for p in invalid["problems"]} == {"STORAGE_CONTAINER_NAME", "AZURE_TENANT_ID"}
    [summary] = summaries(recs)
    assert (summary["status"], summary["exit_code"], summary["level"]) == ("failure", 2, "ERROR")


def test_missing_source_exit_2(base_env, tmp_path, capsys):
    base_env["SOURCE_PATH"] = str(tmp_path / "gone")
    code, _ = run(base_env, (0, "", ""))
    assert code == 2
    assert summaries(records(capsys))[0]["exit_code"] == 2


def test_transient_exhausted_exit_3(base_env, tree, capsys):
    sleeps: list[float] = []
    code, proc = run(base_env, (1, az.output(az.init(), az.error("dial tcp: i/o timeout")), ""), sleeps=sleeps)
    assert code == 3
    assert len([c for c in proc.calls if c["argv"][1] == "sync"]) == 4
    assert sleeps == [10, 20, 40]
    [summary] = summaries(records(capsys))
    assert summary["attempts"] == 4 and summary["exit_code"] == 3
    assert "i/o timeout" in summary["error"]


def test_failed_files_exit_3_with_paths(base_env, tree, capsys):
    base_env["MAX_RETRIES"] = "0"
    failed = [{"Src": str(tree / "sub" / "c.txt"), "ErrorCode": "Forbidden"}]
    code, _ = run(base_env, (1, az.output(az.init(), az.end("CompletedWithErrors", 2, 1, failed_transfers=failed)), ""))
    assert code == 3
    [summary] = summaries(records(capsys))
    assert summary["failures"] == [{"path": "sub/c.txt", "reason": "Forbidden"}]
    assert (summary["uploaded"], summary["failed"]) == (2, 1)


@pytest.mark.parametrize(
    "text",
    [
        "failed to perform auto-login: AADSTS700027",
        "403 This request is not authorized. AuthorizationPermissionMismatch",
        "ContainerNotFound",
    ],
)
def test_permanent_remote_failure_exit_4(base_env, tree, capsys, text):
    code, proc = run(base_env, (1, az.output(az.init(), az.error(text)), ""))
    assert code == 4
    assert len([c for c in proc.calls if c["argv"][1] == "sync"]) == 1
    assert summaries(records(capsys))[0]["attempts"] == 1


def test_azcopy_missing_exit_1(base_env, tree, capsys):
    code, _ = run(base_env, FileNotFoundError(2, "No such file", "azcopy"))
    assert code == 1
    assert summaries(records(capsys))[0]["exit_code"] == 1


def test_unexpected_exception_exit_1(base_env, tree, capsys):
    code, _ = run(base_env, RuntimeError("something broke"))
    assert code == 1
    recs = records(capsys)
    [err] = [r for r in recs if r["event"] == "run.error"]
    assert "RuntimeError" in err["exc"]
    assert summaries(recs)[0]["exit_code"] == 1


def test_unreadable_subdirectory_fails_run(base_env, tree, capsys, monkeypatch):
    from blob_upload import scan as scan_mod

    real = scan_mod.scan

    def with_unreadable(path):
        r = real(path)
        return scan_mod.SourceScan(r.file_count, r.total_bytes, r.skipped_symlinks, ("locked",))

    monkeypatch.setattr("blob_upload.main.scan.scan", with_unreadable)
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=3)), ""))
    assert code == 3
    summary = summaries(records(capsys))[0]
    assert summary["status"] == "failure"
    assert {"path": "locked", "reason": "directory not readable"} in summary["failures"]


def test_root_lost_and_found_does_not_fail_run(base_env, tree, capsys, monkeypatch):
    """Regression: on a fresh ext4 PVC the root-only lost+found made a fully successful run exit 3."""
    from .test_scan import _walk_raising_for

    (tree / "lost+found").mkdir()
    monkeypatch.setattr("blob_upload.scan.os.walk", _walk_raising_for("lost+found"))
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=3, bytes_=12)), ""))
    assert code == 0
    summary = summaries(records(capsys))[0]
    assert summary["status"] == "success"
    assert (summary["files_found"], summary["uploaded"], summary["failed"]) == (3, 3, 0)
    assert summary["failures"] == []


def test_empty_volume_success(base_env, capsys):
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=0, bytes_=0)), ""))
    assert code == 0
    summary = summaries(records(capsys))[0]
    assert summary["files_found"] == 0 and summary["status"] == "success"


def test_exactly_one_summary_always(base_env, tree, capsys):
    run(base_env, (1, az.output(az.error("boom")), ""))
    assert len(summaries(records(capsys))) == 1


def test_password_never_logged_on_config_error(base_env, capsys):
    del base_env["AZURE_CLIENT_ID"]
    run(base_env, (0, "", ""))
    assert FAKE_PASSWORD not in capsys.readouterr().out


# --- US4: credentials never appear in output --------------------------------

PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7\n-----END PRIVATE KEY-----"
SAS_SIG = "sig=Q2xhdWRlU2VjcmV0U2ln%3D"
BEARER = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"
FORBIDDEN = [FAKE_PASSWORD, "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7", "Q2xhdWRlU2VjcmV0U2ln", BEARER]


def leaky_output(*extra_lines):
    """azcopy output that echoes every kind of credential, on stdout and stderr."""
    noise = [
        az.line("Info", f"using password {FAKE_PASSWORD}"),
        az.line("Info", PEM),
        az.line("Info", f"GET https://acct.blob.core.windows.net/files?sv=2022&{SAS_SIG}"),
        f"Authorization: Bearer {BEARER}",
        f"raw echo {FAKE_PASSWORD}",
    ]
    stderr = f"stderr {FAKE_PASSWORD}\n{PEM}\nAZCOPY_SPA_CERT_PASSWORD={FAKE_PASSWORD}"
    return az.output(az.init(), *noise, *extra_lines), stderr


def assert_no_secrets(capsys, caplog=None):
    captured = capsys.readouterr()
    text = captured.out + captured.err
    if caplog is not None:
        text += "\n".join(r.getMessage() for r in caplog.records)
    for value in FORBIDDEN:
        assert value not in text, f"leaked: {value[:12]}..."


@pytest.fixture
def debug_env(base_env, tree):
    return {**base_env, "LOG_LEVEL": "DEBUG", "RETRY_BACKOFF_SECONDS": "0"}


def test_no_secrets_on_success(debug_env, capsys):
    out, err = leaky_output(az.end(transferred=3))
    code, _ = run(debug_env, (0, out, err))
    assert code == 0
    assert_no_secrets(capsys)


def test_no_secrets_on_auth_failure(debug_env, capsys):
    out, err = leaky_output(az.error(f"failed to perform auto-login: AADSTS700027 password={FAKE_PASSWORD}"))
    code, _ = run(debug_env, (1, out, err))
    assert code == 4
    assert_no_secrets(capsys)


def test_no_secrets_when_retries_exhausted(debug_env, capsys):
    out, err = leaky_output(az.error(f"network error {FAKE_PASSWORD}"))
    code, _ = run(debug_env, (1, out, err))
    assert code == 3
    assert_no_secrets(capsys)


def test_no_secrets_in_unexpected_exception(debug_env, capsys):
    code, _ = run(debug_env, RuntimeError(f"crashed while holding {FAKE_PASSWORD} and {PEM}"))
    assert code == 1
    assert_no_secrets(capsys)


def test_no_secrets_in_failed_file_reasons(debug_env, tree, capsys):
    failed = [{"Src": str(tree / "a.txt"), "ErrorCode": f"denied {FAKE_PASSWORD}"}]
    out, err = leaky_output(az.end("CompletedWithErrors", 2, 1, failed_transfers=failed))
    run({**debug_env, "MAX_RETRIES": "0"}, (1, out, err))
    assert_no_secrets(capsys)


def test_password_never_passed_on_command_line(debug_env):
    _, proc = run(debug_env, (0, az.output(az.end()), ""))
    for call in proc.calls:
        assert FAKE_PASSWORD not in " ".join(call["argv"])


def test_child_env_has_password_under_one_name_only(debug_env):
    _, proc = run(debug_env, (0, az.output(az.end()), ""))
    env = proc.calls[0]["env"]
    assert env["AZCOPY_SPA_CERT_PASSWORD"] == FAKE_PASSWORD
    assert "CERT_PASSWORD" not in env


def test_password_with_special_characters(base_env, tree, capsys):
    tricky = 'p@ss "w0rd" \\ é'
    env = {**base_env, "CERT_PASSWORD": tricky, "LOG_LEVEL": "DEBUG"}
    run(env, (1, az.output(az.error(f"bad password {tricky}")), f"stderr {tricky}"))
    out = capsys.readouterr().out
    assert tricky not in out
    assert json.dumps(tricky)[1:-1] not in out


# --- US3: re-run summaries ----------------------------------------------------


def test_rerun_skipped_reported_by_azcopy(base_env, tree, capsys):
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=0, skipped=3, bytes_=0)), ""))
    assert code == 0
    s = summaries(records(capsys))[0]
    assert (s["status"], s["uploaded"], s["skipped"], s["files_found"]) == ("success", 0, 3, 3)


def test_rerun_skipped_derived_when_azcopy_omits_unchanged(base_env, tree, capsys):
    # sync may not count unchanged files at all: 1 changed file uploaded, 2 untouched.
    code, _ = run(base_env, (0, az.output(az.init(), az.end(transferred=1, skipped=0)), ""))
    assert code == 0
    s = summaries(records(capsys))[0]
    assert (s["uploaded"], s["skipped"], s["files_found"]) == (1, 2, 3)


def test_rerun_already_in_sync_message(base_env, tree, capsys):
    out = az.output(az.init(), az.line("Info", "No transfers were scheduled."))
    code, _ = run(base_env, (0, out, ""))
    assert code == 0
    s = summaries(records(capsys))[0]
    assert (s["uploaded"], s["skipped"]) == (0, 3)
