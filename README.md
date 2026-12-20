# blob-upload

A one-shot Kubernetes Job that copies every file from a mounted volume, including nested
folders, into an Azure Blob container in another environment's storage account. Each file keeps
its relative path.

It signs in as a service principal (the "technical account") using a certificate. Unchanged
files are skipped on re-runs, and every run ends with a single summary record and a precise exit
code.

It is a small Python 3.12 wrapper (standard library only) around
[`azcopy sync`](https://learn.microsoft.com/azure/storage/common/storage-ref-azcopy-sync).
Design documents are in [specs/001-cross-env-blob-upload/](specs/001-cross-env-blob-upload/).

## How it works

Everything is in one file, [src/blob_upload/upload.py](src/blob_upload/upload.py).

1. Validates all settings from environment variables, before any network call.
2. Counts the files in the source folder, for the summary.
3. Runs `azcopy sync <source> https://<account>.blob.core.windows.net/<container>[/<prefix>]`
   once.
   - Sign-in uses azcopy's service-principal certificate auto-login. Credentials are passed only
     through the azcopy process environment, never on the command line.
   - Files whose modification time isn't newer than the blob's are skipped.
   - Blobs that have no source file are never deleted.
   - azcopy retries failed requests itself. If the whole run fails, the Job re-runs the pod up
     to twice (`backoffLimit: 2`).
4. Writes a `run.summary` JSON record and exits. The certificate password is masked in every
   log line.

## Configuration

All settings are environment variables. The full contract, including validation rules, is in
[contracts/environment.md](specs/001-cross-env-blob-upload/contracts/environment.md).

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AZURE_CLIENT_ID` | yes | — | Service principal application (client) ID |
| `AZURE_TENANT_ID` | yes | — | Tenant ID, shared by both environments |
| `STORAGE_ACCOUNT_NAME` | yes | — | Target storage account |
| `STORAGE_CONTAINER_NAME` | yes | — | Target container, which must already exist |
| `SOURCE_PATH` | yes | — | Folder to copy (`/data` in the Job) |
| `DESTINATION_PREFIX` | no | none | Virtual folder inside the container |
| `CERT_PATH` | no | `/var/run/secrets/blob-upload/cert.pfx` | PFX file from the Secret volume |
| `CERT_PASSWORD` | no | empty | PFX password, from the Secret. **Never logged.** |
| `AZCOPY_TIMEOUT_SECONDS` | no | `900` | Time limit for the azcopy run |

The Job manifest also sets `HOME`, `AZCOPY_LOG_LOCATION` and `AZCOPY_JOB_PLAN_LOCATION` to
`/tmp`, which is an emptyDir, because the container's root filesystem is read-only.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Every file was uploaded or skipped as unchanged |
| `1` | Internal error, or the azcopy binary is missing |
| `2` | Configuration error: a missing or invalid variable, or the source folder or certificate can't be read |
| `3` | azcopy reported a failure: failed files, sign-in rejected, permission denied, missing container, network error, or timeout. The summary's `error` field holds azcopy's message. |

The log format and every event are described in
[contracts/cli-contract.md](specs/001-cross-env-blob-upload/contracts/cli-contract.md).

## Development

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/unit -q
```

The unit tests need no network, no azcopy and no real certificate. All test credentials are
obvious fakes.

## Build and push

```bash
az acr login --name <acr-name>
docker build -t <acr-name>.azurecr.io/blob-upload:<tag> .
docker push <acr-name>.azurecr.io/blob-upload:<tag>
```

The base image is pinned by digest. azcopy is downloaded from its GitHub release at a pinned
version and checked against its SHA-256. To change the azcopy version, pass `--build-arg
AZCOPY_VERSION=… --build-arg AZCOPY_SHA256=…`.

## Deploy

1. **Create the Secret** from the PFX file and password you already hold. Never commit them, and
   never put them in the image or in a manifest:

   ```bash
   kubectl -n <namespace> create secret generic blob-upload-credentials \
     --from-file=cert.pfx=<path-to-your-local-pfx> \
     --from-literal=cert-password='<pfx-password>'
   ```

   Your organisation may sync secrets from Key Vault instead, for example with the Secrets Store
   CSI driver. In that case, produce the same Secret name and keys that way.

2. **Fill in** [deploy/k8s/configmap.yaml](deploy/k8s/configmap.yaml) and the image and PVC name
   in [deploy/k8s/job.yaml](deploy/k8s/job.yaml).

3. **Run** the Job:

   ```bash
   kubectl -n <namespace> apply -f deploy/k8s/configmap.yaml -f deploy/k8s/job.yaml
   kubectl -n <namespace> logs -f job/blob-upload
   ```

   To run it again, delete the old Job first: `kubectl -n <namespace> delete job blob-upload`.

The Job runs as UID 10001 with a read-only root filesystem and all capabilities dropped. The
source PVC and the Secret are both mounted read-only. See
[quickstart.md](specs/001-cross-env-blob-upload/quickstart.md) for the full validation scenarios.

## Reading the result

The last log line is always the `run.summary` record:

```bash
kubectl -n <namespace> logs job/blob-upload | grep '"event": "run.summary"'
```

It contains `status`, `exit_code`, `files_found`, `uploaded`, `skipped`, `failed`,
`bytes_uploaded`, `duration_seconds`, `failures` (path and reason for each failed file azcopy
reports) and `error`.
