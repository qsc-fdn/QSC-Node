# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Prevote/precommit rounds let a same-height 2-2 split recover."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, finality, pos
from qsc.core.finality import FinalityManager, make_prevote, make_vote
from qsc.network_manifest import generate_signing_key


class FakeChain(object):
    def __init__(self, parent, blocks):
        self.parent = parent
        self.blocks = {bytes(block.headerhash): block for block in blocks}
        self.by_number = {int(block.block_number): block for block in blocks}
        self.finalized = (0, b'')
        self.height = 1
        self._last_vote = None
        self._last_round = 0

    def get_validator_registry(self):
        return SimpleNamespace(entries=[])

    def get_block(self, headerhash):
        if bytes(headerhash) == bytes(self.parent.headerhash):
            return self.parent
        return self.blocks.get(bytes(headerhash))

    def get_block_by_number(self, number):
        return self.by_number.get(int(number))

    def finalized_height(self):
        return self.finalized[0]

    def set_finalized(self, height, headerhash):
        self.finalized = (int(height), bytes(headerhash))
        return True

    def get_last_vote(self):
        return self._last_vote

    def get_last_vote_round(self):
        return self._last_round

    def record_last_vote(self, height, headerhash, round_number=0):
        if self._last_vote is not None and int(height) == self._last_vote[0]:
            return
        self._last_vote = (int(height), bytes(headerhash))
        self._last_round = int(round_number)


class TestVoteRounds(TestCase):
    def setUp(self):
        self.parent = SimpleNamespace(block_number=0, headerhash=b'\x01' * 32,
                                      prev_headerhash=b'', timestamp=1000)
        self.block_a = SimpleNamespace(block_number=1, headerhash=b'\xaa' * 32,
                                       prev_headerhash=self.parent.headerhash,
                                       timestamp=1010)
        self.block_b = SimpleNamespace(block_number=1, headerhash=b'\xbb' * 32,
                                       prev_headerhash=self.parent.headerhash,
                                       timestamp=1010)
        self.chain = FakeChain(self.parent, [self.block_a, self.block_b])
        self.keys = [generate_signing_key('ed25519') for _ in range(4)]
        self.keyring = {'v%d' % i: {'algorithm': 'ed25519',
                                    'public_key': pub.hex()}
                        for i, (pub, _) in enumerate(self.keys)}
        self.secrets = [secret for _, secret in self.keys]
        key = {'key_id': 'v0', 'algorithm': 'ed25519',
               'secret_key': self.secrets[0]}
        self._original_activation = pos.VOTE_ROUNDS_ACTIVATION_HEIGHT
        activation = patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 0)
        activation.start()
        self.addCleanup(activation.stop)
        self.manager = FinalityManager(self.chain, self.keyring, key)
        self.manager._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(4)})

    def _prevote(self, index, block, round_number=0, manager=None):
        manager = manager or self.manager
        vote = make_prevote('v%d' % index, 'ed25519', self.secrets[index],
                            block.block_number, block.headerhash, round_number)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            return manager.on_vote(vote)

    def test_two_two_prevote_split_has_no_lock_and_recovers(self):
        now = [2000]
        with patch.object(finality.ntp, 'getTime', side_effect=lambda: now[0]), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertIsNotNone(self.manager.vote_tip(self.block_a))
            vote_round = self.manager._last_prevote[1]
            self.assertTrue(self._prevote(1, self.block_a, vote_round))
            self.assertTrue(self._prevote(2, self.block_b, vote_round))
            self.assertTrue(self._prevote(3, self.block_b, vote_round))
            self.assertIsNone(self.manager._lock)
            self.assertIsNone(self.chain.get_last_vote())
            # The fork rule keeps B; in the next round v0 may vote for B.
            now[0] += 60
            vote = self.manager.vote_tip(self.block_b)
            self.assertIsNotNone(vote)
            self.assertEqual(finality.PREVOTE_PHASE, vote.phase)
            self.assertEqual(self.block_b.headerhash, self.manager._lock[1])
            # Peers that prevoted B now see the quorum and precommit B.
            for index in (2, 3):
                precommit = make_vote('v%d' % index, 'ed25519',
                                      self.secrets[index], 1,
                                      self.block_b.headerhash)
                self.manager.on_vote(precommit)
            self.assertEqual(self.block_b.headerhash,
                             self.chain.finalized[1])

    def test_vote_rounds_are_inactive_below_activation_height(self):
        with patch.object(finality.pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 5), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = self.manager.vote_tip(self.block_a)
            self.assertIsNotNone(vote)
            self.assertEqual(finality.PRECOMMIT_PHASE, int(vote.phase))
            self.assertEqual(0, int(vote.round))
            self.assertEqual(self.block_a.headerhash,
                             self.manager._last_voted[1])
            self.assertIsNone(self.manager.vote_tip(self.block_b))
            self.assertFalse(self._prevote(1, self.block_a, 1))
            self.assertEqual(self.block_a.headerhash,
                             self.chain.get_last_vote()[1])

    def test_locked_validator_unlocks_with_higher_round_prevote_quorum(self):
        # Both blocks exist at height 1, so count signers directly.
        self.manager._quorum_met = (
            lambda height, headerhash, signers: len(set(signers)) >= 3)
        now = [2000]
        broadcasts = []
        self.manager.set_broadcast(broadcasts.append)
        with patch.object(finality.ntp, 'getTime', side_effect=lambda: now[0]), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            # v0 sees three prevotes for A, locks on A and precommits A.
            self.assertIsNotNone(self.manager.vote_tip(self.block_a))
            vote_round = self.manager._last_prevote[1]
            self.assertTrue(self._prevote(1, self.block_a, vote_round))
            self.assertTrue(self._prevote(2, self.block_a, vote_round))
            self.assertEqual(self.block_a.headerhash, self.manager._lock[1])
            self.assertEqual(self.block_a.headerhash,
                             self.chain.get_last_vote()[1])
            precommits = [v for v in broadcasts if v.phase == finality.PRECOMMIT_PHASE]
            self.assertEqual(1, len(precommits))

            # Three peers prevote B in a higher round. v0 must not send a
            # second precommit at this height.
            now[0] += 60
            next_round = self.manager._vote_round(self.block_b)
            self.assertGreater(next_round, vote_round)
            for index in (1, 2, 3):
                self.assertTrue(self._prevote(index, self.block_b, next_round))
            precommits = [v for v in broadcasts if v.phase == finality.PRECOMMIT_PHASE]
            self.assertEqual(1, len(precommits))
            self.assertEqual(self.block_a.headerhash,
                             self.manager._last_voted[1])

            # v0 unlocks and sends a prevote for B, not a second precommit.
            vote = self.manager.vote_tip(self.block_b)
            self.assertIsNotNone(vote)
            self.assertEqual(finality.PREVOTE_PHASE, vote.phase)
            self.assertEqual(self.block_b.headerhash, bytes(vote.headerhash))
            self.assertEqual(next_round, vote.round)
            self.assertIsNone(self.manager._lock)
            self.assertEqual(self.block_a.headerhash,
                             self.manager._last_voted[1])
            self.assertEqual(self.block_a.headerhash,
                             self.chain.get_last_vote()[1])
            self.assertEqual(self.block_b.headerhash,
                             bytes(self.manager._last_prevote[2]))


    def test_locked_validator_prevotes_locked_block_until_unlock_quorum(self):
        self.manager._quorum_met = (
            lambda height, headerhash, signers: len(set(signers)) >= 3)
        now = [2000]
        broadcasts = []
        self.manager.set_broadcast(broadcasts.append)
        with patch.object(finality.ntp, 'getTime', side_effect=lambda: now[0]), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertIsNotNone(self.manager.vote_tip(self.block_a))
            vote_round = self.manager._last_prevote[1]
            self.assertTrue(self._prevote(1, self.block_a, vote_round))
            self.assertTrue(self._prevote(2, self.block_a, vote_round))
            self.assertEqual(self.block_a.headerhash, self.manager._lock[1])

            # No peer has prevoted B yet. The locked validator prevotes the
            # locked block A in the next round, not B. A locked validator must
            # not help a sibling it can never precommit reach a quorum.
            now[0] += 60
            vote = self.manager.vote_tip(self.block_b)
            self.assertIsNotNone(vote)
            self.assertEqual(finality.PREVOTE_PHASE, vote.phase)
            self.assertEqual(self.block_a.headerhash, bytes(vote.headerhash))
            self.assertGreater(int(vote.round), vote_round)
            self.assertEqual(self.block_a.headerhash, self.manager._lock[1])
            self.assertEqual(self.block_a.headerhash,
                             self.chain.get_last_vote()[1])

            # Once peers add a higher-round quorum for B, the lock clears. The
            # validator can prevote B, but never sends a second precommit.
            for index in (1, 2, 3):
                self.assertTrue(self._prevote(index, self.block_b, int(vote.round)))
            self.assertIsNone(self.manager._lock)
            later = self.manager.vote_tip(self.block_b)
            self.assertIsNotNone(later)
            self.assertEqual(finality.PREVOTE_PHASE, later.phase)
            self.assertEqual(self.block_b.headerhash, bytes(later.headerhash))
            precommits = [v for v in broadcasts
                          if v.phase == finality.PRECOMMIT_PHASE]
            self.assertEqual(1, len(precommits))
            self.assertEqual(self.block_a.headerhash,
                             self.chain.get_last_vote()[1])

    def test_precommit_support_picks_the_precommitted_sibling(self):
        self.manager._stake_weights = Mock(
            return_value={'v0': 1000, 'v1': 1000, 'v2': 1000, 'v3': 1000})
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1, self.block_a.headerhash)))
            self.assertTrue(self.manager.on_vote(make_vote(
                'v2', 'ed25519', self.secrets[2], 1, self.block_b.headerhash)))
        self.assertEqual(1000, self.manager.precommit_support(
            1, self.block_a.headerhash))
        self.assertEqual(1000, self.manager.precommit_support(
            1, self.block_b.headerhash))
        self.assertTrue(self.manager.on_vote(make_vote(
            'v3', 'ed25519', self.secrets[3], 1, self.block_a.headerhash)))
        self.assertEqual(2000, self.manager.precommit_support(
            1, self.block_a.headerhash))
        self.assertEqual(self.block_a.headerhash,
                         self.manager._preferred_precommit_hash(1))

    def test_old_precommit_counts_as_round_zero_prevote(self):
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1, self.block_a.headerhash)))
        signers = self.manager._prevote_signers(1, self.block_a.headerhash)
        self.assertIn('v1', signers)
        self.assertIn('v1', self.manager._prevote_signers(
            1, self.block_a.headerhash, round_number=0))
        self.assertNotIn('v1', self.manager._prevote_signers(
            1, self.block_a.headerhash, round_number=1))
        self.assertNotIn('v1', self.manager._prevote_signers(
            1, self.block_a.headerhash, min_round=0))

    def test_vote_rounds_are_gated_at_activation_height(self):
        self.assertEqual(7150, self._original_activation)
        with patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT',
                          self._original_activation):
            self.assertFalse(finality.vote_rounds_active(
                self._original_activation - 1))
            self.assertTrue(finality.vote_rounds_active(
                self._original_activation))

    def test_vote_round_uses_protocol_interval_not_local_config(self):
        old_interval = config.user.pos_block_interval
        self.addCleanup(setattr, config.user, 'pos_block_interval', old_interval)
        base = (self.parent.timestamp + pos.VOTE_ROUND_INTERVAL_SECONDS +
                pos.ROUND_BOUNDARY_GRACE_SECONDS)
        now = base + pos.VOTE_ROUND_INTERVAL_SECONDS
        rounds = []
        with patch.object(finality.ntp, 'getTime', return_value=now):
            for interval in (5, 600):
                config.user.pos_block_interval = interval
                rounds.append(self.manager._vote_round(self.block_a))
        self.assertEqual([2, 2], rounds)

    def test_precommit_equivocation_clears_prevotes_for_key(self):
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self._prevote(1, self.block_a, 0))
            self.assertIn('v1', self.manager._prevote_signers(
                1, self.block_a.headerhash, 0))
            self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1, self.block_a.headerhash))
            self.assertFalse(self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1, self.block_b.headerhash)))
        self.assertNotIn('v1', self.manager._prevote_signers(
            1, self.block_a.headerhash))
        self.assertNotIn('v1', self.manager._prevote_signers(
            1, self.block_b.headerhash))
        self.assertFalse([key for key in self.manager._prevote_objs
                          if key[2] == 'v1'])

    def test_send_prevote_dedupes_same_round_and_hash(self):
        broadcasts = []
        self.manager.set_broadcast(broadcasts.append)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            first = self.manager.vote_tip(self.block_a)
            self.assertIsNotNone(first)
            vote_round = int(first.round)
            self.assertIsNone(self.manager._send_prevote(
                1, self.block_a.headerhash, vote_round))
            self.assertIsNone(self.manager._send_prevote(
                1, self.block_b.headerhash, vote_round))
            self.assertIsNone(self.manager._send_prevote(
                1, self.block_b.headerhash, vote_round - 1))
            later = self.manager._send_prevote(
                1, self.block_b.headerhash, vote_round + 1)
            self.assertIsNotNone(later)
            self.assertEqual(vote_round + 1, int(later.round))
            self.assertEqual(self.block_b.headerhash, bytes(later.headerhash))
        self.assertEqual(2, len(broadcasts))

    def test_second_prevote_same_round_for_other_block_is_rejected(self):
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self._prevote(1, self.block_a, 0))
            self.assertFalse(self._prevote(1, self.block_b, 0))
        self.assertIn('v1', self.manager._prevote_signers(
            1, self.block_a.headerhash, 0))
        self.assertNotIn('v1', self.manager._prevote_signers(
            1, self.block_b.headerhash, 0))

    def test_restart_restores_lock_round_and_votes_in_a_later_round(self):
        self.chain.record_last_vote(1, self.block_a.headerhash, 500)
        _, secret = self.keys[0]
        key = {'key_id': 'v0', 'algorithm': 'ed25519',
               'secret_key': secret}
        restarted = FinalityManager(self.chain, self.keyring, key)
        restarted._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(4)})
        self.assertEqual((1, self.block_a.headerhash, 500),
                         restarted._lock)
        self.assertEqual(500, restarted._last_voted_round)
        locked = restarted.unfinalized_locked_block()
        self.assertIsNotNone(locked)
        self.assertEqual(self.block_a.headerhash, bytes(locked.headerhash))
        # After restart the validator may unlock and prevote the sibling in a
        # round higher than the restored one.
        restarted._lock = None
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = restarted.vote_tip(self.block_b)
        self.assertIsNotNone(vote)
        self.assertEqual(finality.PREVOTE_PHASE, vote.phase)
        self.assertEqual(501, int(vote.round))
        self.assertEqual(self.block_b.headerhash, bytes(vote.headerhash))

    def test_unfinalized_locked_block_reports_only_unfinalized_lock(self):
        self.manager._quorum_met = (
            lambda height, headerhash, signers: len(set(signers)) >= 3)
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertIsNone(self.manager.unfinalized_locked_block())
            vote = self.manager.vote_tip(self.block_a)
            self.assertIsNotNone(vote)
            vote_round = int(vote.round)
            self.assertTrue(self._prevote(1, self.block_a, vote_round))
            self.assertTrue(self._prevote(2, self.block_a, vote_round))
            self.assertIsNotNone(self.manager._lock)
            locked = self.manager.unfinalized_locked_block()
            self.assertEqual(self.block_a.headerhash,
                             bytes(locked.headerhash))
        self.chain.finalized = (1, self.block_a.headerhash)
        self.assertIsNone(self.manager.unfinalized_locked_block())
        self.chain.finalized = (0, b'')
        with patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 5):
            self.assertIsNone(self.manager.unfinalized_locked_block())
        self.manager._lock = (1, b'\xee' * 32, 0)
        self.assertIsNone(self.manager.unfinalized_locked_block())

    def test_unlock_requires_a_higher_round_quorum_for_another_block(self):
        self.manager._quorum_met = (
            lambda height, headerhash, signers: len(set(signers)) >= 3)
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = self.manager.vote_tip(self.block_a)
            vote_round = int(vote.round)
            self._prevote(1, self.block_a, vote_round)
            self._prevote(2, self.block_a, vote_round)
            self.assertIsNotNone(self.manager._lock)
            self.assertFalse(self.manager._unlock_for_prevote(
                1, self.block_a.headerhash, vote_round + 1))
            self.assertFalse(self.manager._unlock_for_prevote(
                1, self.block_b.headerhash, vote_round))
            self._prevote(1, self.block_b, vote_round + 1)
            self.assertIsNotNone(self.manager._lock)
            self.assertFalse(self.manager._unlock_for_prevote(
                1, self.block_b.headerhash, vote_round + 1))
            self._prevote(2, self.block_b, vote_round + 1)
            self.assertIsNotNone(self.manager._lock)
            self._prevote(3, self.block_b, vote_round + 1)
            self.assertIsNone(self.manager._lock)

    def test_vote_tip_switches_to_the_precommitted_block(self):
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1,
                self.block_a.headerhash)))
            self.assertTrue(self.manager.on_vote(make_vote(
                'v2', 'ed25519', self.secrets[2], 1,
                self.block_a.headerhash)))
        self.assertEqual(self.block_a.headerhash,
                         self.manager._preferred_precommit_hash(1))
        reconsidered = []

        def reconsider(headerhash):
            reconsidered.append(bytes(headerhash))
            self.chain.by_number[1] = self.block_a
            return True

        self.chain.reconsider_side_block = reconsider
        self.assertEqual(self.block_b.headerhash,
                         self.chain.get_block_by_number(1).headerhash)
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = self.manager.vote_tip(self.block_b)
        self.assertEqual([self.block_a.headerhash], reconsidered)
        self.assertIsNotNone(vote)
        self.assertEqual(finality.PREVOTE_PHASE, vote.phase)
        self.assertEqual(self.block_a.headerhash, bytes(vote.headerhash))

    def test_precommit_support_excludes_equivocated_and_counts_without_stake(self):
        self.manager._stake_weights = Mock(return_value={})
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(make_vote(
                'v1', 'ed25519', self.secrets[1], 1,
                self.block_a.headerhash)))
        self.assertEqual(1, self.manager.precommit_support(
            1, self.block_a.headerhash))
        self.assertEqual(0, self.manager.precommit_support(
            1, self.block_b.headerhash))
        self.manager._equivocated.add('v1')
        self.assertEqual(0, self.manager.precommit_support(
            1, self.block_a.headerhash))
        self.assertIsNone(self.manager._preferred_precommit_hash(1))

    def test_vote_tip_does_not_reconsider_below_activation_height(self):
        reconsider = Mock()
        self.chain.reconsider_side_block = reconsider
        with patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 5), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            vote = self.manager.vote_tip(self.block_b)
        reconsider.assert_not_called()
        self.assertIsNotNone(vote)
        self.assertEqual(finality.PRECOMMIT_PHASE, int(vote.phase))
        self.assertEqual(self.block_b.headerhash, bytes(vote.headerhash))
