# Research: Cross-Environment Blob Upload Job

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Date**: 2026-12-20

The user's planning input fixed the stack: Python 3.12 wrapping azcopy via subprocess, SPN
certificate auto-login, python:3.12-slim, a Kubernetes Job on AKS, images in ACR, pytest, and 3
retries. The decisions below settle how those pieces meet the spec and the constitution. No
NEEDS CLARIFICATION items remain.

Behaviour marked **verify** depends on the exact azcopy release that gets pinned. The quickstart
includes a check for each one.

---

## R1. azcopy subcommand: `sync` vs `copy`

- **Decision**: Use `azcopy sync <source-dir> <container-url>[/<prefix>] --recursive=true
  --delete-destination=false`.
- **Rationale**: `sync` copies the *contents* of the source directory, which keeps relative paths
  exactly (FR-002). It compares last-modified times and skips files that aren't newer than the
  destination copy (FR-008, clarification B). With `--delete-destination=false` it never removes
  destination objects (FR-009). A re-run after a partial failure only transfers what is missing
  or newer (SC-006).
- **Alternatives considered**:
  - `azcopy copy --overwrite=ifSourceNewer`: similar skip logic, but `copy` nests the source
    folder name under the destination unless the source ends in `/*`, and that glob form drops
    hidden files. Rejected because it is easier to get the paths wrong.
  - A Python pre-pass that lists blobs and compares sizes: needs the Azure SDK or a second
    `azcopy list` call. Rejected under the minimal-dependency principle (see R2).

## R2. Size comparison in FR-008

- **Decision**: Rely on azcopy's last-modified-time comparison alone. FR-008 was amended to
  match (time-only), so there is no deviation from the spec.
- **Rationale**: By default `azcopy sync` decides what to transfer from timestamps, not sizes
  (**verify**). On a normal filesystem, any change to a file's content or size also updates its
  modification time, so the size check would almost never change the outcome. Adding it would
  need the Azure SDK, or a full listing parsed in Python, for a case that practically never
  happens at this scale (about 10 files).
- **Alternatives considered**: `--compare-hash=MD5`, which reads every file and goes against
  clarification B. A custom size pre-check, rejected for the reasons above.
- **Resolution**: FR-008 amended to "last-modified time" only on 2026-12-20.

## R3. Authentication: SPN certificate auto-login

- **Decision**: The wrapper sets these azcopy auto-login variables **in the child process
  environment only**, built from the job's own settings:

  | azcopy variable | Source setting |
  |---|---|
  | `AZCOPY_AUTO_LOGIN_TYPE=SPN` | constant |
  | `AZCOPY_SPA_APPLICATION_ID` | `AZURE_CLIENT_ID` |
  | `AZCOPY_TENANT_ID` | `AZURE_TENANT_ID` |
  | `AZCOPY_SPA_CERT_PATH` | `CERT_PATH` (file from a read-only Secret volume) |
  | `AZCOPY_SPA_CERT_PASSWORD` | `CERT_PASSWORD` (Secret, via `secretKeyRef`) |

- **Rationale**: Nothing secret goes on the command line, so it can't show up in `ps` output or
  in a logged argv. With auto-login there is no separate `azcopy login` step and no cached token
  file to protect. Mapping from neutral names (`AZURE_CLIENT_ID` and so on) keeps the
  environment-variable contract independent of azcopy. It also makes the mapping a pure,
  unit-testable function (Principle V).
- **Alternatives considered**:
  - Running `azcopy login --service-principal --certificate-path …` first. Rejected: it's an
    extra step and caches a token on disk.
  - Workload identity / managed identity. Out of scope: the user chose certificate SPN.

## R4. Password delivery

- **Decision**: The PFX file and its password live in one Kubernetes Secret, which the
  operator creates out of band (never committed). The PFX is mounted as a read-only file. The
  password reaches the container as the env var `CERT_PASSWORD` through `secretKeyRef`.
- **Rationale**: This matches the user's input and Principle I. `kubectl describe pod` shows
  only the reference, never the value. The wrapper reads the value once, passes it only into the
  child env, and registers it with the redactor (R7).
- **Alternatives considered**: Mounting the password as a file too. Equally valid, but it adds
  a file-path setting and a file read for no real security gain in a single-container pod.

## R5. Success and failure detection

> **Amended 2026-12-20**: the success rule is now: exit code 0, 0 failed transfers, and a
> `JobStatus` of `Completed` or `CompletedWithSkipped` *or no `EndOfJob` at all* (azcopy may
> print only "No transfers were scheduled."). The `azcopy jobs show` follow-up was dropped; the
> failed-file list comes from `EndOfJob.FailedTransfers` when azcopy includes it.

- **Decision**: Run azcopy with `--output-type=json`. Parse its JSON-lines stdout and decide the
  outcome from the `EndOfJob` message's summary (`JobStatus` and the failed-transfer counts),
  **together with** the process exit code. An attempt succeeds only if the exit code is 0,
  `JobStatus` is `Completed`, and the failed count is 0. A missing or unparseable summary counts
  as failure.
- **Rationale**: azcopy's exit code alone may not tell a clean run from one that completed with
  some errors (**verify**). Requiring all three signals guarantees the job never reports a false
  success (FR-012, Principle III).
- **Per-file failures (FR-013)**: after a failed attempt, run
  `azcopy jobs show <jobId> --with-status=Failed --output-type=json` to get the failed relative
  paths, and include them in the summary. The job plan files are kept on a writable emptyDir
  (R9), so the job ID can still be looked up there.

## R6. Retries and non-retryable failures

> **Superseded 2026-12-20**: the wrapper's retry loop, backoff and error classification were
> removed. azcopy's internal per-request retries cover FR-010, and the Job uses
> `backoffLimit: 2` for whole-run failures such as a DNS or token-endpoint blip. Sign-in,
> permission and missing-container errors now end with exit code 3, with azcopy's message.

- **Decision**:
  - `MAX_RETRIES` defaults to `3`: up to 3 retries after the first attempt, so at most 4
    attempts. Backoff is exponential: `RETRY_BACKOFF_SECONDS × 2^(n-1)`, default 10s → 10, 20,
    40.
  - Retrying is safe because `sync` is idempotent: each attempt only transfers what is still
    missing or newer.
  - **Not retried** (fail immediately, FR-011): authentication failures (output contains
    `AADSTS` or azcopy's auto-login failure message), permission failures
    (`AuthorizationPermissionMismatch` / HTTP 403), and a missing container
    (`ContainerNotFound`). Matching is a pure, unit-tested function on the redacted output.
  - Each attempt also has a timeout (`AZCOPY_TIMEOUT_SECONDS`, default 900). A timeout counts
    as a retryable failure.
  - The Kubernetes Job uses `backoffLimit: 0`, so pod-level retries don't multiply the wrapper's
    retries.
- **Alternatives considered**: Leaving all retrying to azcopy's internal per-request retry.
  It's kept (azcopy does it anyway), but it doesn't cover a whole job failing on something
  transient like DNS or a token endpoint blip.

## R7. Credential-safe structured logging

> **Amended 2026-12-20**: pattern-based redaction (PEM, `sig=`, Bearer) was removed. The wrapper
> never reads the certificate or handles tokens, so the only secret it can leak is the password.
> That value is masked in every log record and in azcopy's whole output streams. The JSON
> logger is a small function, not stdlib `logging`.

- **Decision**:
  - Use stdlib `logging` with a small JSON formatter: one object per line on stdout, with fields
    `ts`, `level`, `event`, `msg`, plus extra fields.
  - Add a redaction filter on the root handler. It masks:
    - (a) the exact secret values registered at startup (the password, and the cert path's file
      *content* is never read);
    - (b) patterns: PEM blocks, `sig=` / SAS query strings, `Authorization: Bearer …`, and any
      `AZCOPY_SPA_CERT_PASSWORD=` or `CERT_PASSWORD=` assignment.
  - Every azcopy stdout and stderr line goes through the same redactor before it is re-emitted
    as an `azcopy.output` record.
  - The environment is never logged. The argv is logged, also after redaction.
  - azcopy's own log files go to an emptyDir with `--log-level=WARNING`, and syslog is disabled
    (`AZCOPY_DISABLE_SYSLOG=true`).
- **Rationale**: Principle IV, FR-014, FR-015 and SC-004. Redacting in a log filter, rather than
  at each call site, means a careless log call can't leak.
- **Alternatives considered**: `structlog` or `python-json-logger`. Rejected: an extra dependency
  for about 30 lines of stdlib code.

## R8. Pre-scan of the source tree

> **Amended 2026-12-20**: the pre-scan is now a plain `os.walk` file count, used only for
> `files_found` and to work out `skipped`. Symlinks are no longer detected or reported (the
> volume holds none, FR-018 amended), and unreadable folders no longer fail the run by
> themselves; azcopy reports files it can't read as failed.

- **Decision**: Before running azcopy, walk the source with `os.walk(followlinks=False)` to count
  regular files and total bytes. It lists symbolic links as skipped, and fails early if the
  source is missing or unreadable. azcopy is run without `--follow-symlinks`. A real directory
  named `lost+found` at the source root is pruned before the walk enters it: ext4 creates it
  root-only (mode 0700) on every volume, so the non-root job can't list it, and it holds
  filesystem recovery data, not source files. A symlink with that name, or the name at any
  deeper level, gets no special treatment.
- **Rationale**: Gives an independent "files found" count for the summary (FR-013), reports
  symbolic links explicitly (FR-018), and handles the empty-volume case (success with 0 files).
  At about 10 files it costs nothing, and it only reads metadata (FR-016).

## R9. Container image

- **Decision**:
  - A multi-stage `Dockerfile`. The download stage (`python:3.12-slim`) fetches a **pinned**
    azcopy v10 Linux amd64 tarball, using build args `AZCOPY_VERSION` and `AZCOPY_SHA256`, and
    checks its SHA-256.
  - The final stage is `python:3.12-slim`, pinned by digest at implementation time. It copies
    only the `azcopy` binary and `src/`, creates user `app` (UID/GID 10001), and sets
    `USER 10001`. The writable paths (`HOME`, `AZCOPY_LOG_LOCATION`,
    `AZCOPY_JOB_PLAN_LOCATION`, all `/tmp`) are set in the Job env, not the image (R10).
  - Entrypoint: `python -m blob_upload`.
  - No pip install at runtime: the runtime uses the **stdlib only**.
- **Rationale**: Principles I and VI and the Technology Constraints. Checking the checksum makes
  the download reproducible and tamper-evident. The image contains no secrets, and
  `.dockerignore` excludes `*.pfx`, `*.p12`, `*.pem`, `*.key`, `.env` and `tests/`.
- **Alternatives considered**: Installing from Microsoft's apt repo. Rejected: it adds the repo's
  GPG key and apt metadata, which makes the image bigger and the build less reproducible.

## R10. Kubernetes Job

- **Decision**: `deploy/k8s/` contains a `ConfigMap` (non-secret settings) and a `Job`. The
  Secret is **not** committed: the quickstart shows how to create it from local files the
  operator already holds.
- **Job spec**:
  - `restartPolicy: Never`, `backoffLimit: 0`, `activeDeadlineSeconds: 1800`,
    `ttlSecondsAfterFinished: 86400`, `automountServiceAccountToken: false`.
  - Pod securityContext: `runAsNonRoot: true`, `runAsUser`/`runAsGroup`/`fsGroup: 10001`,
    `seccompProfile: RuntimeDefault`.
  - Container securityContext: `allowPrivilegeEscalation: false`,
    `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`.
  - Volumes:
    - the source PVC, with `persistentVolumeClaim.readOnly: true` **and** `volumeMount.readOnly:
      true`, mounted at `/data`;
    - the Secret, with `defaultMode: 0440` and `items` limited to the PFX, mounted read-only at
      `/var/run/secrets/blob-upload`;
    - an `emptyDir` at `/tmp`.
  - Container env (fixed values in `job.yaml`): `HOME=/tmp`, `AZCOPY_LOG_LOCATION=/tmp`,
    `AZCOPY_JOB_PLAN_LOCATION=/tmp`. With `readOnlyRootFilesystem: true`, azcopy can't write
    its default `~/.azcopy` folder anywhere else.
  - Small resource requests and limits (for example 100m/128Mi request and 1 CPU/512Mi limit).
- **Rationale**: Principle VI. The read-only flag is set on both the PVC and the mount, so even
  a mistaken mount stays read-only (FR-016). `fsGroup: 10001` makes Kubernetes give the Secret
  volume's files group 10001, so the non-root user can read the PFX through the group bit of
  mode 0440. Without it, the files are owned by root and the job can't read its certificate.
- **Note**: If the PVC is `ReadWriteOnce` and already mounted by another pod on a different node,
  the Job pod can't schedule. This is a deployment concern, recorded in the quickstart.

## R11. Destination URL

- **Decision**: The URL is
  `https://{STORAGE_ACCOUNT_NAME}.blob.core.windows.net/{STORAGE_CONTAINER_NAME}`, with
  `/{DESTINATION_PREFIX}` appended when a prefix is set. The prefix is normalised: leading and
  trailing `/` are stripped, `\` is rejected, and `..` and empty segments are rejected. Each
  segment is percent-encoded.
- **Rationale**: Gives deterministic, testable URL building (Principle V). The account and
  container names are checked against Azure's naming rules, so the URL can't be injected into.
- **Alternatives considered**: A configurable endpoint suffix for sovereign clouds. Deferred
  (YAGNI): all environments share one public-cloud tenant (clarification 3).

## R12. Testing

- **Decision**: pytest (test-only, in `requirements-dev.txt`) under `tests/unit/`:
  - config loading and validation;
  - argv, child-env and URL building;
  - prefix normalisation;
  - redaction;
  - azcopy JSON-output parsing and outcome classification;
  - retry and backoff logic, with an injected fake runner and sleep;
  - exit-code mapping in `main`.
- **Rationale**: Principle V needs the command builder to be pure and tested without a network or
  real certificates. Live end-to-end checks are manual, in the quickstart, because the
  infrastructure is owned outside this project.

---

## Verification against azcopy 10.34.2 (2026-12-20)

These checks used the pinned binary inside the built image, by reading the help text and
searching the binary for strings. No Azure account was used, so behaviour that needs a live
service is still open.

| Quickstart §6 item | Research | Result |
|---|---|---|
| 1. `sync` skips by last-modified time only | R2 | **Confirmed.** The help text says: "By default, sync works off of the last modified times unless you override that default behavior by using the --compare-hash flag." |
| 2. EndOfJob field names | R5 | **Corrected.** `JobStatus`, `TransfersCompleted`, `TransfersFailed`, `TransfersSkipped`, `TotalBytesTransferred`, `BytesOverWire`, `FailedTransfers` and `JobID` exist. The `CopyTransfers*` names assumed earlier **do not** exist, so `runner.SUMMARY_FIELDS` was updated. The statuses `CompletedWithSkipped` and `CompletedWithErrors` exist. |
| 2b. Message when there is nothing to transfer | R5 | **Confirmed.** The text is "No transfers were scheduled.", which `runner.ALREADY_IN_SYNC` matches. Whether this run also emits an EndOfJob record is still unverified; both cases are handled. |
| 3. Exit codes for Completed / CompletedWithErrors / Failed | R5 | **Open.** Needs a live run (quickstart V1, V3, V8). The success rule doesn't depend on the exit code alone. |
| 4. Symlinks without `--follow-symlinks` | R8 | **Partly confirmed.** The help text says `--follow-symlinks` "is not supported for … Blob storage in case of sync", so links are never followed. Whether azcopy logs or counts them is unverified; the job's own scan reports them either way. |
| 5. Error text patterns | R6 | **Partly confirmed.** "failed to perform Auto-login: %v" exists, and the AUTH pattern matches it case-insensitively. The 403 and ContainerNotFound texts come from the storage service, not the binary, and need a live run (quickstart V6, V7). |
| Auto-login env var names | R3 | **Confirmed.** All of `AZCOPY_AUTO_LOGIN_TYPE`, `AZCOPY_SPA_APPLICATION_ID`, `AZCOPY_SPA_CERT_PATH`, `AZCOPY_SPA_CERT_PASSWORD`, `AZCOPY_TENANT_ID`, `AZCOPY_DISABLE_SYSLOG`, `AZCOPY_LOG_LOCATION` and `AZCOPY_JOB_PLAN_LOCATION` are present. |
| `sync` flags used | R1 | **Confirmed.** `--recursive`, `--delete-destination`, `--put-md5` (shown in the sync examples), `--output-type`, `--log-level` and `--compare-hash` all exist. |
