"""Unit tests for upload.py. No network, no azcopy, no real certificate."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from blob_upload import upload
from blob_upload.upload import ConfigError, build_command, read_config

from . import azcopy_samples as az
from .conftest import FAKE_PASSWORD


def records(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def run_main(env, *results):
    stream = io.StringIO()
    fake = az.FakeProcess(*results)
    code = upload.main(env, run=fake, stream=stream)
    return code, records(stream), fake, stream.getvalue()


# --- read_config ----------------------------------------------------------------------------


def test_valid_config(base_env):
    cfg = read_config(base_env)
    assert cfg.account == "targetacct01"
    assert cfg.prefix == ""
    assert cfg.timeout_seconds == upload.DEFAULT_TIMEOUT_SECONDS
    assert cfg.cert_password == FAKE_PASSWORD


def test_password_not_in_config_repr(base_env):
    assert FAKE_PASSWORD not in repr(read_config(base_env))


@pytest.mark.parametrize("name", upload.REQUIRED)
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_required_variable(base_env, name, value):
    if value is None:
        del base_env[name]
    else:
        base_env[name] = value
    with pytest.raises(ConfigError) as exc:
        read_config(base_env)
    assert (name, "missing") in exc.value.problems


def test_all_problems_reported_at_once(base_env):
    del base_env["AZURE_CLIENT_ID"]
    base_env["CERT_PATH"] = "/no/such/cert.pfx"
    with pytest.raises(ConfigError) as exc:
        read_config(base_env)
    assert {n for n, _ in exc.value.problems} == {"AZURE_CLIENT_ID", "CERT_PATH"}


def test_source_path_must_be_a_directory(base_env, cert_file):
    base_env["SOURCE_PATH"] = str(cert_file)
    with pytest.raises(ConfigError) as exc:
        read_config(base_env)
    assert ("SOURCE_PATH", "not a directory") in exc.value.problems


@pytest.mark.parametrize("raw", ["0", "-5", "abc", "1.5"])
def test_invalid_timeout(base_env, raw):
    base_env["AZCOPY_TIMEOUT_SECONDS"] = raw
    with pytest.raises(ConfigError):
        read_config(base_env)


@pytest.mark.parametrize("raw", ["a/../b", "./a", "a//b", "a\\b", ".."])
def test_invalid_prefix(base_env, raw):
    base_env["DESTINATION_PREFIX"] = raw
    with pytest.raises(ConfigError) as exc:
        read_config(base_env)
    assert ("DESTINATION_PREFIX", "invalid") in exc.value.problems


def test_password_is_not_stripped(base_env):
    base_env["CERT_PASSWORD"] = " pw with spaces "
    assert read_config(base_env).cert_password == " pw with spaces "


def test_config_error_never_shows_values(base_env):
    base_env["DESTINATION_PREFIX"] = "../secret-looking-value"
    with pytest.raises(ConfigError) as exc:
        read_config(base_env)
    assert "secret-looking-value" not in str(exc.value)


# --- build_command (pure) -------------------------------------------------------------------


def test_argv(base_env, source_dir):
    argv, _ = build_command(read_config(base_env))
    assert argv == [
        "azcopy", "sync", str(source_dir), "https://targetacct01.blob.core.windows.net/files",
        "--recursive=true", "--delete-destination=false", "--put-md5", "--output-type=json", "--log-level=WARNING",
    ]


def test_no_symlink_or_hash_flags(base_env):
    argv, _ = build_command(read_config(base_env))
    assert not any(a.startswith(("--follow-symlinks", "--compare-hash")) for a in argv)


@pytest.mark.parametrize(
    ("raw", "suffix"),
    [
        ("", ""),
        ("/", ""),
        ("/inbound/app1/", "/inbound/app1"),
        ("my folder/ü", "/my%20folder/%C3%BC"),
        ("a?b#c", "/a%3Fb%23c"),
    ],
)
def test_prefix_in_url(base_env, raw, suffix):
    base_env["DESTINATION_PREFIX"] = raw
    argv, _ = build_command(read_config(base_env))
    assert argv[3] == "https://targetacct01.blob.core.windows.net/files" + suffix


def test_source_path_with_spaces_is_one_argument(base_env, tmp_path):
    spaced = tmp_path / "my data"
    spaced.mkdir()
    base_env["SOURCE_PATH"] = str(spaced)
    argv, _ = build_command(read_config(base_env))
    assert argv[2] == str(spaced)


def test_credentials_only_in_env(base_env, cert_file):
    argv, env = build_command(read_config(base_env))
    assert env == {
        "AZCOPY_AUTO_LOGIN_TYPE": "SPN",
        "AZCOPY_SPA_APPLICATION_ID": base_env["AZURE_CLIENT_ID"],
        "AZCOPY_TENANT_ID": base_env["AZURE_TENANT_ID"],
        "AZCOPY_SPA_CERT_PATH": str(cert_file),
        "AZCOPY_DISABLE_SYSLOG": "true",
        "AZCOPY_SPA_CERT_PASSWORD": FAKE_PASSWORD,
    }
    assert not any(FAKE_PASSWORD in a for a in argv)


def test_empty_password_is_left_out(base_env):
    base_env["CERT_PASSWORD"] = ""
    _, env = build_command(read_config(base_env))
    assert "AZCOPY_SPA_CERT_PASSWORD" not in env


# --- parse_output ---------------------------------------------------------------------------


def test_parse_end_of_job():
    failed = [{"Src": "/data/a.txt", "ErrorCode": "403"}]
    out = az.output(az.init(), az.progress(), az.error("boom"),
                    az.end(status="CompletedWithErrors", transferred=2, failed=1, bytes_=99, failed_transfers=failed))
    result = upload.parse_output(out)
    assert (result.job_status, result.uploaded, result.failed, result.bytes_uploaded) == ("CompletedWithErrors", 2, 1, 99)
    assert result.failures == [{"path": "/data/a.txt", "reason": "403"}]
    assert result.errors == ["boom"]


def test_parse_ignores_noise():
    result = upload.parse_output("not json\n[1,2]\n\n" + az.line("EndOfJob", "{broken"))
    assert result.job_status is None and result.errors == []


# --- main: exit codes and summary -----------------------------------------------------------


def test_success(base_env, source_dir):
    for name in ("a.txt", "b.txt", "c.txt"):
        (source_dir / name).write_text("x")
    code, recs, fake, _ = run_main(base_env, (0, az.output(az.init(), az.end(transferred=1, bytes_=10)), ""))
    assert code == upload.EXIT_OK
    summary = recs[-1]
    assert summary["event"] == "run.summary" and summary["status"] == "success"
    assert (summary["files_found"], summary["uploaded"], summary["skipped"], summary["failed"]) == (3, 1, 2, 0)
    assert summary["bytes_uploaded"] == 10 and summary["error"] is None
    assert len(fake.calls) == 1  # no retries in the wrapper


def test_nothing_to_sync_without_end_of_job_is_success(base_env, source_dir):
    (source_dir / "a.txt").write_text("x")
    info = az.line("Info", "No transfers were scheduled.")
    code, recs, _, _ = run_main(base_env, (0, az.output(info), ""))
    assert code == upload.EXIT_OK
    assert recs[-1]["skipped"] == 1


def test_failed_transfers(base_env):
    out = az.output(az.end(status="CompletedWithErrors", transferred=1, failed=1,
                           failed_transfers=[{"Src": "/data/x", "ErrorCode": "500"}]))
    code, recs, _, _ = run_main(base_env, (1, out, ""))
    assert code == upload.EXIT_TRANSFER
    assert recs[-1]["failures"] == [{"path": "/data/x", "reason": "500"}]


def test_failed_count_fails_even_with_exit_zero(base_env):
    code, _, _, _ = run_main(base_env, (0, az.output(az.end(failed=1)), ""))
    assert code == upload.EXIT_TRANSFER


def test_failed_job_status_fails(base_env):
    code, _, _, _ = run_main(base_env, (0, az.output(az.end(status="Failed", transferred=0)), ""))
    assert code == upload.EXIT_TRANSFER


def test_auth_failure_names_the_cause(base_env):
    out = az.output(az.error("failed to perform Auto-login: AADSTS700027: certificate rejected"))
    code, recs, _, _ = run_main(base_env, (1, out, ""))
    assert code == upload.EXIT_TRANSFER
    assert any(r["event"] == "azcopy.error" for r in recs)
    assert "AADSTS700027" in recs[-1]["error"]


def test_nonzero_exit_without_output(base_env):
    code, recs, _, _ = run_main(base_env, (7, "", "something broke\n"))
    assert code == upload.EXIT_TRANSFER
    assert recs[-1]["error"] == "something broke"
    assert any(r["event"] == "azcopy.stderr" for r in recs)


def test_timeout(base_env):
    code, recs, _, _ = run_main(base_env, subprocess.TimeoutExpired("azcopy", 900))
    assert code == upload.EXIT_TRANSFER
    assert "900" in recs[-1]["error"]


def test_azcopy_missing(base_env):
    code, recs, _, _ = run_main(base_env, FileNotFoundError("azcopy"))
    assert code == upload.EXIT_INTERNAL
    assert "not found" in recs[-1]["error"]


def test_config_error_does_not_run_azcopy(base_env):
    del base_env["STORAGE_ACCOUNT_NAME"]
    code, recs, fake, _ = run_main(base_env, (0, "", ""))
    assert code == upload.EXIT_CONFIG
    assert fake.calls == []
    assert recs[0]["event"] == "config.invalid"
    assert recs[0]["problems"] == [{"variable": "STORAGE_ACCOUNT_NAME", "reason": "missing"}]


def test_unexpected_error_exits_internal(base_env):
    code, recs, _, _ = run_main(base_env, RuntimeError("surprise"))
    assert code == upload.EXIT_INTERNAL
    assert "surprise" in recs[-1]["error"]


def test_child_env(base_env):
    base_env["HOME"] = "/tmp"
    _, _, fake, _ = run_main(base_env, (0, "", ""))
    call = fake.calls[0]
    env = call["env"]
    assert "CERT_PASSWORD" not in env
    assert env["AZCOPY_SPA_CERT_PASSWORD"] == FAKE_PASSWORD
    assert env["HOME"] == "/tmp"
    assert call["timeout"] == upload.DEFAULT_TIMEOUT_SECONDS


def test_every_line_is_json(base_env):
    _, _, _, raw = run_main(base_env, (0, az.output(az.end()), "warn\n"))
    for line in raw.splitlines():
        rec = json.loads(line)
        assert {"ts", "level", "event", "msg"} <= rec.keys()
        assert rec["ts"].endswith("Z")


# --- The password never appears in output (SC-004) ------------------------------------------


@pytest.mark.parametrize(
    "result",
    [
        (0, az.output(az.end()), ""),
        (1, az.output(az.error(f"login failed for password {FAKE_PASSWORD}")), f"stderr {FAKE_PASSWORD}\n"),
        RuntimeError(f"crash with {FAKE_PASSWORD}"),
    ],
    ids=["success", "azcopy-echoes-password", "exception-echoes-password"],
)
def test_password_never_logged(base_env, result):
    _, _, _, raw = run_main(base_env, result)
    assert FAKE_PASSWORD not in raw
    assert FAKE_PASSWORD[:8] not in raw


def test_password_with_json_special_characters_is_masked(base_env):
    tricky = 'p"w\\ü\nline2'
    base_env["CERT_PASSWORD"] = tricky
    _, _, _, raw = run_main(base_env, (1, "", f"bad {tricky} end\n"))
    escaped = json.dumps(tricky, ensure_ascii=False)[1:-1]
    assert escaped not in raw
    assert 'p\\"w' not in raw and "line2" not in raw


def test_password_missing_from_env_still_runs(base_env):
    del base_env["CERT_PASSWORD"]
    code, _, fake, _ = run_main(base_env, (0, "", ""))
    assert code == upload.EXIT_OK
    assert "AZCOPY_SPA_CERT_PASSWORD" not in fake.calls[0]["env"]
