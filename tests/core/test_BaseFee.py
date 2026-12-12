# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.txs.CoinBase import CoinBase
from tests.misc.helper import get_alice_xmss, set_qrl_dir


class TestBaseFee(TestCase):
    def test_next_base_fee_adjustment(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                chain_manager = ChainManager(State())
                chain_manager.get_block_size_limit = Mock(return_value=1000)
                parent = Mock()
                parent.blockheader.base_fee = 0
                parent.size = 600
                self.assertEqual(1, chain_manager.next_base_fee(parent))

                parent.blockheader.base_fee = 100
                self.assertEqual(102, chain_manager.next_base_fee(parent))

                parent.size = 400
                self.assertEqual(98, chain_manager.next_base_fee(parent))

                parent.size = 500
                self.assertEqual(100, chain_manager.next_base_fee(parent))
        finally:
            GenesisBlock.instance = None

    def test_transaction_meets_base_fee(self):
        block = Mock()
        block.blockheader.base_fee = 10
        tx = Mock()
        tx.size = 100
        tx.fee = 999
        self.assertFalse(ChainManager.transaction_meets_base_fee(block, tx))
        tx.fee = 1000
        self.assertTrue(ChainManager.transaction_meets_base_fee(block, tx))
        self.assertTrue(ChainManager.transaction_meets_base_fee(block, CoinBase()))

    def test_block_base_fee_is_validated(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)

                wrong = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                     [], alice.address, None, None, base_fee=1)
                wrong.set_state_root(config.dev, chain_manager.compute_block_state_root(wrong))
                self.assertFalse(chain_manager.add_block(wrong, check_admission=False))
                self.assertEqual(0, chain_manager.height)

                correct = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                       [], alice.address, None, None, base_fee=0)
                correct.set_state_root(config.dev, chain_manager.compute_block_state_root(correct))
                self.assertTrue(chain_manager.add_block(correct, check_admission=False))
                self.assertEqual(1, chain_manager.height)
        finally:
            GenesisBlock.instance = None
