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

COPY requirements.txt .
RUN pip install -r requirements.txt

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
      libsnappy1 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 999 qsc \
 && useradd --system --uid 999 --gid 999 --home-dir /data --shell /usr/sbin/nologin qsc \
 && mkdir -p /data \
 && chown qsc:qsc /data

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY docker/entrypoint.sh /usr/local/bin/qsc-entrypoint
COPY docker/config.yml /data/config.yml

USER qsc
WORKDIR /data
VOLUME ["/data"]

EXPOSE 19001 19009 9101

ENTRYPOINT ["qsc-entrypoint"]
CMD []
