# Contract: Environment Variables

These are the job's only input (Constitution Principle II). Non-secret variables come from the
`blob-upload-config` ConfigMap. Secret values come from the `blob-upload-credentials` Secret,
which the operator creates out of band and which is never committed.

| Variable | Required | Default | Source | Description |
|---|---|---|---|---|
| `AZURE_CLIENT_ID` | yes | — | ConfigMap | Application (client) ID of the technical account (service principal). GUID. |
| `AZURE_TENANT_ID` | yes | — | ConfigMap | Tenant shared by both environments. GUID. |
| `STORAGE_ACCOUNT_NAME` | yes | — | ConfigMap | Target storage account name, 3–24 lowercase letters or digits. |
| `STORAGE_CONTAINER_NAME` | yes | — | ConfigMap | Target blob container. It must already exist. |
| `SOURCE_PATH` | yes | — | ConfigMap | Directory to copy, for example `/data`, which is the read-only PVC mount. |
| `DESTINATION_PREFIX` | no | *(none)* | ConfigMap | Virtual folder inside the container, for example `inbound/app1`. Leading and trailing `/` are stripped; `..` and `\` are rejected. |
| `CERT_PATH` | no | `/var/run/secrets/blob-upload/cert.pfx` | Pod spec | Path of the PFX file in the read-only Secret volume. |
| `CERT_PASSWORD` | no | *(empty: PFX has no password)* | Secret (`secretKeyRef`) | PFX password. **Secret**: never logged, echoed or written to disk. |
| `MAX_RETRIES` | no | `3` | ConfigMap | Retries after the first attempt, 0–10. |
| `RETRY_BACKOFF_SECONDS` | no | `10` | ConfigMap | Base for exponential backoff (10, 20, 40 …). |
| `AZCOPY_TIMEOUT_SECONDS` | no | `900` | ConfigMap | Time limit for each attempt. |
| `LOG_LEVEL` | no | `INFO` | ConfigMap | DEBUG, INFO, WARNING or ERROR. Redaction applies at every level. |

## Fixed in the Job manifest (not operator-facing)

These are set as literal `env` entries in `deploy/k8s/job.yaml`, not in the ConfigMap or the
image. The root filesystem is read-only, so every path azcopy writes to must point at the
`/tmp` emptyDir.

| Variable | Value | Purpose |
|---|---|---|
| `HOME` | `/tmp` | azcopy writes its default `~/.azcopy` folder under the home directory. |
| `AZCOPY_LOG_LOCATION` | `/tmp` | azcopy log files go to the emptyDir. |
| `AZCOPY_JOB_PLAN_LOCATION` | `/tmp` | Job plan files go to the emptyDir. They are needed for `azcopy jobs show` after a failure. |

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

- All variables are validated before any network call.
- If anything fails, the job logs one `config.invalid` record listing the offending variable
  **names** and a reason such as `missing`, `invalid format`, `not a directory`, `not readable`
  or `out of range`, then exits with code **2**.
- Values are never included in the error. Not even non-secret ones are echoed, to keep the rule
  simple.
