# Contract: Process Interface (Exit Codes and Log Output)

**Entrypoint**: `python -m blob_upload` (runs `blob_upload.upload.main`). It takes no
arguments; all input comes from environment variables ([environment.md](./environment.md)).

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Every regular file was uploaded or was already up to date. |
| `1` | Unexpected internal error, or the azcopy binary is missing or can't be run. |
| `2` | Configuration error: a missing or invalid variable, or the source folder or certificate file is missing. azcopy is not started. |
| `3` | azcopy reported a failure: failed files, sign-in rejected, permission denied, missing container, network error, or the time limit was reached. |

Any exit code other than 0 means failure (Constitution Principle III). The wrapper runs azcopy
once; whole-run retries are left to the Kubernetes Job's `backoffLimit`. That is safe because a
re-run skips the files that were already copied.

*Amended 2026-12-20: the former code `4` (non-retryable remote failure) is now part of `3`.
The azcopy error text in the summary says which failure it was.*

## Log records

Every line on stdout is one JSON object. Nothing else is written to stdout.

**Common fields**:

| Field | Type | Notes |
|---|---|---|
| `ts` | string | ISO-8601 UTC timestamp, for example `2026-12-20T10:15:00.123Z` |
| `level` | string | `INFO`, `WARNING` or `ERROR` |
| `event` | string | A stable event name, listed below |
| `msg` | string | Human-readable text |

**Events**:

| `event` | Level | Extra fields |
|---|---|---|
| `config.invalid` | ERROR | `problems: [{variable, reason}]` |
| `run.start` | INFO | `source_path`, `destination_url`, `files_found`, `argv` |
| `azcopy.error` | ERROR | None. `msg` is one azcopy `Error` message. |
| `azcopy.stderr` | WARNING | None. `msg` is one line of azcopy's stderr. |
| `run.summary` | INFO (success) / ERROR (failure) | Every `RunSummary` field ([data-model.md](../data-model.md)) |

**Example of a successful run's summary**:

```json
{"ts":"2026-12-20T10:15:42.010Z","level":"INFO","event":"run.summary","msg":"Upload succeeded",
 "status":"success","exit_code":0,"duration_seconds":6.4,"files_found":10,"uploaded":2,
 "skipped":8,"failed":0,"bytes_uploaded":3145728,"failures":[],"error":null}
```

(This is wrapped here for readability; the real record is a single line.)

## Credential guarantee

- The certificate password is the only secret the wrapper holds. Every string in every record
  is checked for it, and any occurrence is replaced with `***` before the record is written.
  azcopy's stdout and stderr are masked as whole streams before they are split into lines.
- The wrapper never reads the certificate file and never handles tokens or SAS values: azcopy
  reads the certificate and signs in by itself.
- The password is never on the azcopy command line, so the logged `argv` holds no secret.
- Unit tests check that a distinctive fake password never appears in captured output, including
  when azcopy or an exception echoes it (SC-004).
