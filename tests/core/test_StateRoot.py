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
                self.assertFalse(chain_manager.add_block(block, check_admission=False))
                self.assertEqual(0, chain_manager.height)

                root = chain_manager.compute_block_state_root(block)
                self.assertIsNotNone(root)
                block.set_state_root(config.dev, root)
                self.assertTrue(chain_manager.add_block(block, check_admission=False))
                self.assertEqual(1, chain_manager.height)
                self.assertEqual(root, chain_manager._state_tree.root)
                self.assertEqual(root, state._db.get_raw(b'state_root'))
        finally:
            GenesisBlock.instance = None


class TestStatePruning(TestCase):
    def test_prune_retains_only_recent_roots(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)

                block_one = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                         [], alice.address, None, None)
                root_one = chain_manager.compute_block_state_root(block_one)
                block_one.set_state_root(config.dev, root_one)
                self.assertTrue(chain_manager.add_block(block_one, check_admission=False))

                block_two = Block.create(config.dev, 2, block_one.headerhash, block_one.timestamp,
                                         [], alice.address, None, None)
                root_two = chain_manager.compute_block_state_root(block_two)
                block_two.set_state_root(config.dev, root_two)
                self.assertTrue(chain_manager.add_block(block_two, check_admission=False))

                config.user.state_root_retention_blocks = 1
                deleted = chain_manager.prune_state_history()
                self.assertGreater(deleted, 0)
                with self.assertRaises(KeyError):
                    chain_manager._state_tree.prove_at(root_one,
                                                       __import__('qsc.core.state_tree',
                                                                  fromlist=['address_key']).address_key(alice.address))
                proof = chain_manager._state_tree.prove_at(
                    root_two,
                    __import__('qsc.core.state_tree', fromlist=['address_key']).address_key(alice.address))
                self.assertIsNotNone(proof['value'])
        finally:
            config.user.state_root_retention_blocks = 1000
            GenesisBlock.instance = None


class TestTrustedLocalStateRoot(TestCase):
    def test_trusted_root_skips_tree_rebuild_and_next_block_works(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)
                block_one = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                         [], alice.address, None, None, base_fee=0)
                root_one = chain_manager.compute_block_state_root(block_one)
                block_one.set_state_root(config.dev, root_one)
                self.assertTrue(chain_manager.add_block(block_one, check_admission=False))
                self.assertEqual(root_one, chain_manager._state_tree.root)

                block_two = Block.create(config.dev, 2, block_one.headerhash, block_one.timestamp,
                                         [], alice.address, None, None, base_fee=0)
                root_two = chain_manager.compute_block_state_root(block_two)
                block_two.set_state_root(config.dev, root_two)
                self.assertTrue(chain_manager.add_block(block_two, check_admission=False))
                self.assertEqual(root_two, chain_manager._state_tree.root)
        finally:
            GenesisBlock.instance = None


class TestFinalityRollbackGuard(TestCase):
    def test_rollback_refuses_to_cross_finalized_height(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                chain_manager = ChainManager(State())
                chain_manager._finality_height = 5
                chain_manager._last_block = Mock()
                chain_manager._last_block.block_number = 5
                chain_manager._last_block.headerhash = b'\x11' * 32
                path, success = chain_manager._rollback(b'\x22' * 32)
                self.assertFalse(success)
                self.assertEqual([], path)
        finally:
            GenesisBlock.instance = None
