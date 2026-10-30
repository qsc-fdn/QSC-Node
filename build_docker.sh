#!/bin/sh
set -eu

IMAGE_NAME="${IMAGE_NAME:-qsc-node}"
IMAGE_TAG="${IMAGE_TAG:-latest}"

docker build -t "${IMAGE_NAME}:${IMAGE_TAG}" .
