# syntax=docker/dockerfile:1
#
# blob-upload: syncs a mounted volume into an Azure Blob container with azcopy.
# The image contains no credentials. The certificate and its password are supplied at runtime
# from a Kubernetes Secret (Constitution Principle I).
#
# Build:
#   docker build -t blob-upload .
# To move to another azcopy release, pass both args (values from the GitHub release page):
#   docker build --build-arg AZCOPY_VERSION=10.x.y --build-arg AZCOPY_SHA256=<sha256> -t blob-upload .

# python:3.12-slim, pinned by multi-arch index digest (resolved 2026-12-20).
ARG PYTHON_IMAGE=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# --- Stage 1: download and verify azcopy -------------------------------------
FROM ${PYTHON_IMAGE} AS azcopy-download
# azcopy v10.34.2 (released 2026-11-14); SHA-256 of azcopy_linux_amd64_10.34.2.tar.gz.
ARG AZCOPY_VERSION=10.34.2
ARG AZCOPY_SHA256=36c875841adf5122fced85a1e6d2cf7ba6ea9a44897226bd4121609b57dd16b9
RUN test -n "${AZCOPY_VERSION}" && test -n "${AZCOPY_SHA256}" \
    || { echo "AZCOPY_VERSION and AZCOPY_SHA256 build args are required" >&2; exit 1; }
# python:slim has no curl/wget; use the interpreter that is already there.
RUN python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/azcopy.tar.gz')" \
        "https://github.com/Azure/azure-storage-azcopy/releases/download/v${AZCOPY_VERSION}/azcopy_linux_amd64_${AZCOPY_VERSION}.tar.gz" \
 && echo "${AZCOPY_SHA256}  /tmp/azcopy.tar.gz" | sha256sum -c - \
 && mkdir /tmp/azcopy \
 && tar -xzf /tmp/azcopy.tar.gz -C /tmp/azcopy --strip-components=1 \
 && install -m 0755 /tmp/azcopy/azcopy /usr/local/bin/azcopy \
 && /usr/local/bin/azcopy --version

# --- Stage 2: runtime ----------------------------------------------------------
FROM ${PYTHON_IMAGE}

ENV PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

COPY --from=azcopy-download /usr/local/bin/azcopy /usr/local/bin/azcopy
COPY src/ /app/src/

# HOME, AZCOPY_LOG_LOCATION and AZCOPY_JOB_PLAN_LOCATION are set in the Job manifest
# (all /tmp, an emptyDir), because the root filesystem is read-only there.
USER 10001:10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "blob_upload"]
