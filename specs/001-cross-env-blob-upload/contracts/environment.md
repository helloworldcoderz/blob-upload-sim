# Contract: Environment Variables

These are the job's only input (Constitution Principle II). Non-secret variables come from the
`blob-upload-config` ConfigMap. Secret values come from the `blob-upload-credentials` Secret,
which the operator creates out of band and which is never committed.

| Variable | Required | Default | Source | Description |
|---|---|---|---|---|
| `AZURE_CLIENT_ID` | yes | — | ConfigMap | Application (client) ID of the technical account (service principal). |
| `AZURE_TENANT_ID` | yes | — | ConfigMap | Tenant shared by both environments. |
| `STORAGE_ACCOUNT_NAME` | yes | — | ConfigMap | Target storage account name. |
| `STORAGE_CONTAINER_NAME` | yes | — | ConfigMap | Target blob container. It must already exist. |
| `SOURCE_PATH` | yes | — | ConfigMap | Directory to copy, for example `/data`, which is the read-only PVC mount. |
| `DESTINATION_PREFIX` | no | *(none)* | ConfigMap | Virtual folder inside the container, for example `inbound/app1`. Leading and trailing `/` are stripped; `.`, `..`, empty segments and `\` are rejected. |
| `CERT_PATH` | no | `/var/run/secrets/blob-upload/cert.pfx` | Pod spec | Path of the PFX file in the read-only Secret volume. |
| `CERT_PASSWORD` | no | *(empty: PFX has no password)* | Secret (`secretKeyRef`) | PFX password. **Secret**: never logged or echoed, and not passed to azcopy under this name. |
| `AZCOPY_TIMEOUT_SECONDS` | no | `900` | ConfigMap | Time limit for the azcopy run, a positive whole number. |

*Amended 2026-12-20: `MAX_RETRIES`, `RETRY_BACKOFF_SECONDS` and `LOG_LEVEL` were removed. The
wrapper no longer retries (azcopy retries each request itself), and it logs only a few records,
so there is no level to choose. If these variables are still set, they are ignored.*

## Fixed in the Job manifest (not operator-facing)

These are set as literal `env` entries in `deploy/k8s/job.yaml`, not in the ConfigMap or the
image. The root filesystem is read-only, so every path azcopy writes to must point at the
`/tmp` emptyDir.

| Variable | Value | Purpose |
|---|---|---|
| `HOME` | `/tmp` | azcopy writes its default `~/.azcopy` folder under the home directory. |
| `AZCOPY_LOG_LOCATION` | `/tmp` | azcopy log files go to the emptyDir. |
| `AZCOPY_JOB_PLAN_LOCATION` | `/tmp` | azcopy job plan files go to the emptyDir. |

## Derived and set only for the azcopy child process

The wrapper builds these from the variables above (see
[azcopy-invocation.md](./azcopy-invocation.md)). Operators **MUST NOT** set them directly.

| Variable | Built from |
|---|---|
| `AZCOPY_AUTO_LOGIN_TYPE` | Always `SPN` |
| `AZCOPY_SPA_APPLICATION_ID` | `AZURE_CLIENT_ID` |
| `AZCOPY_TENANT_ID` | `AZURE_TENANT_ID` |
| `AZCOPY_SPA_CERT_PATH` | `CERT_PATH` |
| `AZCOPY_SPA_CERT_PASSWORD` | `CERT_PASSWORD` |
| `AZCOPY_DISABLE_SYSLOG` | Always `true` |

## Validation behaviour

- All variables are checked before azcopy starts. The checks are: required variables are
  present and not blank, `SOURCE_PATH` is a directory, `CERT_PATH` is a file, the prefix rules
  above, and the timeout is a positive whole number.
- Formats such as GUIDs and account names are not checked by the wrapper. A wrong value shows up
  as an azcopy sign-in or connection error (exit code 3).
- If anything fails, the job logs one `config.invalid` record listing the offending variable
  **names** and a reason (`missing`, `not a directory`, `not found` or `invalid`), then exits
  with code **2**. Values are never included.
