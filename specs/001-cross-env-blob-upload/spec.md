# Feature Specification: Cross-Environment Blob Upload Job

**Feature Branch**: `001-cross-env-blob-upload`

**Created**: 2026-12-20

**Status**: Draft

**Input**: User description: "A containerized job that copies all files, including nested folders, from a mounted volume into a blob container in a storage account that belongs to a different environment. It authenticates as a technical account using a certificate. It must skip unchanged files on re-runs, report success or failure clearly, and never log credentials. Done means every file appears in the container with the same relative path."

## Clarifications

### Session 2026-12-20

- Q: On a re-run, how should the job decide that a file is "unchanged" and can be skipped? → A: Skip unless the source file was modified more recently than the copy in the container, or the sizes differ (Option B). *Amended during planning: the size comparison was dropped to match `azcopy sync`; see FR-008.*
- Q: Roughly how much data will a typical run need to copy, in number of files and total size? → A: About 10 files, under 20 MB in total.
- Q: Is the technical account registered in the same identity directory (tenant) as the environment where the job runs, or in the target environment's directory? → A: Same directory: both environments share one tenant, and only the storage account differs.

### Session 2026-12-20 (simplification)

- Q: Can the source volume contain symbolic links? → A: No, never. The job therefore no longer looks for links or reports them (FR-018 amended).
- Q: Should the job keep its own retry loop and error classification on top of azcopy? → A: No. azcopy's built-in per-request retries are enough, and a failed run is simply re-run, which is safe because unchanged files are skipped (FR-010 and FR-011 amended).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Copy the full volume tree to the target container (Priority: P1)

A platform operator runs the job against a volume holding files in nested folders. The job signs
in to the other environment's storage account as the technical account, using a certificate
provided at runtime. It copies every file into the configured blob container, keeping each
file's relative path. Afterwards the operator can find every source file in the container under
the same relative path.

**Why this priority**: This is the core outcome. Without a complete, path-preserving copy the
feature delivers no value.

**Independent Test**: Prepare a volume with a known tree (top-level files, files in nested
folders several levels deep, an empty file). Run the job against an empty target container.
Compare the list of relative paths and file sizes in the source with the container.

**Acceptance Scenarios**:

1. **Given** a volume containing `a.txt`, `reports/2026/q1.csv` and `reports/2026/q2/detail.json`,
   **When** the job runs against an empty container, **Then** the container holds exactly those
   three objects at `a.txt`, `reports/2026/q1.csv` and `reports/2026/q2/detail.json`, and each
   object's content is byte-for-byte identical to its source file.
2. **Given** a valid certificate for the technical account is provided at runtime, **When** the
   job runs, **Then** it signs in to the target storage account in the other environment without
   any interactive prompt and completes the copy.
3. **Given** a target path prefix is configured, **When** the job runs, **Then** every object is
   stored under that prefix followed by its relative path.

---

### User Story 2 - Clear success or failure result (Priority: P1)

The operator, or the scheduler running the job, needs to know without ambiguity whether the run
succeeded. The job ends with a summary of files found, uploaded, skipped and failed. It finishes
with a success status only when every file is present in the container, and with a failure
status otherwise.

**Why this priority**: Schedulers and operators make retry and alerting decisions from this
result. A silent partial copy would break the "done" definition without anyone knowing.

**Independent Test**: Run once with valid settings and check for a success status and a summary
with zero failures. Run again with an invalid certificate, a missing setting, and an unreachable
or nonexistent container. Each run must end with a failure status and a message naming the
cause.

**Acceptance Scenarios**:

1. **Given** all files were copied or skipped as unchanged, **When** the job ends, **Then** it
   reports success and a summary with counts of found, uploaded, skipped and failed (0) files.
2. **Given** one or more files could not be copied, **When** the job ends, **Then** it reports
   failure, lists the path and reason for each failed file that azcopy reports, and ends with a
   failure status.
3. **Given** a required setting is missing, or the certificate is rejected, **When** the job
   starts, **Then** it stops before copying anything, reports which setting or step failed, and
   ends with a failure status.

---

### User Story 3 - Skip unchanged files on re-runs (Priority: P2)

The operator re-runs the job, either on a schedule or after a failure. Files already in the
container and unchanged since the last copy are skipped. New and changed files are uploaded.

**Why this priority**: This keeps re-runs fast and cheap and makes retrying a failed run safe.
The first full copy is still useful without it, so it ranks below the core copy and reporting.

**Independent Test**: Run the job to completion. Re-run it without changing anything and check
that every file is reported as skipped. Then modify one file, add one new file, and re-run.
Exactly those two files must be uploaded.

**Acceptance Scenarios**:

1. **Given** a previous run copied every file and nothing has changed, **When** the job runs
   again, **Then** no file is uploaded, all are reported as skipped, and the job reports success.
2. **Given** one file's content changed and one new file was added since the last run, **When**
   the job runs again, **Then** exactly those two files are uploaded, the rest are skipped, and
   the changed file's object in the container matches the new content.
3. **Given** a previous run failed partway, **When** the job is re-run, **Then** files copied
   earlier are skipped and only the remaining files are uploaded.

---

### User Story 4 - Credentials never appear in output (Priority: P1)

A security reviewer inspects all output the job produces, in successful runs and in every
failure mode. No certificate content, private key, password or access token appears anywhere.

**Why this priority**: The job holds a credential for another environment. Leaking it through
logs would expose that environment, so this cannot be traded off against anything else.

**Independent Test**: Run the job with a test certificate and password whose values are
distinctive strings, at the most verbose logging level. Cover success, a bad password, a
rejected certificate and a network failure. Search all captured output for those values and
any part of them; there must be no matches.

**Acceptance Scenarios**:

1. **Given** the most verbose log level is enabled, **When** the job runs successfully, **Then**
   no output contains the certificate, key, password or any token.
2. **Given** authentication fails, **When** the job reports the error, **Then** the message says
   that authentication failed and for which account or tenant identifier, without any secret
   value.

---

### Edge Cases

- **Empty volume**: The job reports success, with 0 files found, and uploads nothing.
- **Empty folders**: The job does not create objects for empty folders, since blob containers
  only hold files. This does not count as a failure.
- **Zero-byte files**: The job copies them as zero-length objects at the same relative path.
- **Special characters**: The job keeps spaces, Unicode and other characters in file and folder
  names unchanged in the object name.
- **Larger than expected volumes**: The typical volume is about 10 files and under 20 MB. If a
  run finds much more (for example, hundreds of files or files of hundreds of MB), it still
  copies them correctly. Only the time targets stop applying.
- **File changes during the run**: If a file changes or is deleted while the job runs, that file
  is reported as failed or skipped with a reason. It does not cause a silent mismatch.
- **Unreadable files**: A file the job lacks permission to read is reported by azcopy as failed
  and makes the run fail. The remaining files are still attempted.
- **Symbolic links**: Out of scope: the source volume never contains them (clarified
  2026-12-20). azcopy does not follow links when syncing to Blob storage, and the job does not
  look for or report them.
- **Filesystem housekeeping folder**: Many volumes have a `lost+found` folder at their root that
  only an administrator can open. The job's file count silently leaves out folders it cannot
  read, so this folder is not counted as found.
- **Objects with no source file**: Objects already in the container that have no matching
  source file are left untouched.
- **Network interruptions**: azcopy retries each failed request a limited number of times.
  Errors that persist make the run fail. Re-running is safe, because files copied earlier are
  skipped; the Kubernetes Job re-runs a failed pod a limited number of times.
- **Expired certificate or missing permission**: If the certificate has expired, or the
  technical account lacks permission on the container, the job fails at sign-in or on the first
  write with a clear message, before attempting the remaining files.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The job MUST copy every regular file under the configured source directory,
  recursively through all nested folders, into the configured target container.
- **FR-002**: Each object's name MUST equal the file's path relative to the source directory,
  using `/` as the separator, optionally preceded by a configured prefix.
- **FR-003**: Each uploaded object's content MUST be byte-for-byte identical to the source file.
- **FR-004**: The job MUST sign in to the target storage account as the configured technical
  account, using a certificate (and its password, if it has one) supplied at runtime. It MUST
  NOT prompt interactively.
- **FR-005**: The job MUST support a target storage account in a different environment from the
  one it runs in. Both environments share one identity directory (tenant), and the technical
  account is registered there. Target account, container, tenant identifier, and technical
  account identifier are all settings.
- **FR-006**: All settings (source path, target account, container, optional prefix,
  identity, certificate location, password source, azcopy time limit) MUST come from
  environment variables provided at runtime.
- **FR-007**: Before copying, the job MUST check that all required settings are present and
  valid. If any is missing or invalid, it MUST stop and name the problem setting, without
  showing secret values.
- **FR-008**: A file MUST be considered unchanged, and be skipped, when an object with the same
  name already exists in the container and the source file's last-modified time is not later
  than the object's last-modified time. Otherwise the file MUST be uploaded, replacing any
  existing object. Sizes are not compared. Skip decisions MUST NOT require reading file
  contents.
- **FR-009**: The job MUST NOT delete or modify objects in the container that have no matching
  source file.
- **FR-010**: Transient failures MUST be retried a bounded number of times before a file is
  marked as failed. azcopy's built-in per-request retries meet this; the job adds no retry loop
  of its own. *(Amended 2026-12-20.)*
- **FR-011**: One failed file MUST NOT stop the remaining files from being attempted. Failures
  that affect every file (authentication, missing container, missing permission) MUST end the
  run with a failure status. *(Amended 2026-12-20.)*
- **FR-012**: The job MUST end with a success status only if every regular file was uploaded
  or skipped as unchanged. In every other case it MUST end with a failure status.
- **FR-013**: At the end of each run, the job MUST output a summary with counts of files
  found, uploaded, skipped and failed, plus the total bytes uploaded and the duration. For each
  failed file that azcopy reports, it MUST list the path and reason.
- **FR-014**: All output MUST be structured, machine-readable log records, each carrying a
  timestamp, level and message.
- **FR-015**: No output, at any log level and in any error path, MUST contain certificate
  content, private key material, passwords, access tokens, or any secret-bearing argument.
- **FR-016**: The job MUST only read from the source volume. It MUST NOT create, change or
  delete anything there.
- **FR-017**: The job MUST be packaged as a container image that holds no credentials, and
  MUST run as a one-shot job that exits when done.
- **FR-018**: The job MUST NOT follow symbolic links. The source volume holds none, so the job
  does not look for or report them. *(Amended 2026-12-20: "report them as skipped" removed.)*

### Key Entities

- **Source File**: A regular file on the mounted volume. Attributes: relative path, size (for
  reporting), last-modified time.
- **Target Object**: A file stored in the blob container. Attributes: name (prefix plus relative
  path), size, last-modified time.
- **Technical Account**: The non-human identity that the job signs in as. It is registered in the
  identity directory (tenant) shared by both environments. It is identified by non-secret identifiers and proven with a certificate.
- **Run Summary**: The outcome of one run: counts of files found, uploaded, skipped and failed,
  bytes uploaded, duration, the list of failures, and the overall success or failure status.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: After a successful run, 100% of the source volume's regular files are in the
  container at the same relative path, with identical content. This is confirmed by comparing
  paths and checksums between source and container.
- **SC-002**: For the expected volume (about 10 files, under 20 MB in total), a first full copy
  finishes within 2 minutes of the job starting. A re-run with no source changes uploads 0
  files and finishes within 1 minute.
- **SC-003**: In 100% of tested failure scenarios (bad certificate, wrong password, missing
  setting, missing container, missing permission, unreadable file, network failure), the job
  ends with a failure status and a message naming the cause. For failures reported by azcopy,
  the message is azcopy's own error text.
- **SC-004**: A search of all captured output across every tested scenario finds 0 occurrences
  of the test certificate, password or token values.
- **SC-005**: An operator can tell from the final summary alone whether the run succeeded and
  which files, if any, need attention, without reading earlier log lines.
- **SC-006**: Re-running after a partial failure finishes the copy without re-uploading files
  that were already copied successfully.

## Assumptions

- **Change detection**: "Unchanged" means the source file's last-modified time is no later
  than the container copy's (FR-008, clarified 2026-12-20, amended during planning to drop the
  size comparison). This assumes that whatever writes to the source volume updates file
  modification times normally, so any change in content or size also gives a newer timestamp.
  A file changed without its timestamp moving forward would be skipped; this is an accepted
  trade-off for fast re-runs.
- **Copy direction**: The copy is additive and one-way. Files removed from the source are not
  removed from the container (FR-009). Mirroring with deletes is out of scope.
- **Infrastructure**: The certificate, its password, the target container, and the technical
  account's write permission on it are created and managed outside this feature, by the
  platform or security team.
- **Scale**: A typical run copies about 10 files, under 20 MB in total (clarified
  2026-12-20). The job does not need parallel uploads, resumable transfers of very large
  files, or throughput tuning.
- **Network**: The job's runtime environment has network access to the other environment's
  storage endpoint.
- **Volume contents**: The source volume is mounted read-only, is not being actively written
  during a run, and contains no symbolic links. Edge cases cover changes that happen anyway.
- **Scheduling**: How often the job runs is decided by whoever deploys it (manual, scheduled, or
  pipeline-triggered). This feature only defines a single run.
- **Out of scope**: Download, two-way sync, encryption beyond what the storage service provides,
  and alerting integrations.
