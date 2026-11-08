# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
from unittest import TestCase
from unittest.mock import Mock

from qsc.generated import qsc_pb2
from qsc.proxy.app import create_app


class TestProxyApp(TestCase):
    def _client(self):
        clients = Mock()
        clients.public_stub.GetHeight.return_value = qsc_pb2.GetHeightResp(height=9)
        payments = Mock()
        app = create_app(clients, payments)
        app.testing = True
        return app.test_client(), clients

    def test_rest_route_proxies_public_api(self):
        test_client, clients = self._client()
        response = test_client.get('/api/GetHeight')
        self.assertEqual(200, response.status_code)
        self.assertEqual('9', response.get_json()['height'])
        clients.public_stub.GetHeight.assert_called_once()

    def test_json_rpc_route_uses_registered_methods(self):
        test_client, _ = self._client()
        response = test_client.post('/json_rpc', json={
            'jsonrpc': '2.0', 'method': 'getheight', 'id': 1})
        self.assertEqual(200, response.status_code)
        self.assertEqual(9, json.loads(response.data)['result']['height'])
