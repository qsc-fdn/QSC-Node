# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.qrlnode import QRLNode
from tests.misc.helper import get_alice_xmss, get_bob_xmss, set_qrl_dir


class TestFinality(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def test_signed_checkpoint_finalizes_height(self):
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
                block.set_state_root(config.dev, chain_manager.compute_block_state_root(block))
                self.assertTrue(chain_manager.add_block(block, check_admission=False))

                config.user.manifest_checkpoints = [
                    {'height': 1, 'hash': block.headerhash.hex()}]
                self.assertEqual(1, chain_manager.finalized_height())
                self.assertTrue(chain_manager.is_finalized(1))

                conflict = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                        [], get_bob_xmss(4).address, None, None)
                self.assertFalse(chain_manager.add_block(conflict))

                qrlnode = QRLNode(mining_address=b'')
                qrlnode.set_chain_manager(chain_manager)
                self.assertEqual(1, qrlnode.get_node_info().finalized_height)
        finally:
            GenesisBlock.instance = None
