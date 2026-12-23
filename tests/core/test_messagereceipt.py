# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import ipaddress
from unittest import TestCase

from qsc.crypto.qrllib_compat import str2bin
from qsc.core import config
from qsc.core.misc import logger
from qsc.core.messagereceipt import MessageReceipt
from qsc.generated.qsclegacy_pb2 import LegacyMessage

logger.initialize_default()


class TestMessageReceipt(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestMessageReceipt, self).__init__(*args, **kwargs)

    def test_create(self):
        mr = MessageReceipt()
        self.assertIsNotNone(mr)
        self.assertEqual(mr.allowed_types, [LegacyMessage.TX,
                                            LegacyMessage.LT,
                                            LegacyMessage.EPH,
                                            LegacyMessage.BK,
                                            LegacyMessage.MT,
                                            LegacyMessage.TK,
                                            LegacyMessage.TT,
                                            LegacyMessage.SL,
                                            LegacyMessage.MC,
                                            LegacyMessage.MS,
                                            LegacyMessage.MV,
                                            LegacyMessage.CB,
                                            LegacyMessage.FINALITY])

    def test_register(self):
        mr = MessageReceipt()

        msg_hash = str2bin("asdf")
        msg_obj = [1, 2, 3, 4]
        msg_type = mr.allowed_types[0]

        mr.register(msg_type, msg_hash, msg_obj)

    def test_add_contains_remove(self):
        mr = MessageReceipt()

        msg_hash = str2bin("hash_valid")
        msg_obj = [1, 2, 3, 4]
        msg_type = mr.allowed_types[0]
        peer = '127.0.0.1'

        mr.register(msg_type, msg_hash, msg_obj)
        mr.add_peer(msg_hash, msg_type, peer)

        self.assertTrue(mr.contains(msg_hash, msg_type))
        self.assertFalse(mr.contains(b'hash_invalid', msg_type))

    def test_add_peer(self):
        mr = MessageReceipt()

        msg_type = mr.allowed_types[0]
        initial_ip_addr = '127.0.0.1'
        peer = ipaddress.ip_address(initial_ip_addr)

        # Keep adding msg_hash upto maximum size limit
        for i in range(config.dev.message_q_size):
            msg_hash = str(i).encode()
            mr.add_peer(msg_hash, msg_type, peer)
            self.assertEqual(len(mr._requested_hash._msg_hash_msg_request), i + 1)
            self.assertEqual(len(mr._requested_hash._msg_hash_msg_request[msg_hash].peers_connection_list), 1)
            self.assertEqual(mr._requested_hash._msg_hash_msg_request[msg_hash].peers_connection_list[0], peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash), 1)
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request), config.dev.message_q_size)

        self.assertIn(peer, mr._requested_hash._peer_to_msg_hash)
        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), config.dev.message_q_size)
        self.assertEqual(b'0', mr._requested_hash._peer_to_msg_hash[peer][0])

        # adding new msg_hash beyond size limit
        msg_hash = str(config.dev.message_q_size).encode()
        mr.add_peer(msg_hash, msg_type, peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), config.dev.message_q_size)
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request), config.dev.message_q_size)
        self.assertNotIn(b'0', mr._requested_hash._peer_to_msg_hash[peer])
        self.assertEqual(str(config.dev.message_q_size).encode(), mr._requested_hash._peer_to_msg_hash[peer][config.dev.message_q_size - 1])
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request[msg_hash].peers_connection_list), 1)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[msg_hash].peers_connection_list[0], peer)

    def test_add_peer_same_msg_hash(self):
        '''
        Adding same message hash to a peer should bring message hash to the
        last position of the list.
        '''
        mr = MessageReceipt()
        target_size = 5

        msg_type = mr.allowed_types[0]
        initial_ip_addr = '127.0.0.1'
        peer = ipaddress.ip_address(initial_ip_addr)
        peer2 = peer + 1

        # Keep adding msg_hash upto maximum size limit
        for i in range(target_size):
            mr.add_peer(str(i).encode(), msg_type, peer)

        self.assertIn(peer, mr._requested_hash._peer_to_msg_hash)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), target_size)
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request), target_size)
        self.assertEqual(b'0', mr._requested_hash._peer_to_msg_hash[peer][0])
        self.assertIn(b'0', mr._requested_hash._msg_hash_msg_request)
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list), 1)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list[0], peer)

        mr.add_peer(b'0', msg_type, peer2)

        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list), 2)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list[0], peer)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list[1], peer2)

        # adding existing msg_hash with existing peer
        mr.add_peer(b'0', msg_type, peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), target_size)
        self.assertEqual(b'1', mr._requested_hash._peer_to_msg_hash[peer][0])
        self.assertEqual(b'0', mr._requested_hash._peer_to_msg_hash[peer][target_size - 1])
        self.assertIn(b'0', mr._requested_hash._msg_hash_msg_request)
        self.assertEqual(len(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list), 2)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list[0], peer)
        self.assertEqual(mr._requested_hash._msg_hash_msg_request[b'0'].peers_connection_list[1], peer2)

    def test_add_peer_same_msg_hash_2(self):
        '''
        Adding same message hash to a peer should bring message hash to the
        last position of the list.
        '''
        mr = MessageReceipt()
        target_size = 5

        msg_type = mr.allowed_types[0]
        initial_ip_addr = '127.0.0.1'
        peer = ipaddress.ip_address(initial_ip_addr)

        # Keep adding msg_hash upto maximum size limit
        for i in range(target_size):
            mr.add_peer(str(i).encode(), msg_type, peer)

        self.assertIn(peer, mr._requested_hash._peer_to_msg_hash)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), target_size)
        self.assertEqual(b'1', mr._requested_hash._peer_to_msg_hash[peer][1])

        # adding new msg_hash beyond size limit
        mr.add_peer(b'1', msg_type, peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), target_size)
        self.assertEqual(b'2', mr._requested_hash._peer_to_msg_hash[peer][1])
        self.assertEqual(b'1', mr._requested_hash._peer_to_msg_hash[peer][target_size - 1])

    def test_remove_peer(self):
        mr = MessageReceipt()

        msg_type = mr.allowed_types[0]
        initial_ip_addr = '127.0.0.1'
        peer = ipaddress.ip_address(initial_ip_addr)

        # Keep adding msg_hash upto maximum size limit
        for i in range(config.dev.message_q_size):
            mr.add_peer(str(i).encode(), msg_type, peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash), 1)
        self.assertIn(peer, mr._requested_hash._peer_to_msg_hash)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), config.dev.message_q_size)
        self.assertEqual(b'0', mr._requested_hash._peer_to_msg_hash[peer][0])

        # adding new msg_hash beyond size limit
        mr.add_peer(str(config.dev.message_q_size).encode(), msg_type, peer)

        self.assertEqual(len(mr._requested_hash._peer_to_msg_hash[peer]), config.dev.message_q_size)
        self.assertNotIn(b'0', mr._requested_hash._peer_to_msg_hash[peer])
        self.assertEqual(str(config.dev.message_q_size).encode(), mr._requested_hash._peer_to_msg_hash[peer][config.dev.message_q_size - 1])

    def test_contains(self):
        mr = MessageReceipt()

        msg_hash = str2bin("hash_valid")
        msg_obj = [1, 2, 3, 4]
        msg_type = mr.allowed_types[0]

        mr.register(msg_type, msg_hash, msg_obj)
        self.assertTrue(mr.contains(msg_hash, msg_type))

    def test_register_overflow(self):
        mr = MessageReceipt()

        msg_obj = [1, 2, 3, 4]
        msg_type = mr.allowed_types[0]

        config.dev.message_q_size = 4

        for i in range(config.dev.message_q_size * 2):
            msg_hash = str2bin(str(i))
            mr.register(msg_type, msg_hash, msg_obj)

        self.assertEqual(len(mr._hash_msg), config.dev.message_q_size)

class TestMessageReceiptExtra(TestCase):
    def test_get_returns_typed_message(self):
        from qsc.generated import qsc_pb2
        mr = MessageReceipt()
        msg_hash = b'h1'
        tx = qsc_pb2.Transaction()
        mr.register(LegacyMessage.TX, msg_hash, tx)
        message = mr.get(LegacyMessage.TX, msg_hash)
        self.assertIsNotNone(message)
        self.assertEqual(LegacyMessage.TX, message.func_name)
        self.assertIsNone(mr.get(LegacyMessage.BK, msg_hash))
        self.assertIsNone(mr.get(LegacyMessage.TX, b'missing'))

    def test_deregister_and_remove_hash(self):
        mr = MessageReceipt()
        msg_hash = b'h2'
        msg_type = LegacyMessage.TX
        peer = '127.0.0.1'
        mr.register(msg_type, msg_hash, [1, 2, 3])
        mr.add_peer(msg_hash, msg_type, peer)
        mr.deregister(msg_hash, msg_type)
        self.assertFalse(mr.contains(msg_hash, msg_type))
        # Removing an unknown message hash or peer must be harmless.
        mr.remove_hash(b'unknown', peer)
        mr.deregister(b'unknown', msg_type)
        mr.remove_peer('127.0.0.2')

    def test_add_peer_filters_disallowed_message_type(self):
        mr = MessageReceipt()
        mr.add_peer(b'h3', LegacyMessage.VE, '127.0.0.1')
        self.assertIsNone(mr.get_msg_request(b'h3'))

    def test_is_requested_tracks_peer_and_drops_on_miss(self):
        mr = MessageReceipt()
        msg_type = LegacyMessage.TX
        msg_hash = b'h4'
        peer = '127.0.0.1'
        other = '127.0.0.2'
        mr.add_peer(msg_hash, msg_type, peer)
        self.assertTrue(mr.isRequested(msg_hash, peer))
        self.assertFalse(mr.isRequested(msg_hash, other))
        self.assertTrue(mr.isRequested(msg_hash, peer))
        mr.remove_peer(peer)
        self.assertIsNone(mr.get_msg_request(msg_hash))

    def test_is_requested_uses_block_params(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        mr = MessageReceipt()
        msg_type = LegacyMessage.TX
        msg_hash = b'h5'
        params = SimpleNamespace(stake_selector=b'miner', block_number=7,
                                 prev_headerhash=b'prev', reveal_hash=b'reveal')
        mr.add_peer(msg_hash, msg_type, '127.0.0.1', params)
        block = SimpleNamespace(transactions=[object()], block_number=7,
                                prev_headerhash=b'prev', reveal_hash=b'reveal')
        with patch('qsc.core.messagereceipt.CoinBase.from_pbdata',
                   return_value=SimpleNamespace(addr_from=b'miner')):
            self.assertTrue(mr.isRequested(msg_hash, '127.0.0.1', block=block))
            self.assertFalse(mr.block_params(msg_hash, SimpleNamespace(
                transactions=[object()], block_number=8,
                prev_headerhash=b'prev', reveal_hash=b'reveal')))
            self.assertFalse(mr.block_params(msg_hash, SimpleNamespace(
                transactions=[object()], block_number=7,
                prev_headerhash=b'other', reveal_hash=b'reveal')))
            self.assertFalse(mr.block_params(msg_hash, SimpleNamespace(
                transactions=[object()], block_number=7,
                prev_headerhash=b'prev', reveal_hash=b'other')))
        self.assertFalse(mr.block_params(b'missing', block))

    def test_call_later_flag(self):
        mr = MessageReceipt()
        self.assertFalse(mr.is_callLater_active(b'h6'))
        mr.add_peer(b'h6', LegacyMessage.TX, '127.0.0.1')
        request = mr.get_msg_request(b'h6')
        self.assertFalse(mr.is_callLater_active(b'h6'))
        request.callLater = object()
        self.assertTrue(mr.is_callLater_active(b'h6'))
