# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from tests.misc.helper import get_alice_xmss, set_qrl_dir


class TestStateRoot(TestCase):
    def test_genesis_state_root_matches_header(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                self.assertEqual(genesis.blockheader.state_root, chain_manager._state_tree.root)
                self.assertEqual(genesis.blockheader.state_root, state._db.get_raw(b'state_root'))
        finally:
            GenesisBlock.instance = None

    def test_block_state_root_is_validated(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)

                block = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                     [], alice.address, None, None)

                block.set_state_root(config.dev, bytes(32))
                self.assertFalse(chain_manager.add_block(block))
                self.assertEqual(0, chain_manager.height)

                root = chain_manager.compute_block_state_root(block)
                self.assertIsNotNone(root)
                block.set_state_root(config.dev, root)
                self.assertTrue(chain_manager.add_block(block))
                self.assertEqual(1, chain_manager.height)
                self.assertEqual(root, chain_manager._state_tree.root)
                self.assertEqual(root, state._db.get_raw(b'state_root'))
        finally:
            GenesisBlock.instance = None
