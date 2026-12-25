# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.p2p.compact_block import (CompactBlockIncomplete, build_compact,
                                        compact_msg_hash, reconstruct_compact)
from qsc.core.p2p.p2pChainManager import P2PChainManager
from qsc.core.misc import ntp
from qsc.core.p2p.p2pPeerManager import P2PPeerManager
from qsc.generated import qsclegacy_pb2
from tests.misc.helper import get_alice_key, set_qsc_dir


class _EmptyPool:
    @staticmethod
    def get_pending_transactions():
        return []


class TestCompactBlock(TestCase):
    def test_round_trip_coinbase_only(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x11' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)
        self.assertEqual(compact_msg_hash(block.headerhash), compact.hash)
        rebuilt = reconstruct_compact(compact, _EmptyPool())
        self.assertEqual(block.headerhash, rebuilt.headerhash)
        self.assertEqual(1, len(rebuilt.transactions))
        self.assertEqual(block.transactions[0].transaction_hash,
                         rebuilt.transactions[0].transaction_hash)

    def test_merkle_root_mismatch_is_incomplete(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x33' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)
        compact.header.merkle_root = b'\x00' * 32
        with self.assertRaises(CompactBlockIncomplete):
            reconstruct_compact(compact, _EmptyPool())

    def test_missing_transaction_is_incomplete(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x22' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)
        compact.short_txids.append(b'\x00' * 6)
        with self.assertRaises(CompactBlockIncomplete):
            reconstruct_compact(compact, _EmptyPool())


class TestCompactLimit(TestCase):
    def test_oversized_short_id_list_falls_back(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x77' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)
        compact.short_txids.extend([b'\x00' * 6] * 20001)
        with self.assertRaises(CompactBlockIncomplete):
            reconstruct_compact(compact, _EmptyPool())


class TestPeerScoring(TestCase):
    def test_misbehavior_bans_at_threshold(self):
        with set_qsc_dir('no_data'):
            manager = P2PPeerManager()
            channel = Mock()
            channel.peer.ip = '192.0.2.10'
            channel.misbehavior_score = 0
            channel.last_misbehavior_time = 0
            manager.record_misbehavior(channel, 60, 'bad message')
            channel.loseConnection.assert_not_called()
            manager.record_misbehavior(channel, 50, 'bad message')
            self.assertEqual(110, channel.misbehavior_score)
            channel.loseConnection.assert_called_once()


    def test_handler_rebuilds_and_processes(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x33' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)

        source = Mock()
        source.factory.master_mr.isRequested.return_value = True
        source.factory.chain_height = 1
        source.factory._chain_manager.tx_pool = _EmptyPool()
        source.factory.block_processor.future_blocks = {}
        message = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.CB,
                                              cbData=compact)

        P2PChainManager().handle_compact_block(source, message)

        source.factory.block_processor.pre_block_logic.assert_called_once()
        processed = source.factory.block_processor.pre_block_logic.call_args[0][0]
        self.assertEqual(block.headerhash, processed.headerhash)
        source.factory.master_mr.register.assert_called()
        source.peer_manager.record_misbehavior.assert_not_called()

    def test_handler_falls_back_when_tx_missing(self):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x44' * 32, 0, [], alice.address, None, None, base_fee=0)
        compact = build_compact(block)
        compact.short_txids.append(b'\x99' * 6)

        source = Mock()
        source.factory.master_mr.isRequested.return_value = True
        source.factory.chain_height = 1
        source.factory._chain_manager.tx_pool = _EmptyPool()
        source.factory.block_processor.future_blocks = {}
        message = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.CB,
                                              cbData=compact)

        P2PChainManager().handle_compact_block(source, message)

        source.factory.block_processor.pre_block_logic.assert_not_called()
        source.factory.request_full_message.assert_called_once()


    def test_misbehavior_score_decays(self):
        with set_qsc_dir('no_data'):
            manager = P2PPeerManager()
            channel = Mock()
            channel.peer.ip = '192.0.2.11'
            channel.misbehavior_score = 50
            channel.last_misbehavior_time = ntp.getTime() - config.user.peer_misbehavior_decay_seconds
            manager.record_misbehavior(channel, 10, 'bad message')
            self.assertEqual(35, channel.misbehavior_score)
            channel.loseConnection.assert_not_called()


class TestRejectedBlockScoring(TestCase):
    """Only a genuinely bad block costs a peer misbehaviour points."""

    def _rejected_compact(self, duplicate, re_org_limit, finalized=0):
        alice = get_alice_key(4)
        block = Block.create(config.dev, 1, b'\x55' * 32, 0, [], alice.address,
                             None, None, base_fee=0)
        source = Mock()
        source.factory.master_mr.isRequested.return_value = True
        source.factory.chain_height = 1
        source.factory._chain_manager.tx_pool = _EmptyPool()
        source.factory._chain_manager.get_block_is_duplicate.return_value = duplicate
        source.factory._chain_manager.re_org_limit = re_org_limit
        source.factory._chain_manager.finalized_height.return_value = finalized
        source.factory.block_processor.future_blocks = {}
        source.factory.block_processor.pre_block_logic.return_value = False
        message = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.CB,
                                              cbData=build_compact(block))
        P2PChainManager().handle_compact_block(source, message)
        return source

    def test_a_duplicate_block_is_not_misbehaviour(self):
        source = self._rejected_compact(duplicate=True, re_org_limit=0)
        source.peer_manager.record_misbehavior.assert_not_called()

    def test_a_stale_block_is_not_misbehaviour(self):
        source = self._rejected_compact(duplicate=False, re_org_limit=5)
        source.peer_manager.record_misbehavior.assert_not_called()

    def test_a_block_below_finalized_height_is_not_misbehaviour(self):
        source = self._rejected_compact(duplicate=False, re_org_limit=0,
                                        finalized=10)
        source.peer_manager.record_misbehavior.assert_not_called()

    def test_an_invalid_block_still_scores_the_peer(self):
        source = self._rejected_compact(duplicate=False, re_org_limit=0)
        source.peer_manager.record_misbehavior.assert_called_once_with(
            source, 50, 'invalid compact block')
