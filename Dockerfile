FROM python:3.12-slim-bookworm AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    SETUPTOOLS_SCM_PRETEND_VERSION=1.0.0 \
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
      libboost-dev \
      libhwloc-dev \
      libleveldb-dev \
      libsnappy-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /build

RUN pip install --upgrade pip setuptools wheel cython setuptools_scm

COPY requirements.txt requirements.lock ./
RUN pip download --no-deps --no-binary=:all: pyqrllib==1.3.2 -d /tmp/pyqrllib \
 && cd /tmp/pyqrllib \
 && tar -xzf pyqrllib-1.3.2.tar.gz \
 && sed -i "s/'-j2'/'-j1'/" pyqrllib-1.3.2/setup.py \
 && pip install ./pyqrllib-1.3.2
RUN pip install -r requirements.lock

COPY . .
RUN pip install ./src/qsc/crypto/xmssmt \
 && pip install --no-deps .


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
      libhwloc15 \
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
COPY docker/config.yml /data/config.yml
RUN pip install --no-cache-dir --upgrade 'setuptools>=78.1.1' \
 && pip uninstall -y setuptools \
 && chown -R qsc:qsc /data

USER qsc
WORKDIR /data
VOLUME ["/data"]

EXPOSE 19001 19009 9101
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import grpc; from grpc_health.v1 import health_pb2, health_pb2_grpc; c=grpc.insecure_channel('127.0.0.1:19009'); r=health_pb2_grpc.HealthStub(c).Check(health_pb2.HealthCheckRequest(service='qsc.PublicAPI'), timeout=3); assert r.status == health_pb2.HealthCheckResponse.SERVING"

ENTRYPOINT ["qsc-entrypoint"]
CMD []
