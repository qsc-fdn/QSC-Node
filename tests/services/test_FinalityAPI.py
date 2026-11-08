# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core.qrlnode import QRLNode
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService


class TestFinalityAPI(TestCase):
    def _service(self, finalized, height=0):
        block = Mock()
        block.block_number = height
        block.headerhash = b'\x11' * 32
        block.blockheader.state_root = b'\x22' * 32
        chain_manager = Mock()
        chain_manager.finalized_height.return_value = finalized
        chain_manager.get_block_by_number.return_value = block
        node = QRLNode(mining_address=b'')
        node.set_chain_manager(chain_manager)
        return PublicAPIService(node), chain_manager

    def test_returns_latest_certificate(self):
        service, chain_manager = self._service(7, 7)
        response = service.GetFinalityCertificate(qsc_pb2.GetFinalityCertificateReq(), None)
        self.assertEqual(7, response.finalized_height)
        self.assertEqual(7, response.block_number)
        self.assertEqual(b'\x11' * 32, response.header_hash)
        self.assertEqual(b'\x22' * 32, response.state_root)
        chain_manager.get_block_by_number.assert_called_with(7)

    def test_returns_requested_historical_certificate(self):
        service, _ = self._service(7, 4)
        response = service.GetFinalityCertificate(
            qsc_pb2.GetFinalityCertificateReq(height=4), None)
        self.assertEqual(7, response.finalized_height)
        self.assertEqual(4, response.block_number)

    def test_empty_when_nothing_is_finalized(self):
        service, chain_manager = self._service(0)
        response = service.GetFinalityCertificate(qsc_pb2.GetFinalityCertificateReq(), None)
        self.assertEqual(0, response.finalized_height)
        chain_manager.get_block_by_number.assert_not_called()
