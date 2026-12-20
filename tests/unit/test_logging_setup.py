from __future__ import annotations

import io
import json
import logging
import re

import pytest

from blob_upload import logging_setup, redact

from .conftest import FAKE_PASSWORD


@pytest.fixture
def capture():
    """A logger wired to the real formatter and filter, writing to a buffer."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging_setup.JsonFormatter())
    handler.addFilter(logging_setup.RedactionFilter())
    logger = logging.getLogger("test.capture")
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    def lines():
        return [json.loads(line) for line in buf.getvalue().splitlines()]

    yield logger, lines, buf
    logger.handlers = []


def test_one_json_object_per_line(capture):
    logger, lines, buf = capture
    logger.info("first", extra={"event": "a.one"})
    logger.warning("second\nwith newline", extra={"event": "a.two"})
    assert len(buf.getvalue().splitlines()) == 2
    recs = lines()
    assert [r["event"] for r in recs] == ["a.one", "a.two"]
    assert recs[1]["msg"] == "second\nwith newline"


def test_common_fields(capture):
    logger, lines, _ = capture
    logger.info("hello", extra={"event": "x.y"})
    rec = lines()[0]
    assert set(rec) >= {"ts", "level", "event", "msg"}
    assert rec["level"] == "INFO"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", rec["ts"])


def test_default_event_name(capture):
    logger, lines, _ = capture
    logger.info("no event given")
    assert lines()[0]["event"] == "log"


def test_extra_fields_included(capture):
    logger, lines, _ = capture
    logger.info("done", extra={"event": "scan.done", "files_found": 3, "paths": ["a", "b"]})
    rec = lines()[0]
    assert rec["files_found"] == 3 and rec["paths"] == ["a", "b"]


def test_message_args_rendered(capture):
    logger, lines, _ = capture
    logger.info("copied %d files", 7)
    assert lines()[0]["msg"] == "copied 7 files"


def test_registered_secret_masked_everywhere(capture):
    logger, lines, buf = capture
    redact.register(FAKE_PASSWORD)
    logger.info(
        "msg %s",
        FAKE_PASSWORD,
        extra={
            "event": "x",
            "argv": ["azcopy", FAKE_PASSWORD],
            "nested": {"k": [f"in-{FAKE_PASSWORD}"]},
        },
    )
    try:
        raise RuntimeError(f"boom {FAKE_PASSWORD}")
    except RuntimeError:
        logger.exception("failed", extra={"event": "run.error"})
    assert FAKE_PASSWORD not in buf.getvalue()
    recs = lines()
    assert "exc" in recs[1] and "RuntimeError" in recs[1]["exc"]


def test_secret_with_json_special_chars_masked(capture):
    logger, _, buf = capture
    tricky = 'p"a\\ss'
    redact.register(tricky)
    logger.info(f"value {tricky}")
    assert tricky not in buf.getvalue()
    assert json.dumps(tricky)[1:-1] not in buf.getvalue()


def test_pattern_redaction_applies_without_registration(capture):
    logger, _, buf = capture
    logger.info("env AZCOPY_SPA_CERT_PASSWORD=hunter2")
    assert "hunter2" not in buf.getvalue()


def test_configure_writes_to_stdout_and_is_idempotent(capsys):
    logging_setup.configure("INFO")
    logging_setup.configure("INFO")
    logging.getLogger("blob_upload.test").info("hi", extra={"event": "t"})
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1
    assert json.loads(out[0])["event"] == "t"


def test_configure_level(capsys):
    logging_setup.configure("WARNING")
    log = logging.getLogger("blob_upload.test")
    log.info("hidden")
    log.warning("shown")
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and json.loads(out[0])["msg"] == "shown"
