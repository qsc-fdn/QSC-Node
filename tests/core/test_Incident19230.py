# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Regression tests for the height 19,230 tip-split incident (2026-12-31)."""
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, PropertyMock, patch

from qsc.core import config, pos
from qsc.core.ChainManager import ChainManager
from qsc.core.ESyncState import ESyncState
from qsc.core.Miner import Miner
from qsc.core.finality import FinalityManager, make_prevote
from qsc.core.node import BlockProcessor
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.network_manifest import generate_signing_key
from tests.core.test_VoteRounds import FakeChain


def _block(number, headerhash, prev_headerhash, round_number=0):
    return SimpleNamespace(
        block_number=number,
        headerhash=headerhash,
        prev_headerhash=prev_headerhash,
        blockheader=SimpleNamespace(block_number=number,
                                    round_number=round_number),
    )


class TestRoundBoundaryAfterIncident(TestCase):
    def test_grace_and_round_one_start_change_at_activation(self):
        self.assertEqual(10, pos.round_boundary_grace(
            pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT - 1))
        self.assertEqual(30, pos.round_boundary_grace(
            pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT))
        before = pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT - 1
        at = pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT
        self.assertEqual(1, pos.current_proposal_round(1000, before, 60, 1070))
        self.assertEqual(0, pos.current_proposal_round(1000, at, 60, 1070))
        self.assertEqual(0, pos.current_proposal_round(1000, at, 60, 1089))
        self.assertEqual(1, pos.current_proposal_round(1000, at, 60, 1090))

    def test_miner_uses_new_grace_after_activation(self):
        miner = Miner.__new__(Miner)
        miner._chain_manager = Mock()
        parent = SimpleNamespace(block_number=19229, timestamp=1000,
                                 headerhash=b'p' * 32)
        with patch.object(config.user, 'pos_block_interval', 60):
            self.assertEqual(0, miner._current_round(parent, now=1089))
            self.assertEqual(1, miner._current_round(parent, now=1090))
            self.assertEqual(1090, miner.next_round_boundary(parent, now=1005))

    def test_vote_round_uses_new_grace_after_activation(self):
        parent = SimpleNamespace(block_number=19229, headerhash=b'\x01' * 64,
                                 prev_headerhash=b'', timestamp=1000)
        block = _block(19230, b'\xaa' * 64, parent.headerhash)
        chain = FakeChain(parent, [block])
        keys = [generate_signing_key('ed25519') for _ in range(4)]
        keyring = {'v%d' % i: {'algorithm': 'ed25519', 'public_key': pub.hex()}
                   for i, (pub, _) in enumerate(keys)}
        manager = FinalityManager(
            chain, keyring,
            {'key_id': 'v0', 'algorithm': 'ed25519',
             'secret_key': keys[0][1]})
        with patch('qsc.core.finality.ntp.getTime', return_value=1089):
            self.assertEqual(0, manager._vote_round(block))
        with patch('qsc.core.finality.ntp.getTime', return_value=1090):
            self.assertEqual(1, manager._vote_round(block))


class TestLateRound0Rejection(TestCase):
    def _manager(self):
        manager = ChainManager.__new__(ChainManager)
        self.parent = SimpleNamespace(block_number=19229,
                                      headerhash=b'p' * 32, timestamp=1000)
        manager.get_block = Mock(return_value=self.parent)
        return manager

    def test_rejects_round_zero_after_round_one_starts(self):
        manager = self._manager()
        block = _block(19230, b'b' * 32, self.parent.headerhash, 0)
        with patch.object(config.user, 'pos_block_interval', 60), \
                patch('qsc.core.ChainManager.ntp.getTime', return_value=1089):
            self.assertFalse(manager.is_stale_proposal_block(block))
        with patch.object(config.user, 'pos_block_interval', 60), \
                patch('qsc.core.ChainManager.ntp.getTime', return_value=1090):
            self.assertTrue(manager.is_stale_proposal_block(block))

    def test_accepts_round_one_and_heights_below_activation(self):
        manager = self._manager()
        round_one = _block(19230, b'b' * 32, self.parent.headerhash, 1)
        old_height = _block(19229, b'b' * 32, self.parent.headerhash, 0)
        with patch.object(config.user, 'pos_block_interval', 60), \
                patch('qsc.core.ChainManager.ntp.getTime', return_value=1090):
            self.assertFalse(manager.is_stale_proposal_block(round_one))
        with patch.object(config.user, 'pos_block_interval', 60), \
                patch('qsc.core.ChainManager.ntp.getTime', return_value=5000):
            self.assertFalse(manager.is_stale_proposal_block(old_height))

    def test_rejects_any_stale_round_not_only_round_zero(self):
        manager = self._manager()
        round_zero = _block(19230, b'0' * 32, self.parent.headerhash, 0)
        round_one = _block(19230, b'1' * 32, self.parent.headerhash, 1)
        round_two = _block(19230, b'2' * 32, self.parent.headerhash, 2)
        with patch.object(config.user, 'pos_block_interval', 60), \
                patch('qsc.core.ChainManager.ntp.getTime', return_value=1150):
            # At 1150 round 2 has started: rounds 0 and 1 are stale.
            self.assertTrue(manager.is_stale_proposal_block(round_zero))
            self.assertTrue(manager.is_stale_proposal_block(round_one))
            self.assertFalse(manager.is_stale_proposal_block(round_two))

    def test_block_processor_drops_late_round_zero_before_add(self):
        processor = BlockProcessor.__new__(BlockProcessor)
        processor.miner = Mock()
        processor.miner.lock = threading.RLock()
        processor.chain_manager = Mock()
        processor.chain_manager.get_block_is_duplicate.return_value = False
        processor.chain_manager.is_stale_proposal_block.return_value = True
        block = _block(19230, b'b' * 32, b'p' * 32)
        block.validate = Mock(return_value=True)
        self.assertFalse(processor.pre_block_logic(block))
        block.validate.assert_not_called()
        processor.chain_manager.add_block.assert_not_called()

    def test_live_download_drops_late_round_zero_before_validate(self):
        factory = P2PFactory.__new__(P2PFactory)
        factory._chain_manager = Mock()
        factory._chain_manager.get_block_is_duplicate.return_value = False
        factory._chain_manager.is_stale_proposal_block.return_value = True
        factory.is_syncing_finished = Mock(return_value=True)
        block = _block(19230, b'b' * 32, b'p' * 32)
        block.validate = Mock(return_value=True)
        self.assertFalse(factory._apply_ready_blocks(Mock(), [block], live=True))
        block.validate.assert_not_called()
        factory._chain_manager.add_block.assert_not_called()
        factory.is_syncing_finished.assert_called_once_with(force_finish=True)

    def test_historical_sync_still_accepts_old_proposal_rounds(self):
        factory = P2PFactory.__new__(P2PFactory)
        factory._chain_manager = Mock()
        factory._chain_manager.get_block_is_duplicate.return_value = False
        factory._chain_manager.get_block.return_value = Mock()
        factory._chain_manager.add_block.return_value = True
        factory._chain_manager.is_stale_proposal_block.return_value = True
        factory._qsc_node = SimpleNamespace(finality_manager=None)
        factory._pending_fork_rollback = None
        factory._sync_last_progress = 0
        factory.block_processor = SimpleNamespace(future_blocks={},
                                                  suspend_mining_timestamp=0)
        block = _block(19230, b'b' * 32, b'p' * 32)
        block.validate = Mock(return_value=True)
        block.headerhash = b'b' * 32
        self.assertTrue(factory._apply_ready_blocks(Mock(), [block], live=False))
        block.validate.assert_called_once()
        factory._chain_manager.add_block.assert_called_once_with(
            block, check_stale=False, prevalidated=False)

    def test_queued_future_block_is_rejected_after_round_moves(self):
        from collections import OrderedDict
        processor = BlockProcessor.__new__(BlockProcessor)
        processor.miner = Mock()
        processor.miner.lock = threading.RLock()
        processor.chain_manager = Mock()
        processor.chain_manager.get_block_is_duplicate.return_value = False
        processor.chain_manager.is_stale_proposal_block.return_value = True
        processor.chain_manager.get_config_by_block_number.return_value = object()
        block = _block(19230, b'b' * 32, b'p' * 32)
        block.validate = Mock(return_value=True)
        block.is_future_block = Mock(return_value=False)
        processor.future_blocks = OrderedDict({block.headerhash: block})
        processor.process_future_blocks()
        processor.chain_manager.add_block.assert_not_called()
        self.assertEqual({}, processor.future_blocks)

    def test_stale_proposal_rejection_does_not_penalize_peer(self):
        from qsc.core.p2p.p2pChainManager import P2PChainManager
        observer = P2PChainManager()
        chain_manager = Mock()
        chain_manager.get_block_is_duplicate.return_value = False
        chain_manager.re_org_limit = 0
        chain_manager.finalized_height.return_value = 0
        chain_manager.is_stale_proposal_block.return_value = True
        source = Mock()
        source.factory._chain_manager = chain_manager
        observer._penalise_rejected_block(
            source, _block(5, b'b' * 32, b'p' * 32), 'invalid block')
        source.peer_manager.record_misbehavior.assert_not_called()


class TestStaleLocalTipRemoval(TestCase):
    def test_broadcast_discards_stale_local_tip(self):
        processor = BlockProcessor.__new__(BlockProcessor)
        processor.sync_state = SimpleNamespace(state=ESyncState.synced)
        processor.p2p_factory = Mock()
        processor.miner = Mock()
        processor.miner._proposal_stale.return_value = True
        processor.chain_manager = Mock()
        block = SimpleNamespace(block_number=19230, headerhash=b'b' * 32,
                                _qsc_local_proposal=True)
        processor.broadcast_block(block)
        processor.p2p_factory.broadcast_block.assert_not_called()
        processor.chain_manager.discard_unfinalized_tip.assert_called_once_with(
            block.headerhash)

    def test_discard_unfinalized_tip_rolls_back_one_block(self):
        manager = ChainManager.__new__(ChainManager)
        manager.lock = threading.RLock()
        manager.trigger_miner = False
        manager._rollback = Mock(return_value=([b'b' * 32], True))
        manager.finalized_height = Mock(return_value=19229)
        manager._last_block = SimpleNamespace(
            block_number=19230, headerhash=b'b' * 32,
            prev_headerhash=b'p' * 32)
        self.assertTrue(manager.discard_unfinalized_tip(b'b' * 32))
        manager._rollback.assert_called_once_with(b'p' * 32)
        self.assertTrue(manager.trigger_miner)

    def test_discard_unfinalized_tip_refuses_finalized_or_wrong_block(self):
        manager = ChainManager.__new__(ChainManager)
        manager.lock = threading.RLock()
        manager.trigger_miner = False
        manager._rollback = Mock()
        manager.finalized_height = Mock(return_value=19230)
        manager._last_block = SimpleNamespace(
            block_number=19230, headerhash=b'b' * 32,
            prev_headerhash=b'p' * 32)
        self.assertFalse(manager.discard_unfinalized_tip(b'c' * 32))
        self.assertFalse(manager.discard_unfinalized_tip(b'b' * 32))
        manager._rollback.assert_not_called()


class TestThreeTwoPrevoteRecovery(TestCase):
    def _setup(self):
        height = pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT
        self.parent = SimpleNamespace(block_number=height - 1,
                                      headerhash=b'\x01' * 64,
                                      prev_headerhash=b'', timestamp=1000)
        self.block_a = SimpleNamespace(block_number=height,
                                       headerhash=b'\xaa' * 64,
                                       prev_headerhash=self.parent.headerhash,
                                       timestamp=1010)
        self.block_b = SimpleNamespace(block_number=height,
                                       headerhash=b'\xbb' * 64,
                                       prev_headerhash=self.parent.headerhash,
                                       timestamp=1010)
        self.chain = FakeChain(self.parent, [self.block_a, self.block_b])
        self.chain.by_number[height] = self.block_b
        self.chain.height = height
        self.chain.record_equivocation = Mock()
        self.chain.record_slash_evidence = Mock()
        keys = [generate_signing_key('ed25519') for _ in range(5)]
        keyring = {'v%d' % i: {'algorithm': 'ed25519', 'public_key': pub.hex()}
                   for i, (pub, _) in enumerate(keys)}
        self.secrets = [secret for _, secret in keys]
        self.manager = FinalityManager(
            self.chain, keyring,
            {'key_id': 'v0', 'algorithm': 'ed25519',
             'secret_key': self.secrets[0]})
        self.manager._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(5)})
        self.reconsidered = []

        def reconsider(headerhash):
            self.reconsidered.append(bytes(headerhash))
            if bytes(headerhash) == self.block_a.headerhash:
                self.chain.by_number[height] = self.block_a
                return True
            return False
        self.chain.reconsider_side_block = Mock(side_effect=reconsider)
        return height

    def _prevote(self, index, block, round_number):
        vote = make_prevote('v%d' % index, 'ed25519', self.secrets[index],
                            block.block_number, block.headerhash,
                            round_number)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            return self.manager.on_vote(vote)

    def test_three_two_prevote_split_moves_to_majority_side(self):
        height = self._setup()
        with patch('qsc.core.finality.ntp.getTime', return_value=2000):
            vote_round = self.manager._vote_round(self.block_b)
            # Two validators prevote B (the local tip).
            self.assertTrue(self._prevote(0, self.block_b, vote_round))
            self.assertTrue(self._prevote(4, self.block_b, vote_round))
            # Two prevotes for A tie the support, so the tip stays B.
            self.assertTrue(self._prevote(1, self.block_a, vote_round))
            self.assertTrue(self._prevote(2, self.block_a, vote_round))
            self.assertEqual(self.block_b.headerhash,
                             self.chain.get_block_by_number(height).headerhash)
            # The third prevote for A gives A 3-2 support. No precommit quorum
            # exists, but fork choice moves to A so the next round can finish.
            self.assertTrue(self._prevote(3, self.block_a, vote_round))
        self.assertEqual([self.block_a.headerhash], self.reconsidered)
        self.assertEqual(self.block_a.headerhash,
                         self.chain.get_block_by_number(height).headerhash)
        self.assertEqual(3000, self.manager.prevote_support(
            height, self.block_a.headerhash))
        self.assertEqual(2000, self.manager.prevote_support(
            height, self.block_b.headerhash))
        self.assertIsNone(self.manager._lock)

    def test_fork_choice_prefers_prevote_support_at_activation(self):
        manager = ChainManager.__new__(ChainManager)
        manager._pos_state = Mock()
        parent = SimpleNamespace(block_number=19229,
                                 headerhash=b'p' * 32,
                                 prev_headerhash=b'')
        tip = _block(19230, b'b' * 32, parent.headerhash)
        side = _block(19230, b'a' * 32, parent.headerhash)
        manager._last_block = tip
        manager._precommit_support = Mock(return_value=0)
        manager._prevote_support = Mock(
            side_effect=lambda height, headerhash: (
                3000 if bytes(headerhash) == side.headerhash else 2000))
        mapping = {parent.headerhash: parent, tip.headerhash: tip,
                   side.headerhash: side}
        manager.get_block = Mock(side_effect=lambda h: mapping.get(bytes(h)))
        with patch.object(ChainManager, 're_org_limit',
                          new_callable=PropertyMock, return_value=0), \
                patch('qsc.core.pos.validators_from_registry',
                      return_value=[object()]):
            self.assertTrue(manager._pos_branch_should_win(side))
