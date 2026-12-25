# coding=utf-8
"""Regression tests for VS-01 to VS-07 (live stall fixes)."""
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import finality, pos
from qsc.core.ChainManager import ChainManager
from qsc.core.Miner import Miner
from qsc.core.finality import FinalityManager, make_prevote, make_vote
from qsc.core.node import BlockProcessor
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.p2p.p2pprotocol import P2PProtocol
from qsc.core.p2p.pq_handshake import (PQHandshake, PQHandshakeStaleError,
                                       load_or_create_identity)
from qsc.generated import qsc_pb2, qsclegacy_pb2
from tests.core.test_VoteRounds import FakeChain
from qsc.network_manifest import generate_signing_key
from collections import namedtuple

Host = namedtuple('Host', ['host', 'port'])


class TestFinalitySplitFixes(TestCase):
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
        for name, value in (('VOTE_ROUNDS_ACTIVATION_HEIGHT', 0),
                            ('FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT', 0)):
            p = patch.object(pos, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.manager = FinalityManager(self.chain, self.keyring, key)
        self.manager._stake_weights = Mock(
            return_value={'v%d' % i: 1000 for i in range(4)})

    def _prevote(self, index, block, round_number):
        vote = make_prevote('v%d' % index, 'ed25519', self.secrets[index],
                            block.block_number, block.headerhash, round_number)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            return self.manager.on_vote(vote)

    def _precommit(self, index, block):
        vote = make_vote('v%d' % index, 'ed25519', self.secrets[index],
                         block.block_number, block.headerhash)
        with patch('qsc.core.finality.verify_vote', return_value=True):
            return self.manager.on_vote(vote)

    def test_cross_round_prevotes_do_not_form_a_quorum(self):
        self.manager._prevotes = {
            (1, 1, self.block_a.headerhash): {'v0', 'v1'},
            (1, 2, self.block_a.headerhash): {'v2', 'v3'},
        }
        self.assertEqual({'v0', 'v1'},
                         self.manager._prevote_signers(1, self.block_a.headerhash,
                                                       round_number=1))
        self.assertEqual({'v2', 'v3'},
                         self.manager._prevote_signers(1, self.block_a.headerhash,
                                                       round_number=2))

    def test_precommitted_validator_is_excluded_from_other_block_quorum(self):
        self.manager._prevotes = {
            (1, 1, self.block_a.headerhash): {'v0', 'v1', 'v2'},
        }
        self.manager._votes = {(1, self.block_b.headerhash): {'v2'}}
        signers = self.manager._prevote_signers(1, self.block_a.headerhash,
                                                round_number=1)
        self.assertNotIn('v2', signers)
        self.assertEqual({'v0', 'v1'}, signers)

    def test_two_two_precommit_split_recovers_to_higher_hash(self):
        with patch.object(finality.ntp, 'getTime', return_value=2000), \
                patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self._precommit(0, self.block_a))
            self.assertTrue(self._precommit(1, self.block_a))
            self.assertTrue(self._precommit(2, self.block_b))
            self.assertTrue(self._precommit(3, self.block_b))
            self.assertEqual(self.block_b.headerhash,
                             self.manager._split_recovery_hash(1))
            self.manager._last_voted = (1, self.block_a.headerhash)
            self.manager._last_voted_height = 1
            self.manager._last_voted_round = 0
            self.manager._lock = (1, self.block_a.headerhash, 0)
            vote = self.manager.vote_tip(self.block_b)
            self.assertIsNotNone(vote)
            self.assertEqual(finality.PREVOTE_PHASE, int(vote.phase))
            self.assertEqual(self.block_b.headerhash, bytes(vote.headerhash))
            round_number = int(vote.round)
            self.assertTrue(self._prevote(1, self.block_b, round_number))
            self.assertTrue(self._prevote(2, self.block_b, round_number))
        self.assertEqual(self.block_b.headerhash, bytes(self.manager._last_voted[1]))
        self.assertEqual(self.block_b.headerhash, self.manager._lock[1])
        self.assertEqual(self.block_b.headerhash, self.chain.finalized[1])


class TestStaleProposalDrop(TestCase):
    def test_miner_marks_proposal_stale_when_round_moved(self):
        miner = Miner.__new__(Miner)
        parent = SimpleNamespace(block_number=1, headerhash=b'p' * 32)
        miner._chain_manager = Mock()
        miner._chain_manager.get_block.return_value = parent
        miner._current_round = Mock(return_value=2)
        block = SimpleNamespace(prev_headerhash=parent.headerhash,
                                blockheader=SimpleNamespace(block_number=2,
                                                            round_number=1))
        self.assertTrue(miner._proposal_stale(block))
        miner._current_round.return_value = 1
        self.assertFalse(miner._proposal_stale(block))

    def test_broadcast_skips_stale_local_proposal(self):
        processor = BlockProcessor.__new__(BlockProcessor)
        processor.sync_state = SimpleNamespace(state=Mock())
        from qsc.core.ESyncState import ESyncState
        processor.sync_state.state = ESyncState.synced
        processor.p2p_factory = Mock()
        processor.miner = Mock()
        processor.miner._proposal_stale.return_value = True
        block = SimpleNamespace(block_number=2, headerhash=b'b' * 32,
                                _qsc_local_proposal=True)
        processor.broadcast_block(block)
        processor.p2p_factory.broadcast_block.assert_not_called()


class TestDownloadMismatch(TestCase):
    def test_first_mismatch_aborts_download_without_ban(self):
        factory = P2PFactory.__new__(P2PFactory)
        factory._download_header_mismatches = {}
        factory._block_download = SimpleNamespace(next_apply=1, end_block=2)
        factory._target_node_header_hash = qsc_pb2.NodeHeaderHash(
            block_number=1, headerhashes=[b'\x11' * 32])
        source = Mock(peer=SimpleNamespace(ip='1.1.1.1'))
        source.peer_manager = Mock()
        factory._target_channel = source
        factory._qsc_node = Mock()
        factory._chain_manager = Mock(height=5)
        factory.is_syncing_finished = Mock(return_value=True)
        factory.block_processor = SimpleNamespace(last_pb_time=0)
        block = Mock(block_number=1, headerhash=b'\x22' * 32)
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=1):
            for _ in range(2):
                factory.block_received(source, block)
        source.peer_manager.ban_channel.assert_not_called()
        self.assertEqual(2, factory.is_syncing_finished.call_count)
        with patch('qsc.core.p2p.p2pfactory.ntp.getTime', return_value=1):
            factory.block_received(source, block)
        factory._qsc_node.peer_manager.ban_channel.assert_called_once_with(source)


class TestStaleHandshake(TestCase):
    def test_stale_hello_raises_stale_error(self):
        import tempfile, os
        directory = tempfile.mkdtemp()
        alice = load_or_create_identity(os.path.join(directory, 'a.json'))
        bob = load_or_create_identity(os.path.join(directory, 'b.json'))
        h_alice = PQHandshake(alice)
        h_bob = PQHandshake(bob)
        h_alice.make_hello()
        hello_b = h_bob.make_hello()
        hello_b.timestamp = 1
        with self.assertRaises(PQHandshakeStaleError):
            h_alice.process_hello(hello_b)

    def test_stale_handshake_drops_connection_without_ban(self):
        channel = P2PProtocol()
        channel.transport = Mock()
        channel.transport.getPeer.return_value = Host('127.0.0.2', '9000')
        channel.transport.getHost.return_value = Host('127.0.0.1', '9000')
        channel._pq_pending = True
        channel._pq_secure = False
        channel._pq_timer = None
        channel._pq_handshake = Mock()
        channel._pq_handshake.process_hello.side_effect = PQHandshakeStaleError('old')
        channel.factory = Mock()
        channel.factory._qsc_node.peer_manager = Mock()
        channel.loseConnection = Mock()
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PQH,
            pqHello=qsclegacy_pb2.PQHello())
        channel._handle_pq_message(message)
        channel.factory._qsc_node.peer_manager.ban_channel.assert_not_called()
        channel.loseConnection.assert_called_once_with()


class TestLivenessPenaltyFix(TestCase):
    def test_penalty_cap_and_eviction_buffer_activate_at_10950(self):
        floor = pos.MIN_STAKE_100K
        before = pos.LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT - 1
        at = pos.LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT
        self.assertEqual(floor // 10,
                         pos.liveness_penalty(1, floor, height=before))
        self.assertEqual(floor // 5,
                         pos.liveness_penalty(70, floor, height=at))
        self.assertEqual(floor, pos.eligibility_min_stake_at(before))
        self.assertEqual(floor // 2, pos.eligibility_min_stake_at(at))


class TestFinalizedSiblingSwitch(TestCase):
    def test_set_finalized_switches_to_stored_sibling(self):
        manager = ChainManager.__new__(ChainManager)
        manager.lock = threading.RLock()
        manager._finality_height = 0
        manager._finality_hash = None
        block_a = SimpleNamespace(block_number=5, headerhash=b'\xaa' * 32)
        block_b = SimpleNamespace(block_number=5, headerhash=b'\xbb' * 32)
        manager.get_block_by_number = Mock(return_value=block_a)
        manager.get_block = Mock(
            side_effect=lambda h: block_b if bytes(h) == block_b.headerhash else None)
        manager._state = Mock()

        def recover(block, fork_state):
            manager.get_block_by_number = Mock(return_value=block_b)
            return True

        manager._fork_recovery = Mock(side_effect=recover)
        manager._persist_finality = Mock()
        self.assertTrue(manager.set_finalized(5, block_b.headerhash))
        self.assertEqual(block_b.headerhash, manager._finality_hash)
        manager._fork_recovery.assert_called_once()
