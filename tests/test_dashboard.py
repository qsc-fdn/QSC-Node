# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import re
import tempfile
from unittest import TestCase
from unittest.mock import Mock

from qsc.dashboard import create_app
from qsc.generated import qsc_pb2


class TestDashboard(TestCase):
    def _stub(self):
        stub = Mock()
        info = qsc_pb2.NodeInfo(
            version='test', network_id='qsc-testnet',
            state=qsc_pb2.NodeInfo.SYNCED, block_height=12,
            finalized_height=10, num_connections=2, num_known_peers=3,
            uptime=60, base_fee=1)
        stub.GetNodeState.return_value = qsc_pb2.GetNodeStateResp(info=info)
        stats = qsc_pb2.GetStatsResp(
            block_last_reward=40000000000000000, coins_total_supply=40000000000000000,
            coins_emitted=0, block_time_mean=60, block_time_sd=1, epoch=0)
        stats.block_timeseries.add(number=10, difficulty='100', hash_power=12.5,
                                   time_movavg=60)
        stats.block_timeseries.add(number=11, difficulty='110', hash_power=13.5,
                                   time_movavg=61)
        stub.GetStats.return_value = stats
        stub.GetChainStats.return_value = qsc_pb2.GetChainStatsResp(
            state_size_mb='1.5', state_size_gb='0.0')
        stub.GetFinalityCertificate.return_value = qsc_pb2.GetFinalityCertificateResp(
            finalized_height=10)
        return stub

    def test_wallet_creation_requires_csrf_and_writes_wallet(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(self._stub(), wallet_dir=directory, allow_wallet_create=True)
            app.testing = True
            client = app.test_client()
            page = client.get('/wallet')
            token = re.search(rb'name="csrf" value="([^"]+)"', page.data).group(1).decode()
            forbidden = client.post('/wallet/create', data={
                'csrf': 'wrong', 'scheme': 'ml_dsa_44', 'passphrase': ''})
            self.assertEqual(403, forbidden.status_code)
            created = client.post('/wallet/create', data={
                'csrf': token, 'scheme': 'ml_dsa_44', 'passphrase': ''}, follow_redirects=True)
            self.assertEqual(200, created.status_code)
            self.assertIn(b'Wallet created', created.data)
            self.assertTrue((__import__('pathlib').Path(directory) / 'wallet.json').exists())


    def test_tps_uses_recent_block_transactions(self):
        stub = self._stub()
        latest = qsc_pb2.GetLatestDataResp()
        for index, count in enumerate((11, 21, 31)):
            block = latest.blockheaders.add()
            block.header.block_number = index + 1
            block.header.timestamp_seconds = 1000 + index * 10
            block.transaction_count.count[0] = count
        stub.GetLatestData.return_value = latest
        app = create_app(stub, refresh_seconds=3)
        app.testing = True
        data = app.test_client().get('/api/stats').get_json()
        self.assertEqual('3.00', data['tps'])  # 60 user txs over 20 seconds
        self.assertEqual('3.00', data['tps_last'])
        self.assertTrue(data['tps_points'])

    def test_page_and_json(self):
        app = create_app(self._stub(), refresh_seconds=3)
        app.testing = True
        client = app.test_client()
        page = client.get('/')
        self.assertEqual(200, page.status_code)
        self.assertIn(b'QSC node', page.data)
        self.assertIn(b'12', page.data)
        api = client.get('/api/stats')
        self.assertEqual(200, api.status_code)
        self.assertEqual(12, api.get_json()['height'])
        self.assertTrue(api.get_json()['hash_points'])
