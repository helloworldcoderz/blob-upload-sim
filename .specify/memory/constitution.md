<!--
Sync Impact Report
==================
Version change: (unversioned template) → 1.0.0
Bump rationale: Initial ratification; all placeholders replaced with concrete principles.

Modified principles (placeholder → new title):
- [PRINCIPLE_1_NAME] → I. No Secrets in Code or Images (NON-NEGOTIABLE)
- [PRINCIPLE_2_NAME] → II. Environment-Only Configuration
- [PRINCIPLE_3_NAME] → III. Fail Loudly: Non-Zero Exit on Any Failure
- [PRINCIPLE_4_NAME] → IV. Structured, Credential-Safe Logging
- [PRINCIPLE_5_NAME] → V. Tested Command-Building Logic
Added principles:
- VI. Least-Privilege Kubernetes Runtime

Added sections:
- Technology Constraints (was [SECTION_2_NAME])
- Development Workflow & Quality Gates (was [SECTION_3_NAME])
- Governance (filled)

Removed sections: none

Dependent templates: not modified by this command (they read the constitution at runtime).

Follow-up TODOs: none. RATIFICATION_DATE set to first adoption date (2026-12-20).
-->

# Blob Upload Sim Constitution

## Core Principles

### I. No Secrets in Code or Images (NON-NEGOTIABLE)

- The client certificate, its private key, its password, and any other credential MUST NOT
  appear in source code, tests, fixtures, documentation examples, commit history, Dockerfiles,
  build arguments, or container image layers.
- Secrets MUST be supplied only at runtime, via Kubernetes Secrets mounted as files or injected
  as environment variables.
- Contributors and AI agents MUST NOT ask for, request, paste, or hardcode the real certificate
  or its password. Tests MUST use obviously fake placeholder values or generated throwaway
  material.
- `.dockerignore` and `.gitignore` MUST exclude certificate and key file extensions
  (e.g., `*.pfx`, `*.p12`, `*.pem`, `*.key`).

Rationale: A leaked certificate grants storage access; images and git history are long-lived
and widely copied, so secrets must never enter them.

### II. Environment-Only Configuration

- All runtime configuration (storage account, container, source path, certificate path,
  password source, tuning options) MUST be read from environment variables.
- There MUST be no config files baked into the image and no hardcoded environment-specific
  values (URLs, account names, paths) in code.
- Required variables MUST be validated at startup; a missing or invalid variable MUST cause
  an immediate, clearly logged failure naming the variable (never its secret value).
- Every supported variable MUST be documented with its purpose, whether it is required, and
  its default if any.

Rationale: Twelve-factor configuration keeps one image portable across environments and keeps
secrets out of artifacts.

### III. Fail Loudly: Non-Zero Exit on Any Failure

- The process MUST exit with a non-zero code on any failure: configuration error, missing
  input, subprocess failure, partial upload, timeout, or unhandled exception.
- Exit code 0 MUST mean the full operation succeeded.
- Exit codes from invoked subprocesses MUST be checked and propagated; failures MUST NOT be
  swallowed, retried silently forever, or downgraded to warnings.
- Distinct failure classes SHOULD map to distinct documented exit codes.

Rationale: Kubernetes Jobs, CronJobs, and CI rely on exit codes to detect failure, retry, and
alert.

### IV. Structured, Credential-Safe Logging

- Logs MUST be structured (one JSON object per line) with at least timestamp, level, and
  message fields, written to stdout/stderr.
- Logs MUST NEVER contain credentials: certificate contents, private keys, passwords, SAS
  tokens, or connection strings. This applies at every log level, including DEBUG, and to
  exception messages and logged command lines.
- Any command line that is logged MUST have secret-bearing arguments redacted before logging.
- Redaction MUST be covered by unit tests.

Rationale: Logs are shipped to aggregators with broad access; one leaked line compromises the
credential.

### V. Tested Command-Building Logic

- The logic that turns configuration into the upload command (arguments, flags, paths) MUST be
  a pure, side-effect-free function, separate from process execution.
- That logic MUST have unit tests covering required and optional parameters, invalid input,
  path and quoting edge cases, and redaction of secret arguments.
- Unit tests MUST run without network access, real storage accounts, or real certificates.

Rationale: The command builder is where most bugs live; keeping it pure makes it fully
testable without live infrastructure.

### VI. Least-Privilege Kubernetes Runtime

- Kubernetes manifests MUST run containers as non-root: `runAsNonRoot: true`, an explicit
  non-zero `runAsUser`, and `allowPrivilegeEscalation: false`.
- Containers SHOULD drop all Linux capabilities and use `readOnlyRootFilesystem: true` unless
  a documented exception is approved.
- PersistentVolumeClaim mounts holding source data MUST be mounted `readOnly: true`.
- Certificate material MUST come from a Kubernetes Secret volume, also mounted read-only.
- The container image MUST define a non-root user.

Rationale: The tool only reads data and uploads it; any write or root capability is
unnecessary attack surface and risks corrupting source data.

## Technology Constraints

- Language and runtime: Python 3.12. Code MUST NOT rely on features absent from 3.12.
- Dependencies MUST be minimal: prefer the standard library (`os`, `subprocess`, `logging`,
  `json`, `argparse`, `unittest`/`pytest`). Each third-party dependency MUST be justified in
  the plan and pinned to an exact version.
- Test-only dependencies MUST be kept separate from runtime dependencies.
- Container base images MUST be slim, pinned by tag or digest, and contain no secrets.

## Development Workflow & Quality Gates

Every change MUST pass these gates before merge:

1. Unit tests pass, including command-building and redaction tests.
2. A secret scan finds no credentials or certificate files in the change or image build
   context.
3. New or changed environment variables are documented.
4. Kubernetes manifests are checked for non-root `securityContext` and read-only PVC and
   Secret mounts.
5. Failure paths are verified to produce non-zero exit codes.

Plans (`/speckit-plan`) MUST include a Constitution Check that confirms each principle or
records a justified exception.

## Governance

- This constitution supersedes other project practices and guidance. Conflicts are resolved
  in favor of this document.
- Amendments require a written proposal stating the change and rationale, an updated version
  number, and review of dependent templates and docs for consistency.
- Versioning follows semantic versioning:
  - MAJOR: removal or backward-incompatible redefinition of a principle.
  - MINOR: a new principle or section, or materially expanded guidance.
  - PATCH: clarifications and wording fixes with no semantic change.
- Compliance is checked in every review. Any exception to a MUST rule needs an explicit,
  documented justification in the relevant plan; Principle I allows no exceptions.

**Version**: 1.0.0 | **Ratified**: 2026-12-20 | **Last Amended**: 2026-12-20
