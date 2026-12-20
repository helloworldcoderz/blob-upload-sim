# Quickstart & Validation: Cross-Environment Blob Upload Job

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md)

This guide shows how to run the unit tests, build the image, deploy the Job and check the result
against the spec. The infrastructure (storage account, container, service principal with
*Storage Blob Data Contributor*, AKS and ACR) already exists and is out of scope.

> **Secrets**: you supply the PFX file and its password from your own secure store when you
> create the Kubernetes Secret. Never commit them, paste them into tickets or chats, or bake them
> into the image. Placeholders below look like `<…>`.

## Prerequisites

- Python 3.12 and `pip`, for the unit tests
- Docker, or another OCI builder, plus `az` CLI access to push to ACR
- `kubectl` pointing at the AKS cluster and target namespace, which must be able to pull from ACR
- An existing PVC with the source files, in the same namespace
- Access to verify the container's contents, for example `az storage blob list --auth-mode login`
  in the portal or CLI

## 1. Unit tests (no network, no real certificate)

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/unit -q
```

**Expected**: all tests pass. These cover config validation, argv, URL and child-env building,
prefix normalisation, redaction, azcopy output parsing, retry and backoff, and exit-code mapping.
See [contracts/](./contracts/).

## 2. Build and push the image

```bash
az acr login --name <acr-name>
# The base image digest and azcopy version/SHA-256 are pinned as Dockerfile defaults.
# To change azcopy, add: --build-arg AZCOPY_VERSION=<10.x.y> --build-arg AZCOPY_SHA256=<sha256>
docker build -t <acr-name>.azurecr.io/blob-upload:<tag> .
docker push <acr-name>.azurecr.io/blob-upload:<tag>
```

**Check that the image holds no secrets and runs as non-root**:

```bash
docker run --rm --entrypoint id <acr-name>.azurecr.io/blob-upload:<tag>       # uid=10001
docker run --rm --entrypoint azcopy <acr-name>.azurecr.io/blob-upload:<tag> --version
docker history --no-trunc <acr-name>.azurecr.io/blob-upload:<tag> | grep -iE 'pfx|password|secret' \
  && echo "FAIL" || echo "OK: no secret references in layers"
```

## 3. Create the Secret (operator, from local files)

```bash
kubectl -n <namespace> create secret generic blob-upload-credentials \
  --from-file=cert.pfx=<path-to-your-local-pfx> \
  --from-literal=cert-password='<pfx-password>'
```

Clear your shell history afterwards if your policy requires it. If your organisation syncs
secrets from Key Vault, for example with the Secrets Store CSI driver, create the same Secret
name and keys that way instead.

## 4. Configure and run the Job

1. Edit `deploy/k8s/configmap.yaml`:
   - set `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `STORAGE_ACCOUNT_NAME`,
     `STORAGE_CONTAINER_NAME` and `SOURCE_PATH=/data`;
   - optionally set `DESTINATION_PREFIX`.
2. Edit `deploy/k8s/job.yaml` and set the image to `<acr-name>.azurecr.io/blob-upload:<tag>` and
   `claimName` to your PVC.
3. Apply both and follow the logs:

```bash
kubectl -n <namespace> apply -f deploy/k8s/configmap.yaml
kubectl -n <namespace> apply -f deploy/k8s/job.yaml
kubectl -n <namespace> wait --for=condition=complete --timeout=10m job/blob-upload \
  || kubectl -n <namespace> wait --for=condition=failed --timeout=1s job/blob-upload
kubectl -n <namespace> logs job/blob-upload
```

A Job can't be re-applied in place. To re-run it, run
`kubectl -n <namespace> delete job blob-upload` and then apply again.

> If the PVC is `ReadWriteOnce` and already mounted by a pod on another node, the Job pod stays
> `Pending`. Schedule it onto that node, or use a `ReadOnlyMany`/`ReadWriteMany` volume.

## 5. Validation scenarios

| # | Scenario | Steps | Expected | Spec |
|---|---|---|---|---|
| V1 | First full copy | Run against an empty container (or empty prefix) with a nested test tree, for example `a.txt`, `reports/2026/q1.csv`, `reports/2026/q2/detail.json`, plus a zero-byte file | Exit 0. `run.summary` shows `status: success` and `failed: 0`. Blob names match the relative paths exactly. Blob Content-MD5 matches the local `md5sum` for every file. | US1, FR-001–003, SC-001 |
| V2 | Unchanged re-run | Delete the Job and re-run it without changing anything | Exit 0. `uploaded: 0`, every file in `skipped`. Takes under 1 minute. | US3, FR-008, SC-002 |
| V3 | Changed and new file | Change one file (`touch` and edit it) and add one new file, then re-run | `uploaded: 2`. The container shows the new content. | US3 |
| V4 | Extra blob is kept | Upload an unrelated blob into the target path, then re-run | The blob is still there afterwards. | FR-009 |
| V5 | Bad config | Remove `STORAGE_CONTAINER_NAME` from the ConfigMap | Exit 2. `config.invalid` names `STORAGE_CONTAINER_NAME`. No azcopy run. | US2, FR-007 |
| V6 | Wrong password | Recreate the Secret with a wrong password (a distinctive throwaway string such as `Zz-NOT-REAL-9f3e`) | Exit 4 after **1** attempt, with no retries. `error` mentions authentication. The string appears nowhere in `kubectl logs`. | US2, US4, FR-011, SC-003, SC-004 |
| V7 | Missing container | Point `STORAGE_CONTAINER_NAME` at a container that doesn't exist | Exit 4, with no retries. | FR-011 |
| V8 | Transient failure | Temporarily block egress (for example with a NetworkPolicy) and use `RETRY_BACKOFF_SECONDS=1` | `retry.wait` records for attempts 1→2→3→4, then exit 3. | FR-010, R6 |
| V9 | Symbolic link | Add a symlink inside the source tree | `scan.symlink_skipped` is logged. The target is not uploaded. | FR-018 |
| V10 | Empty volume | Point `SOURCE_PATH` at an empty directory | Exit 0, `files_found: 0`. | Edge cases |
| V11 | Security posture | `kubectl get pod -l job-name=blob-upload -o yaml` | `runAsNonRoot: true`, `readOnlyRootFilesystem: true`, the PVC and Secret mounts are `readOnly: true`, capabilities drop `ALL`. | Principle VI |
| V12 | Credential scan | Run V1, V6 and V8 with `LOG_LEVEL=DEBUG`, then grep all logs for the password, `BEGIN`, `sig=` and `Bearer` | No matches. | FR-015, SC-004 |

## 6. Checks to run once against the pinned azcopy version

Research marked these behaviours **verify**. Confirm each one once when you pin
`AZCOPY_VERSION`, and record the result in `research.md`:

1. `sync` skips by last-modified time only. Size isn't compared without `--compare-hash` (R2).
2. The JSON `EndOfJob` summary field names: `JobStatus`, and the failed, completed and skipped
   counters (R5). The parser's field mapping must match them.
3. Exit codes for `Completed`, `CompletedWithErrors` and `Failed` (R5).
4. Symlinks are skipped when `--follow-symlinks` isn't given (R8).
5. The error text for a bad certificate password, a 403 and a missing container contains the
   patterns used for classification (R6).
