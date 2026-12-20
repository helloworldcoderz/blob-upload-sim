# Data Model: Cross-Environment Blob Upload Job

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Date**: 2026-12-20

The job has no database. These are the in-memory types that flow through one run. All of them
are immutable dataclasses (`frozen=True`), except where noted.

## Config

Built once from environment variables by `config.load(environ)`. The full variable contract is
in [contracts/environment.md](./contracts/environment.md).

| Field | Type | Rule |
|---|---|---|
| `client_id` | str | Required. Must be a GUID. |
| `tenant_id` | str | Required. Must be a GUID. |
| `storage_account` | str | Required. Matches `^[a-z0-9]{3,24}$`. |
| `container` | str | Required. 3–63 characters of `[a-z0-9-]`. Starts and ends alphanumeric, no `--`. |
| `source_path` | Path | Required. Must exist, be a directory, and be readable. |
| `destination_prefix` | str \| None | Optional. Normalised (see the URL rules below). Empty becomes None. |
| `cert_path` | Path | Required, default `/var/run/secrets/blob-upload/cert.pfx`. Must exist and be readable. The content is never read. |
| `cert_password` | `Secret` | Optional; an empty string means no password. Wrapped in `Secret`, whose `__repr__` and `__str__` return `'***'`. |
| `max_retries` | int | Default 3. Range 0–10. |
| `retry_backoff_seconds` | float | Default 10. Range 0–300. |
| `azcopy_timeout_seconds` | int | Default 900. Range 30–21600. |
| `log_level` | str | Default `INFO`. One of DEBUG, INFO, WARNING, ERROR. |

**Validation**: every problem is collected, not just the first one. The result is raised as a
`ConfigError` that lists the names of the problem variables. Values never appear in it, and
GUIDs and names are only described as "invalid format".

## SourceScan

Result of walking `source_path` before azcopy runs (research R8).

| Field | Type | Notes |
|---|---|---|
| `file_count` | int | Number of regular files, recursive. A `lost+found` directory at the source root is never entered, so files in it are not counted. |
| `total_bytes` | int | Sum of their sizes. |
| `skipped_symlinks` | tuple[str, ...] | Relative paths of symbolic links, which are not followed. |
| `unreadable` | tuple[str, ...] | Relative paths of directories that couldn't be listed. Never contains the ignored root `lost+found`. |

## AzcopyInvocation

Pure output of `command.build(config)`. This is the main unit-test target.

| Field | Type | Notes |
|---|---|---|
| `argv` | tuple[str, ...] | For example `("azcopy", "sync", "/data", "https://acct.blob.core.windows.net/c/prefix", "--recursive=true", "--delete-destination=false", "--put-md5", "--output-type=json", "--log-level=WARNING")` |
| `env_overrides` | Mapping[str, str] | The `AZCOPY_*` auto-login variables plus `AZCOPY_DISABLE_SYSLOG=true`. Holds the password, and is never logged. |
| `destination_url` | str | Safe to log: it holds no SAS and no secrets. |

The full argument list and environment mapping are in
[contracts/azcopy-invocation.md](./contracts/azcopy-invocation.md).

## AttemptResult

One azcopy run, as parsed from its JSON-lines output (research R5).

| Field | Type | Notes |
|---|---|---|
| `attempt` | int | Counted from 1. |
| `exit_code` | int \| None | None if the attempt timed out. |
| `job_id` | str \| None | Taken from the `Init` message. |
| `job_status` | str \| None | From `EndOfJob`, for example `Completed`, `CompletedWithErrors` or `Failed`. |
| `transferred` | int | Files uploaded. |
| `skipped` | int | Files skipped as unchanged. |
| `failed` | int | Files that failed. |
| `bytes_transferred` | int | |
| `failed_paths` | tuple[str, ...] | From `azcopy jobs show --with-status=Failed`. Empty on success. |
| `error_class` | `ErrorClass` | Classification of the attempt (see below). |
| `duration_seconds` | float | |

`ErrorClass` (enum):

| Value | Meaning |
|---|---|
| `NONE` | Success. |
| `TRANSIENT` | Retry. |
| `AUTH` | Do not retry. |
| `PERMISSION` | Do not retry. |
| `CONTAINER_NOT_FOUND` | Do not retry. |
| `TIMEOUT` | Retry. |
| `AZCOPY_MISSING` | Do not retry. |

**Classification rule**:

| Condition | Class |
|---|---|
| Exit code 0, status `Completed` and `failed == 0` | `NONE` |
| A pattern match on the redacted output | `AUTH`, `PERMISSION` or `CONTAINER_NOT_FOUND` |
| Anything else | `TRANSIENT` |

A missing `EndOfJob` summary is always a failure.

## RunSummary

The final result, emitted as one `run.summary` log record (see
[contracts/cli-contract.md](./contracts/cli-contract.md)) and mapped to an exit code.

| Field | Type | Notes |
|---|---|---|
| `status` | `"success"` \| `"failure"` | |
| `exit_code` | int | 0, 2, 3, 4 or 1 (see the contract). |
| `files_found` | int | From `SourceScan`. |
| `uploaded` / `skipped` / `failed` | int | From the last attempt. |
| `skipped_symlinks` | int | |
| `bytes_uploaded` | int | |
| `attempts` | int | |
| `duration_seconds` | float | |
| `failures` | list[{path, reason}] | Paths are relative. Reasons are redacted. |
| `error` | str \| None | Top-level cause on failure. Redacted. |

## State transitions (one run)

```text
START
  → LOAD_CONFIG ──(ConfigError)──────────────────→ DONE(exit 2)
  → SCAN_SOURCE ──(missing/unreadable root)──────→ DONE(exit 2)
  → ATTEMPT n=1
        ├─ NONE ─────────────────────────────────→ DONE(exit 0)
        ├─ AUTH | PERMISSION | CONTAINER_NOT_FOUND → DONE(exit 4)
        ├─ AZCOPY_MISSING ───────────────────────→ DONE(exit 1)
        └─ TRANSIENT | TIMEOUT
              ├─ n ≤ max_retries → sleep(backoff·2^(n-1)) → ATTEMPT n+1
              └─ otherwise ──────────────────────→ DONE(exit 3)
  (any unexpected exception) ────────────────────→ DONE(exit 1)
```

`DONE` always emits a `run.summary` record before the process exits.
