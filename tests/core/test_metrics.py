# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from qsc.core.ESyncState import ESyncState
from qsc.core.metrics import MetricsResource
from qsc.core.misc import ntp
from qsc.core.qrlnode import QRLNode


class TestMetrics(TestCase):
    def _node(self):
        node = QRLNode.__new__(QRLNode)
        node.start_time = ntp.getTime() - 42
        node._chain_manager = Mock()
        node._chain_manager.last_block.block_number = 123
        node._chain_manager.last_block.blockheader.base_fee = 7
        node._chain_manager.finalized_height.return_value = 100
        node._chain_manager.tx_pool.get_pending_transactions.return_value = [1, 2]
        node._p2pfactory = Mock()
        node._p2pfactory.num_connections = 5
        node.peer_manager = Mock()
        node.peer_manager.known_peer_addresses = {'a', 'b', 'c'}
        node._sync_state = SimpleNamespace(state=ESyncState.synced)
        node.finality_manager = Mock()
        node.finality_manager._equivocated = {'v1'}
        return node

    def test_metrics_values(self):
        text = self._node().get_metrics()
        self.assertIn('qsc_block_height 123', text)
        self.assertIn('qsc_finalized_height 100', text)
        self.assertIn('qsc_peer_count 5', text)
        self.assertIn('qsc_known_peers 3', text)
        self.assertIn('qsc_tx_pool 2', text)
        self.assertIn('qsc_base_fee_shor 7', text)
        self.assertIn('qsc_finality_equivocations 1', text)
        self.assertIn('qsc_sync_state{sync="synced"} 1', text)
        self.assertIn('qsc_synced 1', text)
        self.assertIn('qsc_uptime_seconds 42', text)

    def test_resource_renders_text(self):
        node = Mock()
        node.get_metrics.return_value = 'qsc_block_height 1'
        request = Mock()
        body = MetricsResource(node).render_GET(request)
        self.assertEqual(b'qsc_block_height 1\n', body)
        request.setHeader.assert_called_once()
