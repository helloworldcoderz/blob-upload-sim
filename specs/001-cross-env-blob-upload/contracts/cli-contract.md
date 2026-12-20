# Contract: Process Interface (Exit Codes and Log Output)

**Entrypoint**: `python -m blob_upload`. It takes no arguments; all input comes from environment
variables ([environment.md](./environment.md)).

## Exit codes

| Code | Meaning | Retried by the wrapper? |
|---|---|---|
| `0` | Every regular file was uploaded or skipped as unchanged. | — |
| `1` | Unexpected internal error, or the azcopy binary is missing or can't be run. | No |
| `2` | Configuration error: a missing or invalid variable, or the source path or certificate file is missing or unreadable. | No (raised before any attempt) |
| `3` | The transfer still failed after all retries: failed files, a timeout, or a transient error. | Yes, up to `MAX_RETRIES` |
| `4` | Non-retryable remote failure: authentication rejected, permission denied, or the container doesn't exist. | No |

Any exit code other than 0 means failure (Constitution Principle III). Kubernetes marks the Job
`Failed`, because `backoffLimit: 0` means the pod isn't restarted.

## Log records

Every line on stdout is one JSON object. Nothing else is written to stdout. Python tracebacks
are caught and logged as one record with a redacted `exc` field.

**Common fields**:

| Field | Type | Notes |
|---|---|---|
| `ts` | string | ISO-8601 UTC timestamp, for example `2026-12-20T10:15:00.123Z` |
| `level` | string | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `event` | string | A stable event name, listed below |
| `msg` | string | Human-readable text |

**Events**:

| `event` | Level | Extra fields |
|---|---|---|
| `run.start` | INFO | `source_path`, `destination_url`, `max_retries` |
| `config.invalid` | ERROR | `problems: [{variable, reason}]` |
| `scan.done` | INFO | `files_found`, `total_bytes`, `skipped_symlinks` |
| `scan.symlink_skipped` | WARNING | `path` (relative) |
| `azcopy.start` | INFO | `attempt`, `argv` |
| `azcopy.output` | DEBUG / WARNING / ERROR | `attempt`, `message_type`, `content`. Redacted. Errors are logged at ERROR, progress at DEBUG. |
| `azcopy.end` | INFO / WARNING | `attempt`, `exit_code`, `job_status`, `transferred`, `skipped`, `failed`, `error_class` |
| `retry.wait` | WARNING | `attempt`, `next_attempt`, `sleep_seconds`, `reason` |
| `run.summary` | INFO (success) / ERROR (failure) | Every `RunSummary` field ([data-model.md](../data-model.md)) |

**Example of a successful run's summary**:

```json
{"ts":"2026-12-20T10:15:42.010Z","level":"INFO","event":"run.summary","msg":"Upload succeeded",
 "status":"success","exit_code":0,"files_found":10,"uploaded":2,"skipped":8,"failed":0,
 "skipped_symlinks":0,"bytes_uploaded":3145728,"attempts":1,"duration_seconds":6.4,
 "failures":[],"error":null}
```

(This is wrapped here for readability; the real record is a single line.)

## Credential guarantee

- No record, at any level, contains:
  - the PFX password;
  - PFX or PEM content;
  - an access token or bearer header;
  - a SAS `sig=` value.
- The redaction filter replaces any match with `***`. Unit tests cover the redactor directly,
  and an end-to-end test checks that a distinctive fake password never appears in captured
  output (SC-004).
