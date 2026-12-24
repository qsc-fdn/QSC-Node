# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import shutil
import tempfile
from collections import namedtuple
from unittest import TestCase

from unittest.mock import Mock, patch, MagicMock
from qsc.crypto.qrllib_compat import hstr2bin, bin2hstr

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.p2p import p2pPeerManager
from qsc.core.p2p.p2pfactory import P2PFactory, p2p_msg_priority
from qsc.core.p2p.p2pprotocol import P2PProtocol
from qsc.core.p2p.pq_handshake import PQChannel, PQHandshake, PQHandshakeError, load_or_create_identity
from qsc.core.qrlnode import QRLNode
from qsc.generated import qsclegacy_pb2
from tests.misc.helper import replacement_getTime

logger.initialize_default()

Host = namedtuple('Host', ['host', 'port'])


# FIXME: These tests will soon be removed
class TestP2PProtocol(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestP2PProtocol, self).__init__(*args, **kwargs)

    def setUp(self):
        with patch('qsc.core.misc.ntp.getTime', new=replacement_getTime):
            self.channel = P2PProtocol()

        self.channel._observable = Mock()

        self.channel.factory = Mock(autospec=P2PFactory)
        self.channel.factory.p2p_msg_priority = p2p_msg_priority
        self.channel.factory._qsc_node = Mock(autospec=QRLNode)
        self.channel.factory._qsc_node.peer_manager = Mock(autospec=p2pPeerManager)
        self.channel.factory._qsc_node.peer_manager.is_banned = MagicMock(return_value=False)
        self.channel.factory._qsc_node.peer_manager.trusted_addresses = MagicMock(return_value=[])

        sample_peer_1 = Host('127.0.0.2', '9000')
        sample_host = Host('127.0.0.1', '9000')
        attrs = {'getPeer.return_value': sample_peer_1, 'getHost.return_value': sample_host}
        self.channel.transport = Mock(**attrs)

    def tearDown(self):
        del self.channel

    def test_addr_remote_works(self):
        """
        This is more to ensure that the transport is mocked correctly.
        """
        self.assertEqual('127.0.0.2:9000', self.channel.peer.full_address)

    def test_addr_local_works(self):
        """
        This is more to ensure that the transport is mocked correctly.
        """
        self.assertEqual('127.0.0.1:9000', self.channel.host.full_address)

    @patch.object(config.user, 'p2p_pq_required', False)
    @patch('qsc.core.misc.ntp.getTime')
    def test_connectionMade_behavior(self, getTime):
        """
        When connectionMade, the Managers (Observers) must be informed once, and peer list, version request messages
        must be in the outgoing message queue.
        ntp.getTime() is patched everywhere, not just in p2pprotocol, because OutgoingMessage uses it too.
        """
        self.channel.factory.get_connected_peer_addrs.return_value = {'127.0.0.2:9000'}

        getTime.return_value = 1525078652.9991353
        self.channel.connectionMade()

        # Managers were notified
        self.channel.p2pchain_manager.new_channel.assert_called_once_with(self.channel)
        self.channel.peer_manager.new_channel.assert_called_once_with(self.channel)
        self.channel.tx_manager.new_channel.assert_called_once_with(self.channel)

        # send_peer_list and send_version_request messages should be in the outgoing queue.
        self.assertEqual(self.channel.outgoing_queue.unfinished_tasks, 2)

    def test_send_next_drops_message_when_secure_channel_is_gone(self):
        self.channel._pq_secure = True
        self.channel._pq_channel = None
        self.channel.out_counter = 0
        self.channel.bytes_sent = 0
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.VE,
            veData=qsclegacy_pb2.VEData(version='test'))
        self.channel.send(message)

    def test_connectionLost_behavior(self):
        """
        When connectionLost, peer_manager (an Observer) is notified. (why not other Observers?)
        """
        self.channel.connectionLost()
        self.channel.peer_manager.remove_channel.assert_called_once_with(self.channel)

    def _pq_client_server(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        alice = PQHandshake(load_or_create_identity(os.path.join(directory, 'alice.json')))
        bob = PQHandshake(load_or_create_identity(os.path.join(directory, 'bob.json')))
        hello_a = alice.make_hello()
        hello_b = bob.make_hello()
        ack_a = alice.process_hello(hello_b)
        ack_b = bob.process_hello(hello_a)
        if alice.is_client:
            return alice, bob, ack_b
        return bob, alice, ack_a

    def test_dataReceived_processes_ack_and_encrypted_frame_in_same_packet(self):
        client, server, ack = self._pq_client_server()
        self.channel.factory._qsc_node.peer_manager.trusted_addresses = []
        self.channel._pq_handshake = client
        self.channel._pq_pending = True
        server_channel = PQChannel(server._send_key, server._receive_key, server.is_client)
        version = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.VE,
            veData=qsclegacy_pb2.VEData(version='test'))
        encrypted = server_channel.encrypt(P2PProtocol._wrap_message(version))
        ack_message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PQHA, pqHelloAck=ack)
        self.channel.dataReceived(P2PProtocol._wrap_message(ack_message) + encrypted)
        self.assertTrue(self.channel._pq_secure)
        notified = [call.args[0] for call in self.channel._observable.notify.call_args_list]
        self.assertIn(qsclegacy_pb2.LegacyMessage.VE, [message.func_name for message in notified])
        self.channel.peer_manager.ban_channel.assert_not_called()

    def test_send_pq_message_counts_bytes_sent(self):
        hello = qsclegacy_pb2.PQHello(nonce=b'1234567890abcdef')
        expected = P2PProtocol._wrap_message(
            qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.PQH,
                                        pqHello=hello))
        self.channel._send_pq_message(qsclegacy_pb2.LegacyMessage.PQH, hello)
        self.channel.transport.write.assert_called_once_with(expected)
        self.assertEqual(len(expected), self.channel.bytes_sent)

    def test_secure_authentication_failure_bans_channel(self):
        self.channel._pq_secure = True
        self.channel._pq_channel = Mock()
        self.channel._pq_channel.decrypt_frames.side_effect = PQHandshakeError('bad tag')
        self.channel.dataReceived(b'1234')
        self.channel.peer_manager.ban_channel.assert_called_once_with(self.channel)

    def test_duplicate_secure_channel_drops_frames_without_crashing(self):
        """A duplicate refused registration must not be parsed as plaintext.

        register_secure_connection refuses the duplicate it is closing before a
        PQChannel exists, leaving _pq_secure true with _pq_channel None. Frames
        still in flight used to raise AttributeError in the reactor, which took
        the node's API down with the connection.
        """
        self.channel._pq_secure = True
        self.channel._pq_channel = None
        self.channel.dataReceived(b'\x00\x00\x00\x08\x08\x13\xaa\x01\x03\x08\x84\x01')
        self.channel.peer_manager.ban_channel.assert_not_called()
        self.assertEqual(self.channel._buffer, b'')
        self.assertEqual(self.channel._pq_encrypted_buffer, b'')

    def test_secure_send_encrypts_outgoing_bytes(self):
        self.channel._pq_secure = True
        self.channel._pq_channel = Mock()
        self.channel._pq_channel.encrypt.return_value = b'ciphertext'
        self.channel.send_version_request()
        self.channel.transport.write.assert_called_with(b'ciphertext')

    @patch('qsc.core.p2p.p2pprotocol.logger', autospec=True)
    def test_pq_fallback_required_drops_channel_without_plaintext(self, _logger):
        """A peer that does not negotiate PQ must not get a plaintext session.

        The connection is dropped rather than banned: a ban lasts ban_minutes,
        which used to lock a restarted peer out of the mesh long after it was
        healthy again. What matters is that no plaintext fallback happens.
        """
        self.channel._pq_pending = True
        self.channel._pq_secure = False
        with patch.object(config.user, 'p2p_pq_required', True), \
                patch.object(self.channel, 'loseConnection') as lose_connection:
            self.channel._pq_fallback()
        lose_connection.assert_called_once_with()
        self.channel.peer_manager.ban_channel.assert_not_called()
        # Still pending and still insecure: _finish_pq(False) was never reached.
        self.assertTrue(self.channel._pq_pending)
        self.assertFalse(self.channel._pq_secure)

    @patch('qsc.core.p2p.p2pprotocol.logger', autospec=True)
    def test_pq_fallback_optional_switches_to_plaintext(self, _logger):
        self.channel.factory._qsc_node.peer_manager.trusted_addresses = []
        self.channel._pq_pending = True
        with patch.object(config.user, 'p2p_pq_required', False):
            self.channel._pq_fallback()
        self.assertFalse(self.channel._pq_pending)
        self.assertFalse(self.channel._pq_secure)

    @patch('qsc.core.misc.ntp.getTime')
    def test_dataReceived_normal_message(self, getTime):
        """
        Ensure that dataReceived works as expected with a normal message.
        """
        getTime.return_value = 1525078652.9991353
        data = b'\x00\x00\x00\x80\x08\x01"|\n\x0e66.175.217.203\n\x0e138.195.214.85\n\r35.177.72.178\n\x0e173.249.22.240\n\x0c2.238.131.20\n\r77.64.144.198\n\r34.208.138.15\n\x0f144.202.107.148\x00\x00\x00\x00'  # noqa
        self.channel.dataReceived(data)

        # Twisted transport should have received acknowledgement message to send out
        acknowledgement_bytes = b'\x00\x00\x00\x08\x08\x13\xaa\x01\x03\x08\x84\x01'
        self.channel.transport.write.assert_called_once_with(acknowledgement_bytes)

    @patch('qsc.core.misc.ntp.getTime')
    @patch('qsc.core.p2p.p2pprotocol.logger', autospec=True)
    @patch('qsc.core.p2p.p2pprotocol.config.dev', autospec=True)
    def test_dataReceived_too_big(self, config_dev, logger, getTime):
        """
        Normally the buffer size upper limit is 10MB. But we're going to patch it smaller here.
        """
        config_dev.max_bytes_out = 10
        config_dev.trust_min_msgcount = 10
        config_dev.reserved_quota = 10
        getTime.return_value = 1525078652.9991353
        acknowledgement_bytes = b'\x00\x00\x00\x08\x08\x13\xaa\x01\x03\x08\x88\x01'
        self.channel._buffer = 10 * acknowledgement_bytes
        self.channel.dataReceived(acknowledgement_bytes)
        self.channel.transport.loseConnection.assert_called()

    @patch('qsc.core.misc.ntp.getTime')
    def test_dataReceived_spam_ban_peer(self, getTime):
        getTime.return_value = 1525078652.9991353
        self.channel.rate_limit = 2
        acknowledgement_bytes = b'\x00\x00\x00\x08\x08\x13\xaa\x01\x03\x08\x88\x01'
        self.channel._buffer = 10 * acknowledgement_bytes
        self.channel.dataReceived(acknowledgement_bytes)
        self.channel.peer_manager.ban_channel.assert_called_with(self.channel)

    @patch('qsc.core.misc.ntp.getTime')
    def test_send_version_request(self, getTime):
        getTime.return_value = 1525078652.9991353
        version_request = b'\x00\x00\x00\x02\x1a\x00'
        self.channel.send_version_request()
        self.channel.transport.write.assert_called_with(version_request)

    @patch('qsc.core.misc.ntp.getTime')
    def test_send_sync(self, getTime):
        getTime.return_value = 1525078652.9991353
        self.channel.send_sync(synced=True)
        synced = b'\x00\x00\x00\r\x08\x10\x92\x01\x08\n\x06Synced'
        self.channel.transport.write.assert_called_with(synced)

        self.channel.send_sync(synced=False)
        unsynced = b'\x00\x00\x00\x05\x08\x10\x92\x01\x00'
        self.channel.transport.write.assert_called_with(unsynced)

    @patch('qsc.core.misc.ntp.getTime')
    def test_send_fetch_block(self, getTime):
        getTime.return_value = 1525078652.9991353
        block_request = b'\x00\x00\x00\x06\x08\x06B\x02\x08\x01'
        self.channel.send_fetch_block(1)
        self.channel.transport.write.assert_called_with(block_request)

    @patch('qsc.core.misc.ntp.getTime')
    def test_get_headerhash_list(self, getTime):
        getTime.return_value = 1525078652.9991353
        get_headerhash_request = b'\x00\x00\x00\x05\x08\x12\xa2\x01\x00'
        self.channel.send_get_headerhash_list(1)
        self.channel.transport.write.assert_called_with(get_headerhash_request)

    def test_get_headerhash_list_subtracts_reorg_limit_once(self):
        self.channel.send = Mock()
        with patch('qsc.core.p2p.p2pprotocol.config.dev', autospec=True) as m_dev:
            m_dev.reorg_limit = 5
            self.channel.send_get_headerhash_list(12)
        msg = self.channel.send.call_args[0][0]
        self.assertEqual(7, msg.nodeHeaderHash.block_number)

    def test_parse_buffer_works(self):
        self.channel._buffer = bytes(hstr2bin('000000191a170a0776657273696f6e120c67656e657369735f68617368' +
                                              '000000191a170a0776657273696f6e120c67656e657369735f68617368'))
        messages = self.channel._parse_buffer([0])
        self.assertEqual(2, len(list(messages)))

    def test_parse_buffer_consumes_frame_before_yield(self):
        frame = bytes(hstr2bin('000000191a170a0776657273696f6e120c67656e657369735f68617368'))
        self.channel._buffer = frame + frame
        messages = self.channel._parse_buffer([0])
        next(messages)
        self.assertEqual(frame, self.channel._buffer)

    @patch('qsc.core.p2p.p2pprotocol.logger', autospec=True)
    def test_parse_buffer_invalid_data(self, logger):
        self.channel._buffer = bytes(hstr2bin('0000000000000000000000000000000000000000000000000000000000' +
                                              '1111111111111111111111111111111111111111111111111111111111'))

        messages = self.channel._parse_buffer([0])
        messages_list = list(messages)
        self.assertEqual(0, len(messages_list))
        logger.warning.assert_called_with("Problem parsing message. Banning+Dropping connection")

    def test_wrap_message_works(self):
        veData = qsclegacy_pb2.VEData(version="version", genesis_prev_hash=b'genesis_hash')
        msg = qsclegacy_pb2.LegacyMessage(func_name=qsclegacy_pb2.LegacyMessage.VE, veData=veData)
        self.assertEqual('000000191a170a0776657273696f6e120c67656e657369735f68617368',
                         bin2hstr(P2PProtocol._wrap_message(msg)))