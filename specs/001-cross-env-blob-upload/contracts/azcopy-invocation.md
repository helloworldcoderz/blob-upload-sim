# Contract: azcopy Invocation

`upload.build_command(config) -> (argv, env_overrides)` is a pure function: given the same
`Config` it always returns the same result, and it does no I/O. Unit tests pin the behaviour
below (Constitution Principle V).

## argv

```text
azcopy sync <SOURCE_PATH> <DESTINATION_URL>
  --recursive=true
  --delete-destination=false
  --put-md5
  --output-type=json
  --log-level=WARNING
```

| Argument | Why |
|---|---|
| `sync` | Copies the directory *contents*, keeping relative paths. Skips files that aren't newer (FR-002, FR-008). |
| `--recursive=true` | Includes nested folders (FR-001). |
| `--delete-destination=false` | Never deletes extra objects in the container (FR-009). Stated explicitly even though it is the default. |
| `--put-md5` | Stores Content-MD5 on each blob, so SC-001 can be verified by checksum. |
| `--output-type=json` | Machine-readable output, used to decide the outcome. |
| `--log-level=WARNING` | Keeps azcopy's own log files small. |

Deliberately **absent**:

| Flag | Why it's left out |
|---|---|
| `--follow-symlinks` | Links are not followed (FR-018). azcopy doesn't support it for Blob sync anyway. |
| `--compare-hash` | The skip decision uses timestamps (FR-008). |
| Any credential or SAS | Authentication goes through environment variables only. |

## Destination URL

```text
https://{STORAGE_ACCOUNT_NAME}.blob.core.windows.net/{STORAGE_CONTAINER_NAME}[/{prefix}]
```

Each prefix segment is percent-encoded with `urllib.parse.quote(segment, safe="")` and the
segments are joined with `/`. An empty prefix means the container root.

| `DESTINATION_PREFIX` | Result |
|---|---|
| `""` or `"/"` | `https://acct.blob.core.windows.net/files` |
| `"/inbound/app1/"` | `…/files/inbound/app1` |
| `"my folder"` | `…/files/my%20folder` |
| `"a/../b"` | Configuration error (`DESTINATION_PREFIX: invalid`), exit code 2 |

## Child environment

The child environment is the job's own environment, **minus** `CERT_PASSWORD`, plus these
overrides, which win over any `AZCOPY_*` values already present:

| Key | Value |
|---|---|
| `AZCOPY_AUTO_LOGIN_TYPE` | `SPN` |
| `AZCOPY_SPA_APPLICATION_ID` | `AZURE_CLIENT_ID` |
| `AZCOPY_TENANT_ID` | `AZURE_TENANT_ID` |
| `AZCOPY_SPA_CERT_PATH` | `CERT_PATH` |
| `AZCOPY_SPA_CERT_PASSWORD` | `CERT_PASSWORD`. Omitted when the password is empty. |
| `AZCOPY_DISABLE_SYSLOG` | `true` |

`HOME`, `AZCOPY_LOG_LOCATION` and `AZCOPY_JOB_PLAN_LOCATION` are inherited from the Job env
([environment.md](./environment.md)), not built here.

## Running and reading the result

- azcopy runs **once**, with the `AZCOPY_TIMEOUT_SECONDS` time limit. azcopy retries failed
  requests internally; the wrapper has no retry loop.
- From stdout the wrapper reads `Error` messages and the `EndOfJob` totals: `JobStatus`,
  `TransfersCompleted`, `TransfersSkipped`, `TransfersFailed`, `TotalBytesTransferred` and
  `FailedTransfers` (`Src`, `ErrorCode`).
- **Success** means all three of these: the exit code is 0, `TransfersFailed` is 0, and
  `JobStatus` is `Completed` or `CompletedWithSkipped`, or there is no `EndOfJob` at all. azcopy
  may print only "No transfers were scheduled." when everything is already up to date.
- `azcopy sync` doesn't count unchanged files, so the summary's `skipped` is
  `files_found − uploaded − failed` when azcopy reports 0.

## Logging the invocation

- `argv` and `destination_url` are logged in the `run.start` record. They contain no secret.
- `env_overrides` is **never** logged.
