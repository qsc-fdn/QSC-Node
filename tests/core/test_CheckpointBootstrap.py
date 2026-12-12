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
from qsc.core.checkpoints import parse_checkpoint_records
from qsc.core.state_snapshot import export_snapshot
from tests.misc.helper import get_alice_xmss, set_qrl_dir


class TestCheckpointBootstrap(TestCase):
    def test_bootstrap_and_continue(self):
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

                metadata = BlockMetadata.get_block_metadata(state, block_one.headerhash)
                self.assertIsNotNone(metadata)
                record = {
                    'hash': block_one.headerhash,
                    'block_difficulty': bytes(metadata.block_difficulty),
                    'cumulative_difficulty': bytes(metadata.cumulative_difficulty),
                    'last_headers': list(metadata.last_N_headerhashes),
                }
                snapshot = export_snapshot(state, block_one)
                self.assertEqual(root_one, bytes.fromhex(snapshot['state_root']))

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
                }])
                self.assertEqual(block_one.headerhash, parsed[1]['hash'])
                self.assertEqual(record['last_headers'], parsed[1]['last_headers'])
        finally:
            GenesisBlock.instance = None
