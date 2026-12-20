"""Builders for fake azcopy --output-type=json lines.

azcopy prints one JSON object per line; MessageContent is itself a JSON-encoded string.
Field names follow azcopy v10; quickstart.md §6 lists the check against the pinned release.
"""

from __future__ import annotations

import json
import subprocess

JOB_ID = "11111111-2222-3333-4444-555555555555"


def line(message_type: str, content: dict | str) -> str:
    body = content if isinstance(content, str) else json.dumps(content)
    return json.dumps({"TimeStamp": "2026-12-20T10:00:00Z", "MessageType": message_type, "MessageContent": body})


def init(job_id: str = JOB_ID) -> str:
    return line("Init", {"LogFileLocation": "/tmp/x.log", "JobID": job_id, "IsCleanupJob": False})


def progress() -> str:
    return line("Progress", {"JobStatus": "InProgress", "TransfersCompleted": 1})


def end(
    status: str = "Completed",
    transferred: int = 3,
    failed: int = 0,
    skipped: int = 0,
    bytes_: int = 1234,
    failed_transfers: list | None = None,
) -> str:
    content = {
        "JobStatus": status,
        "TotalTransfers": transferred + failed + skipped,
        "TransfersCompleted": transferred,
        "TransfersFailed": failed,
        "TransfersSkipped": skipped,
        "TotalBytesTransferred": bytes_,
    }
    if failed_transfers is not None:
        content["FailedTransfers"] = failed_transfers
    return line("EndOfJob", content)


def error(text: str) -> str:
    return line("Error", text)


def output(*lines: str) -> str:
    return "\n".join(lines) + "\n"


class FakeProcess:
    """Stands in for subprocess.run. Returns queued results in order and records each call."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[dict] = []

    def __call__(self, argv, **kwargs):
        self.calls.append({"argv": list(argv), **kwargs})
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, BaseException):
            raise result
        returncode, stdout, stderr = result
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
