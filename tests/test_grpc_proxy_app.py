# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
import base64
import json
from unittest import TestCase
from unittest.mock import Mock

from qsc.generated import qsc_pb2
from qsc.proxy.app import _parse_bytes, create_app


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
        response = client.get('/api/GetBlock?header_hash=0x' + header_hash)
        self.assertEqual(200, response.status_code)
        request = clients.public_stub.GetBlock.call_args[0][0]
        self.assertEqual(bytes.fromhex(header_hash), bytes(request.header_hash))

        encoded_hash = base64.b64encode(bytes.fromhex(header_hash)).decode()
        response = client.get('/api/GetBlock?header_hash=' + encoded_hash)
        self.assertEqual(200, response.status_code)
        request = clients.public_stub.GetBlock.call_args[0][0]
        self.assertEqual(bytes.fromhex(header_hash), bytes(request.header_hash))

        address = 'Q' + 'cd' * 32
        response = client.get('/api/GetAddressState?address=' + address)
        self.assertEqual(200, response.status_code)
        request = clients.public_stub.GetAddressState.call_args[0][0]
        self.assertEqual(bytes.fromhex('cd' * 32), bytes(request.address))

    def test_parse_bytes_accepts_base64_and_marked_hex(self):
        self.assertEqual(b'A', _parse_bytes('QQ=='))
        self.assertEqual(base64.b64decode('deadbeef'), _parse_bytes('deadbeef'))
        self.assertEqual(b'\x00\x00\x00', _parse_bytes('AAAA'))
        self.assertEqual(base64.b64decode('+/8='), _parse_bytes('+/8='))
        self.assertEqual(b'\xde\xad\xbe\xef', _parse_bytes('0xdeadbeef'))
        self.assertEqual(b'\xde\xad\xbe\xef', _parse_bytes('Qdeadbeef'))
        self.assertEqual(b'\x01\x02\x03', _parse_bytes('0x010203'))
        with self.assertRaises(ValueError):
            _parse_bytes('010203')
        with self.assertRaises(ValueError):
            _parse_bytes('zz')
        with self.assertRaises(ValueError):
            _parse_bytes('0xzz')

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
