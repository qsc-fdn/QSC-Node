FROM python:3.12-slim-bookworm AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    SETUPTOOLS_SCM_PRETEND_VERSION=0.1.0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential \
      cmake \
      pkg-config \
      swig \
      libssl-dev \
      libffi-dev \
      libleveldb-dev \
      libsnappy-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /build

RUN pip install --upgrade pip setuptools wheel cython setuptools_scm

COPY requirements.txt requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY . .
RUN pip install --no-deps .

# Drop everything that is only needed to build, or that nothing here imports,
# *before* the runtime stage copies site-packages: deleting it later would still
# ship it in the layer that copied the tree.
#   pip, Cython, grpc_tools   build-only toolchain (~46 MB)
#   googleapiclient           110 MB of discovery documents; nothing in src/qsc
#                             imports it, google.auth or google.oauth2
#   tests                     23 MB, no runtime role
#   __pycache__               64 MB; the runtime image sets
#                             PYTHONDONTWRITEBYTECODE, so the first start would
#                             rebuild what it needs anyway
# setuptools is upgraded and removed here (CVE-2025-47273) because the runtime
# stage no longer carries pip to do it; the final image must not ship it.
RUN SP=/usr/local/lib/python3.12/site-packages \
 && pip install --no-cache-dir --upgrade 'setuptools>=78.1.1' \
 && pip uninstall -y setuptools \
 && rm -rf "$SP/pip" "$SP"/pip-*.dist-info \
           "$SP/Cython" "$SP"/Cython-*.dist-info "$SP/pyximport" "$SP"/cython*.py \
           "$SP/grpc_tools" "$SP"/grpcio_tools-*.dist-info \
           "$SP/googleapiclient" "$SP"/google_api_python_client-*.dist-info \
           "$SP/setuptools" "$SP"/setuptools-*.dist-info "$SP/pkg_resources" \
           "$SP/wheel" "$SP"/wheel-*.dist-info \
 && find "$SP" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + \
 && find "$SP" -type d -name __pycache__ -prune -exec rm -rf {} + \
 && find "$SP" -name '*.so' -exec strip --strip-unneeded {} +


FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    QSC_DIR=/data \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      libssl3 \
      libffi8 \
      libleveldb1d \
      libsnappy1v5 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 999 qsc \
 && useradd --system --uid 999 --gid 999 --home-dir /data --shell /usr/sbin/nologin qsc \
 && mkdir -p /data \
 && chown qsc:qsc /data

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY docker/entrypoint.sh /usr/local/bin/qsc-entrypoint
RUN chmod 0755 /usr/local/bin/qsc-entrypoint
COPY docker/config.yml /data/config.yml
# The runtime base image ships pip 25.0.1; the builder stage already removed
# its pip, but copying site-packages over the base does not delete base files.
# Drop pip entirely: the node never installs packages at runtime, and the
# stale pip is what Trivy flags (CVE-2025-8869 and friends).
RUN rm -rf /usr/local/lib/python3.12/site-packages/pip \
           /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
           /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12
RUN chown -R qsc:qsc /data

USER qsc
WORKDIR /data
VOLUME ["/data"]

EXPOSE 19001 19009 9101
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import grpc; from grpc_health.v1 import health_pb2, health_pb2_grpc; c=grpc.insecure_channel('127.0.0.1:19009'); r=health_pb2_grpc.HealthStub(c).Check(health_pb2.HealthCheckRequest(service='qsc.PublicAPI'), timeout=3); assert r.status == health_pb2.HealthCheckResponse.SERVING"

ENTRYPOINT ["qsc-entrypoint"]
CMD []
