# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core.p2p.p2pChainManager import P2PChainManager
from qsc.generated import qsclegacy_pb2


class TestFinalityVoteMessage(TestCase):
    def test_handler_delegates_to_manager(self):
        source = Mock()
        source.factory._qsc_node.finality_manager = Mock()
        source.factory._qsc_node.finality_manager.on_vote.return_value = True
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.FV,
            fvData=qsclegacy_pb2.FinalityVote(height=1, headerhash=b'\x22' * 32,
                                              key_id='v0', algorithm='ed25519',
                                              signature=b'sig'))
        P2PChainManager().handle_finality_vote(source, message)
        source.factory._qsc_node.finality_manager.on_vote.assert_called_once()
        source.factory.broadcast_finality_vote.assert_called_once_with(
            message.fvData, ignore_peer=source)

    def test_handler_does_not_gossip_rejected_vote(self):
        source = Mock()
        source.factory._qsc_node.finality_manager = Mock()
        source.factory._qsc_node.finality_manager.on_vote.return_value = False
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.FV,
            fvData=qsclegacy_pb2.FinalityVote(height=1, headerhash=b'\x22' * 32,
                                              key_id='v0', algorithm='ed25519',
                                              signature=b'sig'))
        P2PChainManager().handle_finality_vote(source, message)
        source.factory._qsc_node.finality_manager.on_vote.assert_called_once()
        source.factory.broadcast_finality_vote.assert_not_called()
