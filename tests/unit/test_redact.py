from __future__ import annotations

from blob_upload.redact import Redactor

from .conftest import FAKE_PASSWORD

PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----"


def test_registered_secret_masked():
    r = Redactor()
    r.register(FAKE_PASSWORD)
    assert r.redact(f"pw is {FAKE_PASSWORD}.") == "pw is ***."


def test_registered_secret_masked_inside_longer_token():
    r = Redactor()
    r.register(FAKE_PASSWORD)
    assert FAKE_PASSWORD not in r.redact(f"xx{FAKE_PASSWORD}yy")


def test_multiple_occurrences_and_secrets():
    r = Redactor()
    r.register("alpha-secret")
    r.register("beta-secret")
    out = r.redact("alpha-secret beta-secret alpha-secret")
    assert out == "*** *** ***"


def test_overlapping_secrets_longest_first():
    r = Redactor()
    r.register("abc")
    r.register("abcdef")
    assert r.redact("abcdef") == "***"


def test_empty_secret_not_registered():
    r = Redactor()
    r.register("")
    r.register(None)  # type: ignore[arg-type]
    assert r.redact("nothing to hide") == "nothing to hide"


def test_pem_block_masked():
    out = Redactor().redact(f"cert:\n{PEM}\ndone")
    assert "MIIEvQ" not in out
    assert "done" in out


def test_truncated_pem_masked():
    out = Redactor().redact("-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIU")
    assert "MIIBsz" not in out


def test_sas_signature_masked():
    url = "https://acct.blob.core.windows.net/c/f?sv=2022&sig=AbC%2Bsecret%3D&se=2026"
    out = Redactor().redact(url)
    assert "AbC%2Bsecret" not in out
    assert "sv=2022" in out and "se=2026" in out


def test_bearer_token_masked():
    out = Redactor().redact("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig")
    assert "eyJhbGci" not in out


def test_password_assignment_masked():
    r = Redactor()
    assert "hunter2" not in r.redact("AZCOPY_SPA_CERT_PASSWORD=hunter2 next")
    assert "hunter2" not in r.redact("CERT_PASSWORD: hunter2")
    assert "next" in r.redact("AZCOPY_SPA_CERT_PASSWORD=hunter2 next")


def test_plain_text_unchanged():
    text = "Uploaded reports/2026/q1.csv to https://acct.blob.core.windows.net/files"
    assert Redactor().redact(text) == text


def test_clear_forgets_secrets():
    r = Redactor()
    r.register(FAKE_PASSWORD)
    r.clear()
    assert r.redact(FAKE_PASSWORD) == FAKE_PASSWORD


def test_non_string_input_is_returned_as_string():
    assert Redactor().redact(42) == "42"  # type: ignore[arg-type]
