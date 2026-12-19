# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.BlockMetadata import BlockMetadata
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.checkpoints import CheckpointError, parse_checkpoint_records
from qsc.core.state_snapshot import export_snapshot
from tests.misc.helper import get_alice_key, set_qrl_dir


class TestCheckpointBootstrap(TestCase):
    def test_bootstrap_and_continue(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_key(4)

                block_one = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                         [], alice.address, None, None)
                root_one = chain_manager.compute_block_state_root(block_one)
                block_one.set_state_root(config.dev, root_one)
                self.assertTrue(chain_manager.add_block(block_one, check_admission=False))

                metadata = BlockMetadata.get_block_metadata(state, block_one.headerhash)
                self.assertIsNotNone(metadata)
                snapshot = export_snapshot(state, block_one)
                self.assertEqual(root_one, bytes.fromhex(snapshot['state_root']))
                record = {
                    'hash': block_one.headerhash,
                    'block_difficulty': bytes(metadata.block_difficulty),
                    'cumulative_difficulty': bytes(metadata.cumulative_difficulty),
                    'last_headers': list(metadata.last_N_headerhashes),
                    'total_coin_supply': int(snapshot['total_coin_supply']),
                }

            GenesisBlock.instance = None
            with set_qrl_dir('no_data'):
                fresh = State()
                bootstrapped = ChainManager(fresh)
                self.assertTrue(bootstrapped.bootstrap_from_checkpoint(
                    block_one, snapshot, record, prior_blocks=[genesis]))
                self.assertEqual(1, bootstrapped.height)
                self.assertEqual(root_one, bootstrapped._state_tree.root)
                self.assertEqual(int(snapshot['total_coin_supply']), fresh.total_coin_supply)

                block_two = Block.create(config.dev, 2, block_one.headerhash, block_one.timestamp,
                                         [], alice.address, None, None)
                root_two = bootstrapped.compute_block_state_root(block_two)
                self.assertIsNotNone(root_two)
                block_two.set_state_root(config.dev, root_two)
                self.assertTrue(bootstrapped.add_block(block_two, check_admission=False))
                self.assertEqual(2, bootstrapped.height)
                self.assertEqual(root_two, bootstrapped._state_tree.root)

                parsed = parse_checkpoint_records([{
                    'height': 1,
                    'hash': block_one.headerhash.hex(),
                    'block_difficulty': record['block_difficulty'].hex(),
                    'cumulative_difficulty': record['cumulative_difficulty'].hex(),
                    'last_headers': [header.hex() for header in record['last_headers']],
                    'total_coin_supply': record['total_coin_supply'],
                }])
                self.assertEqual(block_one.headerhash, parsed[1]['hash'])
                self.assertEqual(record['last_headers'], parsed[1]['last_headers'])
                self.assertEqual(record['total_coin_supply'], parsed[1]['total_coin_supply'])
        finally:
            GenesisBlock.instance = None


class TestCheckpointSecurity(TestCase):
    def _build(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_key(4)
                block = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                     [], alice.address, None, None)
                root = chain_manager.compute_block_state_root(block)
                block.set_state_root(config.dev, root)
                self.assertTrue(chain_manager.add_block(block, check_admission=False))
                metadata = BlockMetadata.get_block_metadata(state, block.headerhash)
                snapshot = export_snapshot(state, block)
                record = {
                    'hash': block.headerhash,
                    'block_difficulty': bytes(metadata.block_difficulty),
                    'cumulative_difficulty': bytes(metadata.cumulative_difficulty),
                    'last_headers': list(metadata.last_N_headerhashes),
                    'total_coin_supply': int(snapshot['total_coin_supply']),
                }
            return genesis, block, snapshot, record
        finally:
            GenesisBlock.instance = None

    def test_forged_checkpoint_header_is_rejected(self):
        genesis, block, snapshot, record = self._build()
        forged = Block.deserialize(block.serialize())
        forged.blockheader._data.state_root = b'\x99' * 32
        with set_qrl_dir('no_data'):
            fresh = State()
            manager = ChainManager(fresh)
            with self.assertRaises(CheckpointError):
                manager.bootstrap_from_checkpoint(forged, snapshot, record,
                                                  prior_blocks=[genesis])
            self.assertEqual([b'state_version'], [bytes(key) for key, _ in fresh._db.db])
        GenesisBlock.instance = None

    def test_forged_prior_block_is_rejected(self):
        genesis, block, snapshot, record = self._build()
        forged_prior = Block.deserialize(genesis.serialize())
        forged_prior.blockheader._data.timestamp_seconds += 1
        with set_qrl_dir('no_data'):
            fresh = State()
            manager = ChainManager(fresh)
            with self.assertRaises(CheckpointError):
                manager.bootstrap_from_checkpoint(block, snapshot, record,
                                                  prior_blocks=[forged_prior])
        GenesisBlock.instance = None

    def test_supply_must_be_committed_by_the_checkpoint(self):
        genesis, block, snapshot, record = self._build()
        missing = dict(record)
        missing.pop('total_coin_supply')
        with set_qrl_dir('no_data'):
            fresh = State()
            manager = ChainManager(fresh)
            with self.assertRaises(ValueError):
                manager.bootstrap_from_checkpoint(block, snapshot, missing,
                                                  prior_blocks=[genesis])
            self.assertEqual([b'state_version'], [bytes(key) for key, _ in fresh._db.db])
        wrong = dict(record)
        wrong['total_coin_supply'] = int(record['total_coin_supply']) + 1
        with set_qrl_dir('no_data'):
            fresh = State()
            manager = ChainManager(fresh)
            with self.assertRaises(ValueError):
                manager.bootstrap_from_checkpoint(block, snapshot, wrong,
                                                  prior_blocks=[genesis])
        GenesisBlock.instance = None

    def test_bootstrap_accepts_genesis_only_and_rejects_nonempty_state(self):
        genesis, block, snapshot, record = self._build()
        with set_qrl_dir('no_data'):
            fresh = State()
            manager = ChainManager(fresh)
            self.assertTrue(manager.load(genesis))
            # A normally started fresh node holds only the genesis state; an
            # authenticated checkpoint replaces it atomically.
            self.assertTrue(manager.bootstrap_from_checkpoint(
                block, snapshot, record, prior_blocks=[genesis]))
            self.assertEqual(1, manager.height)
            # A chain that has real blocks cannot be replaced by fast sync.
            with self.assertRaises(ValueError):
                manager.bootstrap_from_checkpoint(block, snapshot, record,
                                                  prior_blocks=[genesis])
        missing_difficulty = dict(record)
        missing_difficulty.pop('block_difficulty')
        previous_pos = config.user.pos_enabled
        config.user.pos_enabled = False
        try:
            with set_qrl_dir('no_data'):
                fresh = State()
                manager = ChainManager(fresh)
                with self.assertRaises(ValueError):
                    manager.bootstrap_from_checkpoint(block, snapshot,
                                                      missing_difficulty,
                                                      prior_blocks=[genesis])
                self.assertEqual([b'state_version'],
                                 [bytes(key) for key, _ in fresh._db.db])
        finally:
            config.user.pos_enabled = previous_pos
            GenesisBlock.instance = None
