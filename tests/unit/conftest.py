"""Shared fixtures. Every credential and identifier here is fake."""

from __future__ import annotations

import pytest

FAKE_CLIENT_ID = "00000000-0000-0000-0000-000000000001"
FAKE_TENANT_ID = "00000000-0000-0000-0000-000000000002"
FAKE_PASSWORD = "Zz-NOT-REAL-9f3e"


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
    """A complete, valid environment for read_config()."""
    return {
        "AZURE_CLIENT_ID": FAKE_CLIENT_ID,
        "AZURE_TENANT_ID": FAKE_TENANT_ID,
        "STORAGE_ACCOUNT_NAME": "targetacct01",
        "STORAGE_CONTAINER_NAME": "files",
        "SOURCE_PATH": str(source_dir),
        "CERT_PATH": str(cert_file),
        "CERT_PASSWORD": FAKE_PASSWORD,
    }
