---

description: "Task list for the Cross-Environment Blob Upload Job"
---

# Tasks: Cross-Environment Blob Upload Job

**Input**: Design documents from `specs/001-cross-env-blob-upload/`

**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md),
[data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**Tests**: INCLUDED. Constitution Principle V requires unit tests for the command-building logic,
Principle IV requires tests for redaction, and the plan asks for pytest coverage of config and
command building. Within each phase, write the test tasks first and confirm they fail before
implementing.

**Organization**: Tasks are grouped by user story. The phases follow spec priority: US1, US2
and US4 are P1, and US3 is P2. Story labels keep the spec's numbering.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependency on incomplete tasks)
- **[Story]**: User story from spec.md (US1–US4)
- Paths are relative to the repository root (single project, per plan.md)

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Project skeleton, tooling and secret-exclusion files

- [X] T001 Create the directory layout from plan.md: `src/blob_upload/`, `tests/unit/` and `deploy/k8s/`. Add empty `src/blob_upload/__init__.py` and `tests/unit/__init__.py`.
- [X] T002 [P] Create `pyproject.toml` with project metadata (name `blob-upload`, `requires-python = ">=3.12,<3.13"`, **no runtime dependencies**) and `[tool.pytest.ini_options]` with `pythonpath = ["src"]` and `testpaths = ["tests"]`.
- [X] T003 [P] Create `requirements-dev.txt` pinning pytest to an exact version (test-only; Technology Constraints).
- [X] T004 [P] Create `.gitignore`. It must exclude `*.pfx`, `*.p12`, `*.pem`, `*.key`, `.env`, `__pycache__/`, `.pytest_cache/` and virtualenv folders (Principle I).
- [X] T005 [P] Create `.dockerignore`. It must exclude `*.pfx`, `*.p12`, `*.pem`, `*.key`, `.env`, `.git/`, `tests/`, `specs/`, `.specify/`, `.claude/` and `__pycache__/` (research R9).

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Configuration, redaction and logging. Every story depends on these. Redaction is
built here, not in US4, so no earlier increment can ever log a credential (Principle I is
non-negotiable).

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

### Tests (write first, must fail)

- [X] T006 [P] Write `tests/unit/test_config.py` covering `config.load(environ)`:
  - every required variable missing, with **all** problems reported together;
  - each validation rule in data-model.md `Config.client_id`, `Config.tenant_id`, `Config.storage_account`, `Config.container`, `Config.source_path` (using `tmp_path`), `Config.cert_path` (fake file in `tmp_path`), `Config.max_retries`, `Config.retry_backoff_seconds`, `Config.azcopy_timeout_seconds` and `Config.log_level`;
  - defaults for the optional variables listed in contracts/environment.md;
  - `ConfigError` messages contain variable names but **no values**;
  - `repr()`/`str()` of `Config.cert_password` (`Secret`) is `'***'`.
- [X] T007 [P] Write `tests/unit/test_redact.py` covering:
  - masking of registered secret values, including when they are embedded in longer strings;
  - PEM blocks, `sig=…` query values, `Authorization: Bearer …`, and `AZCOPY_SPA_CERT_PASSWORD=…` / `CERT_PASSWORD=…` assignments;
  - an empty secret is never registered, so nothing is over-masked;
  - non-secret text passes through unchanged.
- [X] T008 [P] Write `tests/unit/test_logging_setup.py`. Each record must be one JSON line with `ts` (ISO-8601 UTC, `Z`), `level`, `event` and `msg`, plus any extra fields. The redaction filter must mask registered secrets in `msg`, in extra fields and in formatted exception text. Format: contracts/cli-contract.md.

### Implementation

- [X] T009 [P] Implement `src/blob_upload/config.py` with:
  - a frozen `Config` dataclass;
  - a `Secret` wrapper (`reveal()`, with masked `__repr__`/`__str__`);
  - `ConfigError(problems: list[tuple[variable, reason]])`;
  - `load(environ: Mapping[str, str]) -> Config`, which enforces every field rule in data-model.md `Config.*` (`client_id`, `tenant_id`, `storage_account`, `container`, `source_path`, `destination_prefix`, `cert_path`, `cert_password`, `max_retries`, `retry_backoff_seconds`, `azcopy_timeout_seconds`, `log_level`) and reads the variable names from contracts/environment.md.

  `destination_prefix` normalisation is delegated to `command.normalize_prefix` (T016). Until then, store the raw value stripped of `/`, then switch to calling `normalize_prefix` in T016.
- [X] T010 [P] Implement `src/blob_upload/redact.py`. It provides `Redactor` with `register(secret: str)`, which ignores empty values, and `redact(text: str) -> str`, which masks with `***`. Use the pattern set from research R7. Provide a module-level default instance.
- [X] T011 Implement `src/blob_upload/logging_setup.py` (depends on T010). It provides:
  - a `JsonFormatter` (stdlib `logging`, UTC timestamps, extra fields taken from `record.__dict__` minus the standard attributes);
  - a `RedactionFilter` that rewrites `msg`, `args`, extra string fields and `exc_text` through the `Redactor`;
  - `configure(level)`, which installs one stdout handler on the root logger.
- [X] T012 Run `python -m pytest tests/unit -q`. T006, T007 and T008 must pass.

**Checkpoint**: Config, redaction and logging are ready. User story work can start.

---

## Phase 3: User Story 1 - Copy the full volume tree to the target container (Priority: P1) 🎯 MVP

**Goal**: One run copies every file, including nested ones, to the container under the same
relative path, signed in with the SPN certificate.

**Independent Test**: Quickstart V1. Run against an empty container with a nested test tree.
Blob names must match the relative paths and each Content-MD5 must match the local `md5sum`.

### Tests for User Story 1 (write first, must fail)

- [X] T013 [P] [US1] Write `tests/unit/test_command.py`:
  - `build(config)` returns the exact argv in contracts/azcopy-invocation.md, including the flags that must be present and those that must be absent;
  - the destination URL with and without a prefix;
  - the prefix normalisation table (`""`, `"/inbound/app1/"`, `"my folder"`, `"a/../b"` → `ConfigError`, `\`, `a//b`);
  - `env_overrides` keys and values for data-model.md `AzcopyInvocation.env_overrides`, with `AZCOPY_SPA_CERT_PASSWORD` omitted when the password is empty;
  - `build()` never sets `HOME`, `AZCOPY_LOG_LOCATION` or `AZCOPY_JOB_PLAN_LOCATION`.

  Use fake GUIDs and a fake password only.
- [X] T014 [P] [US1] Write `tests/unit/test_scan.py` using `tmp_path`:
  - a nested tree, giving the correct data-model.md `SourceScan.file_count` and `SourceScan.total_bytes`;
  - a zero-byte file is counted;
  - a symlink to a file and a symlink to a directory both go to `SourceScan.skipped_symlinks` and aren't followed;
  - an empty directory gives a count of 0;
  - a missing root raises.

  Skip the symlink cases on platforms that can't create them.
- [X] T015 [P] [US1] Write the parsing tests in `tests/unit/test_runner.py`. Feed recorded azcopy JSON-lines output (`Init`, `Progress`, `Info`, `EndOfJob`) to the parser and assert that data-model.md `AttemptResult.job_id`, `AttemptResult.job_status`, `AttemptResult.transferred`, `AttemptResult.skipped`, `AttemptResult.failed` and `AttemptResult.bytes_transferred` are filled correctly. Non-JSON lines must be tolerated without crashing.

### Implementation for User Story 1

- [X] T016 [P] [US1] Implement `src/blob_upload/command.py`:
  - frozen `AzcopyInvocation` (data-model.md `AzcopyInvocation.argv`, `AzcopyInvocation.env_overrides` and `AzcopyInvocation.destination_url`);
  - `normalize_prefix(raw) -> str | None`;
  - `destination_url(config)`;
  - `build(config) -> AzcopyInvocation`, which is pure (no I/O), exactly as in contracts/azcopy-invocation.md.

  Then update `config.load` (T009) to use `normalize_prefix` for data-model.md `Config.destination_prefix`.
- [X] T017 [P] [US1] Implement `src/blob_upload/scan.py`: `scan(source_path) -> SourceScan`. It uses `os.walk(followlinks=False)`, reads metadata only and never opens files (FR-016), and fills data-model.md `SourceScan.file_count`, `SourceScan.total_bytes`, `SourceScan.skipped_symlinks` and `SourceScan.unreadable` (directories reported through `os.walk`'s `onerror`). Log each symlink as a `scan.symlink_skipped` event.
- [X] T018 [US1] Implement the single-attempt execution and parsing in `src/blob_upload/runner.py`:
  - `parse_output(lines) -> partial AttemptResult`;
  - `run_once(invocation, attempt, timeout, run_process=subprocess.run)`. It runs azcopy with `env = os.environ | invocation.env_overrides`, captures stdout and stderr as text, and logs `azcopy.start` (argv) and one `azcopy.output` record per line. Lines are not redacted yet (US4).

  Keep the EndOfJob field-name mapping in one module-level dict, so it can be adjusted later (quickstart §6).
- [X] T019 [US1] Implement a minimal `src/blob_upload/main.py`: `main(environ=os.environ) -> int`. It calls `logging_setup.configure`, `config.load`, `scan.scan` and `command.build`, makes one `runner.run_once` call, and logs `run.start` and `scan.done`. It returns 0 if the attempt exit code is 0 and `JobStatus` is `Completed`, otherwise 1. The full exit-code mapping comes in US2.
- [X] T020 [US1] Implement `src/blob_upload/__main__.py`: `raise SystemExit(main())`.
- [X] T021 [P] [US1] Create the multi-stage `Dockerfile` per research R9:
  - download stage: `ARG AZCOPY_VERSION`, `ARG AZCOPY_SHA256`, fetch the azcopy v10 linux-amd64 tarball, run `sha256sum -c`, extract the binary;
  - final stage: `python:3.12-slim` (pin the digest in T045), `COPY` only the `azcopy` binary to `/usr/local/bin/` and `src/` to `/app/src`, `ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1`, create user and group `app` with UID/GID 10001, `USER 10001`, `ENTRYPOINT ["python", "-m", "blob_upload"]`;
  - no pip install. `HOME` and the `AZCOPY_*` locations are **not** set here.
- [X] T022 [P] [US1] Create `deploy/k8s/configmap.yaml` (`blob-upload-config`) with placeholder values for every ConfigMap-sourced variable in contracts/environment.md.
- [X] T023 [P] [US1] Create `deploy/k8s/job.yaml` per research R10:
  - Job settings: `restartPolicy: Never`, `backoffLimit: 0`, `activeDeadlineSeconds: 1800`, `ttlSecondsAfterFinished: 86400`, `automountServiceAccountToken: false`.
  - Pod securityContext: `runAsNonRoot: true`, `runAsUser`/`runAsGroup`/`fsGroup: 10001`, `seccompProfile: RuntimeDefault`.
  - Container securityContext: `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`.
  - Environment:
    - `envFrom` the ConfigMap;
    - `CERT_PASSWORD` from `secretKeyRef` (`blob-upload-credentials`, key `cert-password`, `optional: true`);
    - literal `HOME=/tmp`, `AZCOPY_LOG_LOCATION=/tmp`, `AZCOPY_JOB_PLAN_LOCATION=/tmp`;
    - `CERT_PATH=/var/run/secrets/blob-upload/cert.pfx`.
  - Volumes:
    - source PVC with `readOnly: true` on both the claim and the mount, at `/data`;
    - Secret volume with `items: [cert.pfx]`, `defaultMode: 0440`, mounted read-only at `/var/run/secrets/blob-upload`;
    - `emptyDir` at `/tmp`.
  - Small resource requests and limits.
  - **No Secret manifest.**
- [X] T024 [US1] Run `python -m pytest tests/unit -q`. T013, T014 and T015 must pass.

**Checkpoint**: The MVP copies the tree. Validate with quickstart V1 and V11.

---

## Phase 4: User Story 2 - Clear success or failure result (Priority: P1)

**Goal**: Each run ends with a `run.summary` record and an exact exit code (0/1/2/3/4).
Transient failures are retried up to `MAX_RETRIES`. Authentication, permission and
missing-container failures stop on the first attempt.

**Independent Test**: Quickstart V5 (exit 2), V6 (exit 4 after one attempt), V7 (exit 4) and
V8 (retries, then exit 3). A clean run gives exit 0 with `failed: 0`.

### Tests for User Story 2 (write first, must fail)

- [X] T025 [P] [US2] Add classification tests to `tests/unit/test_runner.py`. They must check:
  - every row of the data-model.md `AttemptResult.error_class` classification rule;
  - a missing EndOfJob is a failure, never `NONE`;
  - exit code 0 with `CompletedWithErrors`, or with `failed > 0`, is a failure;
  - sample error texts for `AUTH` (`AADSTS…`, auto-login failure), `PERMISSION` (`AuthorizationPermissionMismatch`, 403) and `CONTAINER_NOT_FOUND`;
  - a timeout gives `TIMEOUT` with data-model.md `AttemptResult.exit_code` set to `None`;
  - `FileNotFoundError` from the process call gives `AZCOPY_MISSING`.
- [X] T026 [P] [US2] Add retry-loop tests to `tests/unit/test_runner.py`, using an injected fake `run_once` and `sleep`. They must check:
  - backoff sequence 10, 20, 40 for the default data-model.md `Config.max_retries` and `Config.retry_backoff_seconds`;
  - at most `max_retries + 1` attempts;
  - no retry for `AUTH`, `PERMISSION`, `CONTAINER_NOT_FOUND` or `AZCOPY_MISSING`;
  - an immediate stop on the first `NONE`;
  - a `retry.wait` record with the fields from contracts/cli-contract.md.
- [X] T027 [P] [US2] Write `tests/unit/test_main.py` for exit-code mapping, with `config`, `scan` and the runner patched. Cover:
  - a config error gives 2 and one `config.invalid` record listing the variable names;
  - a missing or unreadable source root gives 2;
  - `NONE` gives 0;
  - a transient failure after retries gives 3;
  - `AUTH`/`PERMISSION`/`CONTAINER_NOT_FOUND` gives 4;
  - `AZCOPY_MISSING` or an unexpected exception gives 1;
  - exactly one `run.summary` record is emitted in every case, with every data-model.md `RunSummary` field (`RunSummary.status`, `RunSummary.exit_code`, counts, `RunSummary.failures`, `RunSummary.error`).

### Implementation for User Story 2

- [X] T028 [US2] In `src/blob_upload/runner.py`, add:
  - the `ErrorClass` enum and `classify(result, output_text) -> ErrorClass`, a pure function with the patterns in one module-level table, implementing the data-model.md `AttemptResult.error_class` rule;
  - timeout handling (`subprocess.TimeoutExpired` → `TIMEOUT`, data-model.md `Config.azcopy_timeout_seconds`);
  - `FileNotFoundError`/`PermissionError` → `AZCOPY_MISSING`;
  - `azcopy.end` logging.
- [X] T029 [US2] In `src/blob_upload/runner.py`, add `fetch_failed_paths(job_id, env, run_process)`. It runs `azcopy jobs show <jobId> --with-status=Failed --output-type=json` with a 60 s timeout and returns data-model.md `AttemptResult.failed_paths`. Any error in this follow-up gives an empty tuple and a WARNING record, never an exception (contracts/azcopy-invocation.md).
- [X] T030 [US2] In `src/blob_upload/runner.py`, add `run_with_retries(invocation, config, run_once=…, sleep=time.sleep) -> list[AttemptResult]`. It follows the state transitions in data-model.md, using data-model.md `Config.max_retries` and `Config.retry_backoff_seconds` with backoff `base × 2^(n-1)`, and logs `retry.wait` before each sleep.
- [X] T031 [US2] Finish `src/blob_upload/main.py`:
  - catch `ConfigError` → exit 2 and log `config.invalid` with `problems`;
  - missing or unreadable source root → exit 2;
  - call `run_with_retries`, then build `RunSummary` (data-model.md `RunSummary.*`) from the `SourceScan` and the last `AttemptResult`;
  - map to exit codes exactly as in contracts/cli-contract.md;
  - wrap everything in a top-level `except Exception` that logs one record with the redacted `exc` field and returns 1;
  - always emit `run.summary`: INFO on success, ERROR on failure.
- [X] T032 [US2] Run `python -m pytest tests/unit -q`. T025, T026 and T027 must pass.

**Checkpoint**: The outcome is unambiguous for every failure class. Validate with quickstart
V5–V8 and V10.

---

## Phase 5: User Story 4 - Credentials never appear in output (Priority: P1)

**Goal**: The PFX password, certificate material, tokens and SAS values never reach any output,
at any log level and on any error path.

**Independent Test**: Quickstart V12. Run V1, V6 and V8 at `LOG_LEVEL=DEBUG` with the
distinctive fake password, then grep all logs. Unit-level: T033 shows that the fake password
never appears in captured stdout or stderr.

### Tests for User Story 4 (write first, must fail)

- [X] T033 [P] [US4] Add end-to-end secret-leak tests to `tests/unit/test_main.py`. Set `CERT_PASSWORD="Zz-NOT-REAL-9f3e"` and use a fake `run_process` whose stdout and stderr echo that password, a PEM block, a `sig=` URL and a `Bearer` token. Run `main()` at DEBUG through four paths: success, AUTH failure, retries-exhausted, and an unexpected exception raised with the password in its message. Assert that none of these values appears anywhere in `capsys`/`caplog` output.
- [X] T034 [P] [US4] Add to `tests/unit/test_command.py`:
  - the child environment built by the runner contains `AZCOPY_SPA_CERT_PASSWORD` but **not** `CERT_PASSWORD`;
  - `AzcopyInvocation.argv` contains no secret value;
  - `repr(invocation)` doesn't show `env_overrides` values (data-model.md `AzcopyInvocation.env_overrides`).

### Implementation for User Story 4

- [X] T035 [US4] In `src/blob_upload/main.py`, register data-model.md `Config.cert_password` with the default `Redactor` right after `config.load` succeeds, before anything else is logged. Also register the raw `CERT_PASSWORD` from `environ` **before** validation, so even a `config.invalid` path can't leak it.
- [X] T036 [US4] In `src/blob_upload/runner.py`:
  - send every azcopy stdout and stderr line through `redact` before logging or classification;
  - build the child env as `os.environ` minus `CERT_PASSWORD`, plus `env_overrides`;
  - log `argv` only after redaction;
  - never log the env.
- [X] T037 [US4] In `src/blob_upload/command.py`, give `AzcopyInvocation` a custom `__repr__` that masks `env_overrides` values (for example with `field(repr=False)` plus a key-only summary).
- [X] T038 [US4] Run `python -m pytest tests/unit -q`. T033 and T034 must pass.

**Checkpoint**: The credential guarantee is backed by tests. Validate with quickstart V6 and V12.

---

## Phase 6: User Story 3 - Skip unchanged files on re-runs (Priority: P2)

**Goal**: Re-runs upload only new files and files with a newer modification time (FR-008,
time-only). Extra blobs in the container are never deleted, and a re-run after a partial
failure finishes the copy.

**Independent Test**: Quickstart V2 (unchanged re-run: `uploaded: 0`, under 1 minute), V3
(one changed and one new file: `uploaded: 2`) and V4 (an extra blob survives).

### Tests for User Story 3 (write first, must fail)

- [X] T039 [P] [US3] Add to `tests/unit/test_command.py`:
  - argv uses the `sync` subcommand, includes `--delete-destination=false`, and does **not** include `--compare-hash`, `--overwrite` or `--mirror-mode`. These pin FR-008, FR-009 and research R1/R2.
- [X] T040 [P] [US3] Add to `tests/unit/test_runner.py`: an EndOfJob sample for an all-skipped re-run maps to `transferred=0`, `skipped=N`, `failed=0` and is classified as `NONE` (data-model.md `AttemptResult.skipped`).
- [X] T041 [P] [US3] Add to `tests/unit/test_main.py`: when the attempt reports all files skipped, `run.summary` shows `status: success`, `uploaded: 0` and `skipped == files_found` (data-model.md `RunSummary.status`).

### Implementation for User Story 3

- [X] T042 [US3] Confirm that the skip counter in the EndOfJob field mapping in `src/blob_upload/runner.py` feeds `RunSummary` `skipped`. Map the sync-specific counter names; quickstart §6 item 2 must be confirmed against the pinned azcopy.
- [X] T043 [US3] Run `python -m pytest tests/unit -q`. T039, T040 and T041 must pass.

**Checkpoint**: All four user stories work. Validate with quickstart V2–V4 and V9.

---

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: Pinning, docs and end-to-end validation

- [X] T044 [P] Write `README.md`. Include:
  - purpose;
  - the environment-variable table, linking to `specs/001-cross-env-blob-upload/contracts/environment.md`;
  - exit codes, linking to contracts/cli-contract.md;
  - build and push to ACR;
  - creating the Secret from the operator's own local PFX (placeholders only);
  - running the Job and reading `run.summary`.

  It must contain **no real identifiers or secrets**.
- [X] T045 Pin the versions:
  - the `python:3.12-slim` digest in `Dockerfile`;
  - the azcopy `AZCOPY_VERSION` and `AZCOPY_SHA256` defaults in `Dockerfile`, taken from the official release;
  - the pytest version in `requirements-dev.txt`.

  Check that `docker build` succeeds and that `docker run --entrypoint id` shows `uid=10001`.
- [ ] T046 Against the pinned azcopy, run the five checks in quickstart.md §6: time-only skip, EndOfJob field names, exit codes, symlink handling, and error text patterns. Adjust the field-mapping and pattern tables in `src/blob_upload/runner.py` if needed, and record the results under the matching items in `specs/001-cross-env-blob-upload/research.md` (R2, R5, R6, R8).
- [X] T047 [P] Scan the repository and the build context for secrets. There must be no `*.pfx`, `*.p12`, `*.pem` or `*.key` files and no password-like literals outside test fakes. `docker history --no-trunc` must show no secret references (quickstart §2).
- [ ] T048 Run the full validation in `specs/001-cross-env-blob-upload/quickstart.md`, V1–V12, on AKS, and record pass/fail for each scenario, including SC-002 timings.
- [X] T049 Fix found during the first AKS run: ignore a real `lost+found` directory at the source root in `src/blob_upload/scan.py` (ext4 creates it root-only, which made a fully successful run exit 3). Tests in `tests/unit/test_scan.py` and `tests/unit/test_main.py`; spec Edge Cases, data-model.md `SourceScan` and research.md R8 updated.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies.
- **Foundational (Phase 2)**: Depends on Setup. Blocks all stories.
- **US1 (Phase 3)**: Depends on Foundational. This is the MVP.
- **US2 (Phase 4)**: Depends on US1, because it extends `runner.py` and `main.py` from T018/T019.
- **US4 (Phase 5)**: Depends on US2. It hardens `main.py` and `runner.py` after their final shape, and T033 exercises the US2 failure paths. Foundational redaction already protects US1 and US2 output in the meantime.
- **US3 (Phase 6)**: Depends on US1 only. It can run in parallel with US2 and US4, but T042 touches `runner.py`, so coordinate on that file.
- **Polish (Phase 7)**: Depends on all stories.

### Story Dependency Graph

```text
Setup → Foundational → US1 (MVP) ─┬─→ US2 → US4 ─┐
                                  └─→ US3 ───────┴─→ Polish
```

### Within Each Phase

- Write the test tasks first and confirm they fail.
- Pure modules (`config`, `redact`, `command`) come before the ones with side effects (`scan`, `runner`, `main`).
- Each phase ends with a pytest run (T012, T024, T032, T038, T043).

### Parallel Opportunities

- **Setup**: T002–T005 in parallel.
- **Foundational**: tests T006–T008 in parallel, then T009 and T010 in parallel, then T011.
- **US1**: tests T013–T015 in parallel. T016, T017, T021, T022 and T023 are in different files and can run in parallel. T018 → T019 → T020 are sequential.
- **US2**: tests T025–T027 in parallel. T028 → T029 → T030 are in the same file and must be sequential. T031 comes after them.
- **US4**: tests T033 and T034 in parallel. T035, T036 and T037 are in different files and can run in parallel.
- **US3**: tests T039–T041 in parallel. The phase can run alongside US2/US4 except for `runner.py`.
- **Polish**: T044 and T047 in parallel with T045. T046 needs T045. T048 is last.

---

## Parallel Example: User Story 1

```bash
# Tests first, together:
Task: "T013 Write tests/unit/test_command.py (argv, URL, prefix, env overrides)"
Task: "T014 Write tests/unit/test_scan.py (nested tree, symlinks, empty dir)"
Task: "T015 Write parsing tests in tests/unit/test_runner.py"

# Then the independent implementation files, together:
Task: "T016 Implement src/blob_upload/command.py"
Task: "T017 Implement src/blob_upload/scan.py"
Task: "T021 Create Dockerfile"
Task: "T022 Create deploy/k8s/configmap.yaml"
Task: "T023 Create deploy/k8s/job.yaml"
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Phase 1 Setup → Phase 2 Foundational (config, redaction, logging).
2. Phase 3 US1: the tree copies to the container.
3. **STOP and VALIDATE**: quickstart V1 and V11. The MVP already never logs the password,
   because redaction is foundational, but its exit codes are only 0 or 1.

### Incremental Delivery

1. Foundation + US1 → first copy works (MVP).
2. + US2 → exact exit codes, retries, summary (V5–V8).
3. + US4 → credential guarantee proven by tests (V12).
4. + US3 → re-run behaviour pinned by tests (V2–V4).
5. Polish → pinned versions, azcopy checks, full V1–V12 run.

---

## Notes

- [P] means different files with no dependency on incomplete tasks.
- Never use a real certificate, password, client ID or tenant ID in tests, docs or manifests.
  Use the fake values given in the tasks.
- Commit after each phase's pytest checkpoint.

---

## Phase 8: Simplification (amendment 2026-12-20)

**Goal**: Replace the seven-module wrapper with one file, now that the volume is known to hold
no symbolic links and azcopy's own retries are judged enough. See the plan's amendment.

- [x] T100 Amend spec.md: FR-006, FR-010, FR-011, FR-013 and FR-018, edge cases, assumptions
- [x] T101 Rewrite contracts/cli-contract.md (exit codes 0–3, fewer events), environment.md
  (drop `MAX_RETRIES`, `RETRY_BACKOFF_SECONDS` and `LOG_LEVEL`) and azcopy-invocation.md
- [x] T102 Rewrite data-model.md; add amendment notes to plan.md, research.md and quickstart.md
- [x] T103 Implement src/blob_upload/upload.py and point src/blob_upload/__main__.py at it
- [x] T104 Delete main.py, config.py, command.py, runner.py, scan.py, redact.py and
  logging_setup.py, and their tests
- [x] T105 Write tests/unit/test_upload.py: config, command, parsing, exit codes, password
  masking
- [x] T106 Update deploy/k8s/configmap.yaml (remove dropped settings) and deploy/k8s/job.yaml
  (`backoffLimit: 2`)
- [x] T107 Update README.md
