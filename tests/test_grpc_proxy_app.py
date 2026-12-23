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

    def test_rest_route_decodes_bytes_query_args(self):
        clients = Mock()
        clients.public_stub.GetBlock.return_value = qsc_pb2.GetBlockResp()
        clients.public_stub.GetAddressState.return_value = qsc_pb2.GetAddressStateResp()
        app = create_app(clients, Mock())
        app.testing = True
        client = app.test_client()
        header_hash = 'ab' * 32
        response = client.get('/api/GetBlock?header_hash=' + header_hash)
        self.assertEqual(200, response.status_code)
        request = clients.public_stub.GetBlock.call_args[0][0]
        self.assertEqual(bytes.fromhex(header_hash), bytes(request.header_hash))

        address = 'Q' + 'cd' * 32
        response = client.get('/api/GetAddressState?address=' + address)
        self.assertEqual(200, response.status_code)
        request = clients.public_stub.GetAddressState.call_args[0][0]
        self.assertEqual(bytes.fromhex('cd' * 32), bytes(request.address))

    def test_rest_route_rejects_bad_bytes_and_bool_values(self):
        clients = Mock()
        app = create_app(clients, Mock())
        app.testing = True
        client = app.test_client()
        self.assertEqual(400, client.get('/api/GetBlock?header_hash=zz').status_code)
        self.assertEqual(400, client.get('/api/GetBlock?unknown=1').status_code)
        self.assertEqual(400, client.get('/api/GetLatestData?filter=99').status_code)

    def test_json_rpc_route_uses_registered_methods(self):
        test_client, _ = self._client()
        response = test_client.post('/json_rpc', json={
            'jsonrpc': '2.0', 'method': 'getheight', 'id': 1})
        self.assertEqual(200, response.status_code)
        self.assertEqual(9, json.loads(response.data)['result']['height'])
