# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Prevote/precommit rounds let a same-height 2-2 split recover."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import finality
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
