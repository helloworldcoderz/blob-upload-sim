# Implementation Plan: Cross-Environment Blob Upload Job

**Branch**: `001-cross-env-blob-upload` | **Date**: 2026-12-20 | **Spec**: [spec.md](./spec.md)

**Note**: This template is filled in by the `/speckit-plan` command; its definition describes the execution workflow.

## Summary

A one-shot Kubernetes Job on AKS copies every file from a read-only PVC into a blob container
in another environment's storage account (same tenant). The job keeps relative paths, skips
unchanged files on re-runs, and fails loudly with a non-zero exit code.

The approach is a small Python 3.12 wrapper, written with the standard library only, around
`azcopy sync`:

1. **Settings**: the wrapper validates environment variables.
2. **Sign-in**: it sets up azcopy's service-principal certificate auto-login
   (`AZCOPY_AUTO_LOGIN_TYPE=SPN`). The certificate is a PFX file from a read-only Secret volume,
   and its password comes from the Secret. These go into the child process environment only.
3. **Command**: it builds the azcopy command with a pure, unit-tested function.
4. **Run**: it runs azcopy once, with a time limit. azcopy retries failed requests itself.
   *(Amended 2026-12-20.)*
5. **Result**: it reads azcopy's JSON output and emits JSON logs, with the password masked, and
   a final `run.summary` record.

The image is `python:3.12-slim` plus a pinned, checksum-verified azcopy binary, running as
UID 10001. It is pushed to ACR.

### Amendment 2026-12-20: simplified wrapper

The first implementation spread steps 1–5 over seven modules (about 1,100 lines). It was
replaced by a single file, `src/blob_upload/upload.py` (about 210 lines of code), that leans on
azcopy for everything it already does:

- **Kept**: environment-only settings checked at startup, the pure and unit-tested command
  builder, certificate sign-in through child-env variables only, JSON-lines logs, the masked
  password, a `run.summary` record, and a non-zero exit on any failure.
- **Removed**: the wrapper's retry loop and backoff (azcopy retries each request itself; the
  Job's `backoffLimit` re-runs a failed pod), error classification and exit code 4, the
  `azcopy jobs show` follow-up, pattern-based redaction (the wrapper only ever holds the
  password), the symlink scan and its report (the volume holds no links, FR-018 amended), and
  the `MAX_RETRIES`, `RETRY_BACKOFF_SECONDS` and `LOG_LEVEL` settings.

Where the sections below describe the removed parts, the contracts, the
[data model](./data-model.md) and this amendment take precedence.

## Technical Context

**Language/Version**: Python 3.12

**Primary Dependencies**:
- Runtime: the Python standard library only, plus the azcopy v10 binary (pinned version, checked
  by SHA-256).
- Test-only: pytest.

**Storage**: N/A. Source: a read-only PVC mounted at `/data`. Target: Azure Blob container.
Scratch: an emptyDir at `/tmp`, which is also `HOME`, `AZCOPY_LOG_LOCATION` and
`AZCOPY_JOB_PLAN_LOCATION` (set in the Job env), because the root filesystem is read-only.

**Testing**: pytest unit tests in `tests/unit/`, with no network and no real certificates. A
manual end-to-end check follows [quickstart.md](./quickstart.md).

**Target Platform**: Linux amd64 container on AKS. Image registry: ACR.

**Project Type**: CLI / batch job (a containerized one-shot process)

**Performance Goals**: For about 10 files under 20 MB in total, a first copy finishes within
2 minutes and an unchanged re-run within 1 minute (SC-002).

**Constraints**:
- No secrets in code, images, argv or logs.
- All configuration comes from environment variables.
- Any failure gives a non-zero exit code.
- Non-root, read-only root filesystem, read-only PVC and Secret mounts.
- Per-attempt timeout of 900 s. Job `activeDeadlineSeconds` is 1800.

**Scale/Scope**: About 10 files and under 20 MB per run, on a single pod. No parallelism tuning.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| # | Principle | How the design complies | Pre-research | Post-design |
|---|---|---|---|---|
| I | No secrets in code or images | The PFX file and password exist only in a Kubernetes Secret the operator creates out of band. Nothing is committed and no Secret manifest is included. Credentials reach azcopy through child-env variables, never argv (R3, R4). `.dockerignore` and `.gitignore` exclude `*.pfx`, `*.p12`, `*.pem`, `*.key` and `.env`. Tests use fake values. | PASS | PASS |
| II | Environment-only configuration | Every setting comes from an environment variable ([contracts/environment.md](./contracts/environment.md)). All problems are reported together, by variable name, before any network call. Exit code 2. | PASS | PASS |
| III | Non-zero exit on any failure | Exit codes 1, 2 and 3 ([contracts/cli-contract.md](./contracts/cli-contract.md)). Success requires exit code 0 **and** 0 failed transfers **and** an OK or absent `JobStatus`. *(Amended 2026-12-20.)* | PASS | PASS |
| IV | Structured, credential-safe logging | JSON-lines logging with the stdlib. Every string in every record, and azcopy's whole output streams, are masked for the password, the only secret the wrapper holds. argv carries no secret and the environment is never logged. Masking has unit tests, and quickstart V12 checks it end to end. *(Amended 2026-12-20.)* | PASS | PASS |
| V | Tested command-building logic | `upload.build_command(config)` is pure and returns argv and env overrides ([contracts/azcopy-invocation.md](./contracts/azcopy-invocation.md)). pytest covers it along with config, output parsing, exit codes and masking, with no network or certificates. | PASS | PASS |
| VI | Least-privilege Kubernetes runtime | `runAsNonRoot`, UID/GID 10001, pod `fsGroup: 10001` so the non-root user can read the 0440 PFX mount, no privilege escalation, all capabilities dropped, `readOnlyRootFilesystem: true`, seccomp RuntimeDefault. The PVC is `readOnly` on both the claim and the mount. The Secret volume is read-only with mode 0440. No service-account token (R10). | PASS | PASS |
| — | Technology constraints | Python 3.12. Runtime dependencies: none beyond the stdlib (azcopy was chosen by the user). pytest is kept in `requirements-dev.txt`. Base image and azcopy pinned. | PASS | PASS |

**Gate result**: PASS. No constitution violations.

## Project Structure

### Documentation (this feature)

```text
specs/001-cross-env-blob-upload/
├── plan.md              # This file
├── research.md          # Phase 0: decisions R1–R12
├── data-model.md        # Phase 1: Config, SourceScan, AzcopyInvocation, AttemptResult, RunSummary
├── quickstart.md        # Phase 1: build, deploy, validation scenarios V1–V12
├── contracts/
│   ├── environment.md        # Environment-variable contract
│   ├── azcopy-invocation.md  # argv, URL and child-env contract for the command builder
│   └── cli-contract.md       # Exit codes and JSON log record schema
├── checklists/
│   └── requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks, not created here)
```

### Source Code (repository root)

```text
src/
└── blob_upload/
    ├── __init__.py
    ├── __main__.py        # Entrypoint: raise SystemExit(upload.main())
    └── upload.py          # read_config → build_command (PURE) → run azcopy once →
                           #   parse_output → JSON summary → exit code

tests/
└── unit/
    ├── conftest.py        # Fake credentials, tmp source dir and cert file
    ├── azcopy_samples.py  # Builders for fake azcopy JSON lines, FakeProcess
    └── test_upload.py     # Config, command, parsing, exit codes, password never logged

deploy/
└── k8s/
    ├── configmap.yaml     # Non-secret settings (placeholder values)
    └── job.yaml           # Hardened Job: fsGroup 10001, PVC readOnly, Secret readOnly (0440),
                           #   emptyDir /tmp; env HOME, AZCOPY_LOG_LOCATION, AZCOPY_JOB_PLAN_LOCATION=/tmp

Dockerfile                 # Multi-stage: pinned azcopy download + SHA-256 check → python:3.12-slim, USER 10001
.dockerignore
.gitignore
pyproject.toml             # Project metadata, pytest config (pythonpath=src)
requirements-dev.txt       # pytest==<pinned>
README.md                  # Usage, env table (links to contract), secret creation
```

**Structure Decision** *(amended 2026-12-20)*: One module, `upload.py`. Inside it, the pure
functions (`build_command`, `destination_url`, `parse_output`) are separate from the one that
runs azcopy (`main`, which takes the process runner as a parameter), so Principle V's tests need
no network and no real azcopy. Deployment
manifests live under `deploy/k8s/`. There is deliberately no Secret manifest.

## Complexity Tracking

No constitution violations and no spec deviations. (FR-008 was amended to compare
last-modified time only, which matches `azcopy sync`; see research R2.)

## Post-Design Notes

- **Retries** *(amended 2026-12-20)*: the wrapper runs azcopy once. azcopy retries failed
  requests itself, and the Job's `backoffLimit: 2` re-runs a failed pod up to twice. A re-run is
  cheap because unchanged files are skipped.
- **azcopy behaviours to check against the pinned release** are listed in quickstart §6. The
  `EndOfJob` field names are read in one place, `upload.parse_output`.
