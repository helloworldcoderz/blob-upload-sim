from __future__ import annotations

import pytest

from blob_upload import command, config
from blob_upload.command import build, destination_url, normalize_prefix

from .conftest import FAKE_CLIENT_ID, FAKE_PASSWORD, FAKE_TENANT_ID


@pytest.fixture
def cfg(base_env):
    return config.load(base_env)


# --- argv -------------------------------------------------------------------


def test_argv_exact(cfg, source_dir):
    inv = build(cfg)
    assert inv.argv == (
        "azcopy",
        "sync",
        str(source_dir),
        "https://targetacct01.blob.core.windows.net/files",
        "--recursive=true",
        "--delete-destination=false",
        "--put-md5",
        "--output-type=json",
        "--log-level=WARNING",
    )


def test_argv_excludes_forbidden_flags(cfg):
    joined = " ".join(build(cfg).argv)
    for flag in ("--follow-symlinks", "--compare-hash", "--overwrite", "--mirror-mode"):
        assert flag not in joined


def test_build_is_deterministic(cfg):
    assert build(cfg) == build(cfg)


def test_custom_azcopy_binary(cfg):
    assert build(cfg, azcopy="/usr/local/bin/azcopy").argv[0] == "/usr/local/bin/azcopy"


# --- destination URL --------------------------------------------------------


def test_url_without_prefix(cfg):
    assert destination_url(cfg) == "https://targetacct01.blob.core.windows.net/files"
    assert build(cfg).destination_url == destination_url(cfg)


@pytest.mark.parametrize(
    "raw,expected_suffix",
    [
        ("", ""),
        ("/", ""),
        ("/inbound/app1/", "/inbound/app1"),
        ("inbound", "/inbound"),
        ("my folder", "/my%20folder"),
        ("a/b c/d", "/a/b%20c/d"),
        ("100%/x", "/100%25/x"),
        ("é", "/%C3%A9"),
    ],
)
def test_url_with_prefix(base_env, raw, expected_suffix):
    cfg = config.load({**base_env, "DESTINATION_PREFIX": raw})
    assert destination_url(cfg) == "https://targetacct01.blob.core.windows.net/files" + expected_suffix


# --- prefix normalisation ---------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [(None, None), ("", None), ("///", None), ("/inbound/app1/", "inbound/app1"), ("a", "a")],
)
def test_normalize_prefix(raw, expected):
    assert normalize_prefix(raw) == expected


@pytest.mark.parametrize("raw", ["a/../b", "..", "./a", "a/./b", "a//b", "a\\b", "\\"])
def test_normalize_prefix_rejects(raw):
    with pytest.raises(ValueError):
        normalize_prefix(raw)


def test_bad_prefix_is_config_error(base_env):
    with pytest.raises(config.ConfigError) as ei:
        config.load({**base_env, "DESTINATION_PREFIX": "a/../b"})
    assert dict(ei.value.problems) == {"DESTINATION_PREFIX": "invalid format"}


# --- env overrides ----------------------------------------------------------


def test_env_overrides(cfg, cert_file):
    assert dict(build(cfg).env_overrides) == {
        "AZCOPY_AUTO_LOGIN_TYPE": "SPN",
        "AZCOPY_SPA_APPLICATION_ID": FAKE_CLIENT_ID,
        "AZCOPY_TENANT_ID": FAKE_TENANT_ID,
        "AZCOPY_SPA_CERT_PATH": str(cert_file),
        "AZCOPY_SPA_CERT_PASSWORD": FAKE_PASSWORD,
        "AZCOPY_DISABLE_SYSLOG": "true",
    }


def test_password_omitted_when_empty(base_env):
    del base_env["CERT_PASSWORD"]
    assert "AZCOPY_SPA_CERT_PASSWORD" not in build(config.load(base_env)).env_overrides


def test_build_never_sets_writable_locations(cfg):
    overrides = build(cfg).env_overrides
    for key in ("HOME", "AZCOPY_LOG_LOCATION", "AZCOPY_JOB_PLAN_LOCATION"):
        assert key not in overrides


def test_env_overrides_immutable(cfg):
    with pytest.raises(TypeError):
        build(cfg).env_overrides["X"] = "y"  # type: ignore[index]


def test_jobs_show_argv():
    assert command.jobs_show_argv("job-1") == (
        "azcopy",
        "jobs",
        "show",
        "job-1",
        "--with-status=Failed",
        "--output-type=json",
    )


# --- US4: no secret in argv, repr or inherited env ---------------------------


def test_argv_contains_no_secret(cfg):
    assert FAKE_PASSWORD not in " ".join(build(cfg).argv)


def test_repr_hides_env_values(cfg):
    text = repr(build(cfg))
    assert FAKE_PASSWORD not in text
    assert FAKE_CLIENT_ID not in text  # values hidden, keys shown
    assert "AZCOPY_SPA_CERT_PASSWORD" in text


def test_child_env_drops_source_password(cfg):
    base = {"PATH": "/bin", "CERT_PASSWORD": FAKE_PASSWORD, "AZCOPY_SPA_CERT_PASSWORD": "stale"}
    env = command.child_env(base, build(cfg))
    assert "CERT_PASSWORD" not in env
    assert env["AZCOPY_SPA_CERT_PASSWORD"] == FAKE_PASSWORD  # override wins over stale value
    assert env["PATH"] == "/bin"


def test_child_env_does_not_mutate_base(cfg):
    base = {"CERT_PASSWORD": FAKE_PASSWORD}
    command.child_env(base, build(cfg))
    assert base == {"CERT_PASSWORD": FAKE_PASSWORD}


# --- US3: re-run behaviour is pinned by the argv ------------------------------


def test_sync_semantics_pinned(cfg):
    argv = build(cfg).argv
    assert argv[1] == "sync"                          # time-based skip of unchanged files (FR-008)
    assert "--delete-destination=false" in argv      # never delete extra blobs (FR-009)
    assert not any(a.startswith(("--compare-hash", "--overwrite", "--mirror-mode")) for a in argv)
