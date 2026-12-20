"""Shared fixtures. Every credential and identifier here is fake."""

from __future__ import annotations

import logging

import pytest

from blob_upload import logging_setup, redact

FAKE_CLIENT_ID = "00000000-0000-0000-0000-000000000001"
FAKE_TENANT_ID = "00000000-0000-0000-0000-000000000002"
FAKE_PASSWORD = "Zz-NOT-REAL-9f3e"


@pytest.fixture(autouse=True)
def _reset_redactor():
    """Each test starts with no registered secrets."""
    redact.default.clear()
    yield
    redact.default.clear()


@pytest.fixture(autouse=True)
def _reset_root_logging():
    """Remove handlers installed by logging_setup.configure() so they don't outlive a test."""
    yield
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, logging_setup._HANDLER_MARK, False):
            root.removeHandler(handler)


@pytest.fixture
def source_dir(tmp_path):
    src = tmp_path / "data"
    src.mkdir()
    return src


@pytest.fixture
def cert_file(tmp_path):
    cert = tmp_path / "cert.pfx"
    cert.write_bytes(b"not a real certificate")
    return cert


@pytest.fixture
def base_env(source_dir, cert_file):
    """A complete, valid environment for config.load()."""
    return {
        "AZURE_CLIENT_ID": FAKE_CLIENT_ID,
        "AZURE_TENANT_ID": FAKE_TENANT_ID,
        "STORAGE_ACCOUNT_NAME": "targetacct01",
        "STORAGE_CONTAINER_NAME": "files",
        "SOURCE_PATH": str(source_dir),
        "CERT_PATH": str(cert_file),
        "CERT_PASSWORD": FAKE_PASSWORD,
    }
