# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import shutil
import subprocess
from unittest import TestCase, skipUnless

import grpc
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from qsc.generated import qsc_pb2, qsc_pb2_grpc

IMAGE = os.environ.get('QSC_TEST_IMAGE', 'qsc-node:production-test')


def _docker_available():
    if shutil.which('docker') is None:
        return False
    return subprocess.run(['docker', 'image', 'inspect', IMAGE],
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


@pytest.mark.integration
@skipUnless(_docker_available(), 'Docker image is not available: %s' % IMAGE)
class TestContainerNode(TestCase):
    def test_container_serves_health_and_height(self):
        container = DockerContainer(IMAGE)
        container.with_env('QSC_NETWORK', 'testnet')
        container.with_env('QSC_PEER_LIST', '')
        container.with_env('QSC_LOG_JSON', '1')
        container.with_exposed_ports(19009)
        container.waiting_for(LogMessageWaitStrategy(
            'grpc public service - started').with_startup_timeout(45))
        try:
            container.start()
            host = container.get_container_host_ip()
            port = container.get_exposed_port(19009)
            channel = grpc.insecure_channel('%s:%s' % (host, port))
            health = health_pb2_grpc.HealthStub(channel).Check(
                health_pb2.HealthCheckRequest(service='qsc.PublicAPI'), timeout=5)
            self.assertEqual(health_pb2.HealthCheckResponse.SERVING, health.status)
            height = qsc_pb2_grpc.PublicAPIStub(channel).GetHeight(
                qsc_pb2.GetHeightReq(), timeout=5).height
            self.assertGreaterEqual(height, 0)
        finally:
            container.stop()
