# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from tests.misc.helper import get_alice_xmss, get_bob_xmss, set_qrl_dir


def _mine(chain_manager, parent, miner):
    block = Block.create(config.dev, parent.block_number + 1, parent.headerhash,
                         parent.timestamp, [], miner.address, None, None)
    block.set_state_root(config.dev, chain_manager.compute_block_state_root(block))
    return block


class TestForkRollback(TestCase):
    def test_rollback_drops_unfinalized_tip_and_accepts_the_other_fork(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                chain = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain.load(genesis))
                alice = get_alice_xmss(4)
                bob = get_bob_xmss(4)

                first = _mine(chain, genesis, alice)
                self.assertTrue(chain.add_block(first, check_admission=False))

                # Built on the common parent, the way a peer on another fork
                # would build it.
                theirs = _mine(chain, first, bob)

                ours = _mine(chain, first, alice)
                self.assertTrue(chain.add_block(ours, check_admission=False))
                self.assertEqual(2, chain.height)

                # Applying the competing block fails while our own tip is in
                # place: the state already reflects our block.
                self.assertFalse(chain.add_block(theirs, check_admission=False))

                removed, ok = chain.rollback_to_block(first.headerhash)
                self.assertTrue(ok)
                self.assertEqual([ours.headerhash], removed)
                self.assertEqual(1, chain.height)

                # With the losing tip gone the competing block extends the
                # chain and is accepted.
                self.assertTrue(chain.add_block(theirs, check_admission=False))
                self.assertEqual(theirs.headerhash, chain.last_block.headerhash)
        finally:
            GenesisBlock.instance = None

    def test_rollback_refuses_to_cross_the_finalized_height(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                chain = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain.load(genesis))
                alice = get_alice_xmss(4)

                first = _mine(chain, genesis, alice)
                self.assertTrue(chain.add_block(first, check_admission=False))
                chain.set_finalized(1, first.headerhash)

                removed, ok = chain.rollback_to_block(genesis.headerhash)
                self.assertFalse(ok)
                self.assertEqual([], removed)
                self.assertEqual(1, chain.height)
        finally:
            GenesisBlock.instance = None
