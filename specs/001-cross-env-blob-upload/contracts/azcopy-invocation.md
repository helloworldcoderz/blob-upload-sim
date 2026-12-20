# Contract: azcopy Invocation

`command.build(config) -> AzcopyInvocation` is a pure function: given the same `Config` it
always returns the same result, and it does no I/O. Unit tests pin the behaviour below.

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
| `--output-type=json` | Machine-readable output, used to decide the outcome (research R5). |
| `--log-level=WARNING` | Keeps azcopy's own log files small. |

Deliberately **absent**:

| Flag | Why it's left out |
|---|---|
| `--follow-symlinks` | Symbolic links are not followed (FR-018). |
| `--compare-hash` | The skip decision uses timestamps, per clarification B. |
| Any credential or SAS | Authentication goes through environment variables only. |

## Destination URL

```text
https://{STORAGE_ACCOUNT_NAME}.blob.core.windows.net/{STORAGE_CONTAINER_NAME}[/{prefix}]
```

**Prefix normalisation**:

1. Strip leading and trailing `/`.
2. Reject the prefix if it contains `\`, an empty segment (`a//b`), or a `.` or `..` segment.
3. Percent-encode each segment with `urllib.parse.quote(segment, safe="")`.
4. Join the segments with `/`.

A prefix that is empty after stripping means no prefix.

| Input | Result |
|---|---|
| `""` | `https://acct.blob.core.windows.net/files` |
| `"/inbound/app1/"` | `…/files/inbound/app1` |
| `"my folder"` | `…/files/my%20folder` |
| `"a/../b"` | `ConfigError` (`DESTINATION_PREFIX: invalid`) |

## Child environment

The child environment is `os.environ` plus the following overrides. Overrides win over any
`AZCOPY_*` values that were already present.

| Key | Value |
|---|---|
| `AZCOPY_AUTO_LOGIN_TYPE` | `SPN` |
| `AZCOPY_SPA_APPLICATION_ID` | `config.client_id` |
| `AZCOPY_TENANT_ID` | `config.tenant_id` |
| `AZCOPY_SPA_CERT_PATH` | `str(config.cert_path)` |
| `AZCOPY_SPA_CERT_PASSWORD` | `config.cert_password.reveal()`. Omitted when the password is empty. |
| `AZCOPY_DISABLE_SYSLOG` | `true` |

`CERT_PASSWORD` is **removed** from the child environment after it has been mapped, so the
secret exists under only one name.

### Writable locations (inherited, not built)

The child inherits these from the Job env ([environment.md](./environment.md)). `build()` does
**not** set or override them:

| Key | Value | Why |
|---|---|---|
| `HOME` | `/tmp` | The root filesystem is read-only; azcopy's `~/.azcopy` must be writable. |
| `AZCOPY_LOG_LOCATION` | `/tmp` | azcopy log files. |
| `AZCOPY_JOB_PLAN_LOCATION` | `/tmp` | Job plan files, needed by the follow-up `jobs show` command. |

If any of them is missing when the job runs, azcopy falls back to `~/.azcopy` and fails to
write on the read-only filesystem. That surfaces as a normal azcopy failure (exit 3).

## Follow-up command on failure

```text
azcopy jobs show <jobId> --with-status=Failed --output-type=json
```

It runs with the same child environment and uses its own short timeout (60 s). If it fails, the
job only loses the per-file details: the run is still reported as a failure with the counts it
has.

## Logging the invocation

- `argv` and `destination_url` are logged as an `azcopy.start` event, after redaction.
- `env_overrides` is **never** logged.
