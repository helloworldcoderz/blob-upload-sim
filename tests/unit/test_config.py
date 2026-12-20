from __future__ import annotations

from pathlib import Path

import pytest

from blob_upload import config
from blob_upload.config import ConfigError, Secret

from .conftest import FAKE_PASSWORD

REQUIRED = [
    "AZURE_CLIENT_ID",
    "AZURE_TENANT_ID",
    "STORAGE_ACCOUNT_NAME",
    "STORAGE_CONTAINER_NAME",
    "SOURCE_PATH",
]


def problems_of(exc: ConfigError) -> dict[str, str]:
    return dict(exc.problems)


def test_valid_environment_loads(base_env, source_dir, cert_file):
    cfg = config.load(base_env)
    assert cfg.client_id == base_env["AZURE_CLIENT_ID"]
    assert cfg.tenant_id == base_env["AZURE_TENANT_ID"]
    assert cfg.storage_account == "targetacct01"
    assert cfg.container == "files"
    assert cfg.source_path == source_dir
    assert cfg.cert_path == cert_file
    assert cfg.cert_password.reveal() == FAKE_PASSWORD
    assert cfg.destination_prefix is None


def test_defaults(base_env):
    cfg = config.load(base_env)
    assert cfg.max_retries == 3
    assert cfg.retry_backoff_seconds == 10
    assert cfg.azcopy_timeout_seconds == 900
    assert cfg.log_level == "INFO"


def test_default_cert_path_used_when_unset(base_env):
    del base_env["CERT_PATH"]
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    # The default path does not exist on a dev machine, so it is reported, by name only.
    assert problems_of(ei.value) == {"CERT_PATH": "not found"}


def test_all_missing_reported_together():
    with pytest.raises(ConfigError) as ei:
        config.load({})
    probs = problems_of(ei.value)
    for name in REQUIRED:
        assert probs[name] == "missing"


@pytest.mark.parametrize("name", REQUIRED)
def test_blank_value_counts_as_missing(base_env, name):
    base_env[name] = "   "
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value)[name] == "missing"


@pytest.mark.parametrize(
    "name,value",
    [
        ("AZURE_CLIENT_ID", "not-a-guid"),
        ("AZURE_TENANT_ID", "1234"),
        ("STORAGE_ACCOUNT_NAME", "UpperCase"),
        ("STORAGE_ACCOUNT_NAME", "ab"),
        ("STORAGE_ACCOUNT_NAME", "a" * 25),
        ("STORAGE_ACCOUNT_NAME", "has-dash"),
        ("STORAGE_CONTAINER_NAME", "ab"),
        ("STORAGE_CONTAINER_NAME", "-starts-with-dash"),
        ("STORAGE_CONTAINER_NAME", "ends-with-dash-"),
        ("STORAGE_CONTAINER_NAME", "double--dash"),
        ("STORAGE_CONTAINER_NAME", "Upper"),
        ("STORAGE_CONTAINER_NAME", "a" * 64),
        ("LOG_LEVEL", "TRACE"),
        ("MAX_RETRIES", "three"),
        ("RETRY_BACKOFF_SECONDS", "soon"),
        ("AZCOPY_TIMEOUT_SECONDS", "1.5h"),
        ("DESTINATION_PREFIX", "a/../b"),
        ("DESTINATION_PREFIX", "a\\b"),
        ("DESTINATION_PREFIX", "a//b"),
    ],
)
def test_invalid_format(base_env, name, value):
    base_env[name] = value
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value) == {name: "invalid format"}


@pytest.mark.parametrize(
    "name,value",
    [
        ("MAX_RETRIES", "-1"),
        ("MAX_RETRIES", "11"),
        ("RETRY_BACKOFF_SECONDS", "-0.5"),
        ("RETRY_BACKOFF_SECONDS", "301"),
        ("AZCOPY_TIMEOUT_SECONDS", "29"),
        ("AZCOPY_TIMEOUT_SECONDS", "21601"),
    ],
)
def test_out_of_range(base_env, name, value):
    base_env[name] = value
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value) == {name: "out of range"}


@pytest.mark.parametrize(
    "name,value", [("MAX_RETRIES", "0"), ("MAX_RETRIES", "10"), ("AZCOPY_TIMEOUT_SECONDS", "30")]
)
def test_range_edges_accepted(base_env, name, value):
    config.load({**base_env, name: value})


def test_valid_container_and_account_edges(base_env):
    cfg = config.load(
        {**base_env, "STORAGE_ACCOUNT_NAME": "abc", "STORAGE_CONTAINER_NAME": "a-1"}
    )
    assert (cfg.storage_account, cfg.container) == ("abc", "a-1")


def test_log_level_case_insensitive(base_env):
    assert config.load({**base_env, "LOG_LEVEL": "debug"}).log_level == "DEBUG"


def test_source_path_must_exist(base_env, tmp_path):
    base_env["SOURCE_PATH"] = str(tmp_path / "nope")
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value) == {"SOURCE_PATH": "not found"}


def test_source_path_must_be_directory(base_env, cert_file):
    base_env["SOURCE_PATH"] = str(cert_file)
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value) == {"SOURCE_PATH": "not a directory"}


def test_cert_path_must_be_file(base_env, source_dir):
    base_env["CERT_PATH"] = str(source_dir)
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    assert problems_of(ei.value) == {"CERT_PATH": "not a file"}


def test_prefix_normalised(base_env):
    cfg = config.load({**base_env, "DESTINATION_PREFIX": "/inbound/app1/"})
    assert cfg.destination_prefix == "inbound/app1"


def test_empty_prefix_is_none(base_env):
    assert config.load({**base_env, "DESTINATION_PREFIX": "/"}).destination_prefix is None


def test_password_optional(base_env):
    del base_env["CERT_PASSWORD"]
    cfg = config.load(base_env)
    assert cfg.cert_password.reveal() == ""
    assert not cfg.cert_password


def test_error_message_has_names_but_no_values(base_env):
    base_env["AZURE_CLIENT_ID"] = "client-id-value-xyz"
    base_env["STORAGE_ACCOUNT_NAME"] = "BAD_ACCOUNT_VALUE"
    with pytest.raises(ConfigError) as ei:
        config.load(base_env)
    text = str(ei.value) + repr(ei.value)
    assert "AZURE_CLIENT_ID" in text and "STORAGE_ACCOUNT_NAME" in text
    assert "client-id-value-xyz" not in text
    assert "BAD_ACCOUNT_VALUE" not in text
    assert FAKE_PASSWORD not in text


def test_secret_never_shows_value():
    s = Secret(FAKE_PASSWORD)
    assert repr(s) == "***"
    assert str(s) == "***"
    assert f"{s}" == "***"
    assert s.reveal() == FAKE_PASSWORD


def test_config_repr_hides_password(base_env):
    cfg = config.load(base_env)
    assert FAKE_PASSWORD not in repr(cfg)


def test_config_is_frozen(base_env):
    cfg = config.load(base_env)
    with pytest.raises(AttributeError):
        cfg.container = "other"  # type: ignore[misc]


def test_paths_are_path_objects(base_env):
    cfg = config.load(base_env)
    assert isinstance(cfg.source_path, Path) and isinstance(cfg.cert_path, Path)
