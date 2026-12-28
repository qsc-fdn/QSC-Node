# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Regression tests for Audit Pass 22 findings P22-02 and P22-03."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import finality, pos
from qsc.core.finality import FinalityManager, make_prevote
from qsc.network_manifest import generate_signing_key
from tests.core.test_VoteRounds import FakeChain


class TestAuditPass22Finality(TestCase):
    def _setup(self, height=pos.FINALITY_V2_ACTIVATION_HEIGHT):
        parent = SimpleNamespace(block_number=height - 1,
                                 headerhash=b'\x01' * 64,
                                 prev_headerhash=b'\x00' * 64,
                                 timestamp=1000)
        block_a = SimpleNamespace(block_number=height,
                                  headerhash=b'\xaa' * 64,
                                  prev_headerhash=parent.headerhash,
                                  timestamp=1010)
        block_b = SimpleNamespace(block_number=height,
                                  headerhash=b'\xbb' * 64,
                                  prev_headerhash=parent.headerhash,
                                  timestamp=1010)
        chain = FakeChain(parent, [block_a, block_b])
        chain.height = height
        chain.record_equivocation = Mock()
        chain.record_slash_evidence = Mock()
        keys = [generate_signing_key('ed25519') for _ in range(4)]
        keyring = {'v%d' % i: {'algorithm': 'ed25519', 'public_key': pub.hex()}
                   for i, (pub, _) in enumerate(keys)}
        secrets = [secret for _, secret in keys]
        local_key = {'key_id': 'v0', 'algorithm': 'ed25519',
                     'secret_key': secrets[0]}
        manager = FinalityManager(chain, keyring, local_key)
        manager._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(4)})
        return chain, block_a, secrets, manager

    def test_vote_round_and_parent_fallback_share_the_round_formula(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        chain, block_a, _secrets, manager = self._setup(height)
        chain.by_number.pop(height, None)
        chain.by_number[height - 1] = chain.parent
        with patch.object(finality.ntp, 'getTime', return_value=5000):
            expected = manager._round_from_parent_timestamp(chain.parent.timestamp)
            self.assertGreater(expected, 0)
            self.assertEqual(expected, manager._vote_round(block_a))
            self.assertEqual(expected, manager._local_prevote_round(height))

    def test_unknown_block_prevote_limit_uses_parent_fallback(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        chain, _block_a, secrets, manager = self._setup(height)
        chain.by_number.pop(height, None)
        chain.by_number[height - 1] = chain.parent
        unknown_hash = b'\xcc' * 64
        with patch.object(finality.ntp, 'getTime', return_value=5000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            current_round = manager._local_prevote_round(height)
            too_far = make_prevote(
                'v1', 'ed25519', secrets[1], height, unknown_hash,
                current_round + finality.MAX_PREVOTE_ROUND_SLACK + 1)
            self.assertFalse(manager.on_vote(too_far))
            at_limit = make_prevote(
                'v1', 'ed25519', secrets[1], height, unknown_hash,
                current_round + finality.MAX_PREVOTE_ROUND_SLACK)
            self.assertTrue(manager.on_vote(at_limit))

    def test_rejected_far_future_prevote_can_retry_after_clock_catches_up(self):
        height = pos.FINALITY_V2_ACTIVATION_HEIGHT
        _chain, block_a, secrets, manager = self._setup(height)
        vote = make_prevote('v1', 'ed25519', secrets[1], height,
                            block_a.headerhash,
                            finality.MAX_PREVOTE_ROUND_SLACK + 1)
        with patch.object(finality.ntp, 'getTime', return_value=1000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertFalse(manager.on_vote(vote))
            self.assertEqual({}, manager._seen_votes)
            self.assertFalse(manager.on_vote(vote))
        with patch.object(finality.ntp, 'getTime', return_value=5000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(manager.on_vote(vote))
            self.assertEqual(1, len(manager._seen_votes))
            self.assertFalse(manager.on_vote(vote))
