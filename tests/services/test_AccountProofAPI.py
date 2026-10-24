# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.qrlnode import QRLNode
from qsc.core.state_commitment import verify_account_proof
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService
from tests.misc.helper import set_qrl_dir


class TestAccountProofAPI(TestCase):
    def test_inclusion_and_non_inclusion_proofs(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))

                qrlnode = QRLNode(mining_address=b'')
                qrlnode.set_chain_manager(chain_manager)
                service = PublicAPIService(qrlnode)

                transfer = TransferTransaction.from_pbdata(genesis.transactions[1])
                address = transfer.addr_from
                response = service.GetAccountProof(qsc_pb2.GetAccountProofReq(address=address),
                                                   context=None)
                self.assertTrue(response.found)
                self.assertEqual(genesis.headerhash, response.header_hash)
                self.assertEqual(0, response.block_number)
                self.assertEqual(genesis.blockheader.state_root, response.state_root)
                self.assertTrue(verify_account_proof(address, response.value,
                                                     list(response.siblings), response.state_root))

                missing = b'\x33' * 64
                response = service.GetAccountProof(qsc_pb2.GetAccountProofReq(address=missing),
                                                   context=None)
                self.assertFalse(response.found)
                self.assertTrue(verify_account_proof(missing, None,
                                                     list(response.siblings), response.state_root))
        finally:
            GenesisBlock.instance = None
