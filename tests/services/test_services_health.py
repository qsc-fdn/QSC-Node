# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import socket
from unittest import TestCase
from unittest.mock import Mock, patch

import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc

from qsc.core import config
from qsc.services.services import start_services


class TestServicesHealth(TestCase):
    def _free_port(self):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_public_grpc_health_service_reports_serving(self):
        port = self._free_port()
        node = Mock()
        settings = {
            'public_api_enabled': True,
            'public_api_host': '127.0.0.1',
            'public_api_port': port,
            'admin_api_enabled': False,
            'mining_api_enabled': False,
            'debug_api_enabled': False,
        }
        with patch.multiple(config.user, **settings):
            servers = start_services(node)
            try:
                stub = health_pb2_grpc.HealthStub(
                    grpc.insecure_channel('127.0.0.1:%d' % port))
                for service in ('', 'qsc.PublicAPI', 'qsc.Base'):
                    response = stub.Check(health_pb2.HealthCheckRequest(service=service),
                                          timeout=3)
                    self.assertEqual(health_pb2.HealthCheckResponse.SERVING, response.status)
            finally:
                for server in servers:
                    server.stop(0)
