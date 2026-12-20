# Data Model: Cross-Environment Blob Upload Job

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Date**: 2026-12-20
(simplified 2026-12-20)

The job has no database. These are the in-memory types that flow through one run, all in
`src/blob_upload/upload.py`.

## Config

Built once from environment variables by `read_config(environ)`, a frozen dataclass. The full
variable contract is in [contracts/environment.md](./contracts/environment.md).

| Field | Type | Rule |
|---|---|---|
| `client_id` | str | Required. |
| `tenant_id` | str | Required. |
| `account` | str | Required. |
| `container` | str | Required. |
| `source_path` | str | Required. Must be a directory. |
| `prefix` | str | Optional. Surrounding `/` stripped; `""` means the container root. `.`, `..`, empty segments and `\` are rejected. |
| `cert_path` | str | Default `/var/run/secrets/blob-upload/cert.pfx`. Must be a file. The content is never read. |
| `timeout_seconds` | int | Default 900. Must be a positive whole number. |
| `cert_password` | str | Optional; empty means no password. Excluded from `repr`. |

**Validation**: every problem is collected, not just the first one, and raised as one
`ConfigError` listing `(variable, reason)` pairs. Values never appear in it.

## Command

Pure output of `build_command(config)`: a tuple `(argv, env_overrides)`. This is the main
unit-test target (Principle V). The argument list and the environment mapping are in
[contracts/azcopy-invocation.md](./contracts/azcopy-invocation.md). `env_overrides` holds the
password and is never logged.

## AzcopyResult

What `parse_output(stdout)` reads from azcopy's JSON-lines output.

| Field | Type | Notes |
|---|---|---|
| `job_status` | str \| None | `EndOfJob.JobStatus`. None if azcopy printed no `EndOfJob`. |
| `uploaded` | int | `TransfersCompleted` |
| `skipped` | int | `TransfersSkipped`. `azcopy sync` usually reports 0 here. |
| `failed` | int | `TransfersFailed` |
| `bytes_uploaded` | int | `TotalBytesTransferred` |
| `failures` | list[{path, reason}] | From `FailedTransfers` (`Src`, `ErrorCode`), when azcopy includes it. |
| `errors` | list[str] | The text of every `Error` message. |

## RunSummary

The final result, emitted as one `run.summary` log record (see
[contracts/cli-contract.md](./contracts/cli-contract.md)) and mapped to an exit code.

| Field | Type | Notes |
|---|---|---|
| `status` | `"success"` \| `"failure"` | |
| `exit_code` | int | 0, 1, 2 or 3 (see the contract). |
| `duration_seconds` | float | |
| `files_found` | int | Files under `source_path`, counted with `os.walk`. Folders that can't be read are left out. |
| `uploaded` / `failed` / `bytes_uploaded` | int | From `AzcopyResult`. |
| `skipped` | int | `AzcopyResult.skipped`, or `files_found − uploaded − failed` when that is 0. |
| `failures` | list[{path, reason}] | From `AzcopyResult.failures`. |
| `error` | str \| None | The first azcopy error, the first stderr line, or a short description. Masked. |

## State transitions (one run)

```text
START
  → READ_CONFIG ──(ConfigError)──────────────────→ DONE(exit 2)
  → COUNT_FILES
  → RUN_AZCOPY (once)
        ├─ binary missing ───────────────────────→ DONE(exit 1)
        ├─ timeout ──────────────────────────────→ DONE(exit 3)
        ├─ exit 0, failed 0, status OK or absent ─→ DONE(exit 0)
        └─ anything else ────────────────────────→ DONE(exit 3)
  (any unexpected exception) ────────────────────→ DONE(exit 1)
```

`DONE` always emits a `run.summary` record before the process exits.
