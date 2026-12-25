# coding=utf-8
"""Devnet-style reproduction of chain sync fork-point handling."""
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core.p2p.p2pfactory import P2PFactory

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.p2p.p2pprotocol import P2PProtocol
from tests.misc.helper import get_alice_key, get_bob_key, set_qsc_dir


def _build_chain(chain, genesis, miner, count, timestamp_step):
    parent = genesis
    for _ in range(count):
        block = Block.create(config.dev, parent.block_number + 1,
                             parent.headerhash, parent.timestamp + timestamp_step,
                             [], miner.address, None, None)
        block.set_state_root(config.dev, chain.compute_block_state_root(block))
        assert chain.add_block(block, check_admission=False)
        parent = block
    return parent


class TestDuplicateBlockDuringSync(TestCase):
    """LC-05: duplicate gossip must not reset sync or log a validation error."""

    def _factory(self, duplicate_side_effect):
        factory = object.__new__(P2PFactory)
        factory._chain_manager = Mock()
        factory._chain_manager.get_block_is_duplicate.side_effect = duplicate_side_effect
        factory._chain_manager.add_block.return_value = False
        factory._qsc_node = None
        factory.block_processor = Mock()
        factory._pending_fork_rollback = None
        factory._sync_last_progress = 0.0
        factory.is_syncing_finished = Mock(return_value=False)
        factory._restore_after_failed_rollback = Mock()
        return factory

    def test_known_block_is_skipped_without_validation(self):
        factory = self._factory([True])
        block = Mock(block_number=7)
        block.validate = Mock(return_value=False)
        self.assertTrue(factory._apply_ready_blocks(Mock(), [block]))
        block.validate.assert_not_called()
        factory._chain_manager.add_block.assert_not_called()
        factory.is_syncing_finished.assert_not_called()
        factory._restore_after_failed_rollback.assert_not_called()


@patch('qsc.core.p2p.p2pfactory.reactor')
class TestDeepForkSync(TestCase):
    def test_deep_fork_sync_rolls_back_to_the_real_fork_point(self, m_reactor):
        """A node on a losing branch must ask for and find the common ancestor.

        Chain A (local): genesis -> a1 -> a2 -> a3, height 3.
        Chain B (peer):  genesis -> b1 -> b2 -> b3 -> b4 -> b5, height 5.
        The peer answers a header request at local height 3 with b3, b4, b5.
        The sync must roll back to genesis (the real fork point), not to a2.
        """
        GenesisBlock.instance = None
        alice = get_alice_key(4)
        bob = get_bob_key(4)
        dir_a = set_qsc_dir('no_data')
        dir_a.__enter__()
        dir_b = None
        try:
            genesis = GenesisBlock()
            chain_a = ChainManager(State())
            self.assertTrue(chain_a.load(genesis))
            _build_chain(chain_a, genesis, alice, 3, 1)
            self.assertEqual(3, chain_a.height)

            dir_b = set_qsc_dir('no_data')
            dir_b.__enter__()
            chain_b = ChainManager(State())
            self.assertTrue(chain_b.load(genesis))
            _build_chain(chain_b, genesis, bob, 5, 2)
            self.assertEqual(5, chain_b.height)

            # This is what PeerManager sends: get_headerhashes(local_height).
            peer_headers = chain_b.get_headerhashes(chain_a.height)
            self.assertEqual(3, peer_headers.block_number)
            self.assertEqual(3, len(peer_headers.headerhashes))

            channel = Mock(autospec=P2PProtocol, name='peer channel')
            channel.peer.ip = '127.0.0.1'
            factory = P2PFactory(chain_manager=chain_a, sync_state=None,
                                 qsc_node=Mock())
            factory.peer_fetch_block = Mock()
            factory.compare_and_sync(channel, peer_headers)
            # The fork is deeper than our tip. The node asks for a wider window
            # by passing its height; the protocol subtracts the reorg limit once.
            probe_start = max(0, chain_a.height - int(config.dev.reorg_limit))
            channel.send_get_headerhash_list.assert_called_once_with(chain_a.height)
            self.assertFalse(factory._syncing_enabled)

            wide_headers = chain_b.get_headerhashes(probe_start)
            factory.compare_and_sync(channel, wide_headers)
            self.assertEqual(bytes(genesis.headerhash),
                             bytes(factory._pending_fork_rollback or b''))
            self.assertTrue(factory._syncing_enabled)
            self.assertEqual(1, factory._block_download.next_request)
        finally:
            if dir_b is not None:
                dir_b.__exit__(None, None, None)
            dir_a.__exit__(None, None, None)
            GenesisBlock.instance = None

    def test_one_block_behind_on_a_deeper_fork_asks_for_fork_headers(self, m_reactor):
        """A one-block gap on another branch must not drop the honest peer."""
        GenesisBlock.instance = None
        alice = get_alice_key(4)
        bob = get_bob_key(4)
        dir_a = set_qsc_dir('no_data')
        dir_a.__enter__()
        dir_b = None
        try:
            genesis = GenesisBlock()
            chain_a = ChainManager(State())
            self.assertTrue(chain_a.load(genesis))
            _build_chain(chain_a, genesis, alice, 3, 1)

            dir_b = set_qsc_dir('no_data')
            dir_b.__enter__()
            chain_b = ChainManager(State())
            self.assertTrue(chain_b.load(genesis))
            _build_chain(chain_b, genesis, bob, 4, 2)
            peer_tip = chain_b.get_block_by_number(4)

            channel = Mock(autospec=P2PProtocol, name='peer channel')
            channel.peer.ip = '127.0.0.1'
            factory = P2PFactory(chain_manager=chain_a, sync_state=None,
                                 qsc_node=Mock())
            factory.block_processor = Mock()
            factory.block_processor.future_blocks = {}
            self.assertTrue(factory.fetch_single_block(
                channel, 4, bytes(peer_tip.headerhash)))
            factory.block_received(channel, peer_tip)

            channel.send_get_headerhash_list.assert_called_with(chain_a.height)
            channel.loseConnection.assert_not_called()
            self.assertFalse(factory._syncing_enabled)
        finally:
            if dir_b is not None:
                dir_b.__exit__(None, None, None)
            dir_a.__exit__(None, None, None)
            GenesisBlock.instance = None
