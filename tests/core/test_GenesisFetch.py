import os
import struct
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config
from qsc.core.genesis_fetch import (GenesisFetchError, MAX_FRAME_BYTES, _iter_messages,
                                    _wrap_message, cache_genesis_block, fetch_genesis_block,
                                    parse_peer, verify_genesis_block)
from qsc.generated import qsclegacy_pb2


class TestGenesisFetchHelpers(TestCase):
    def test_wrap_message_rejects_empty(self):
        with self.assertRaises(GenesisFetchError):
            _wrap_message(qsclegacy_pb2.LegacyMessage())

    def test_wrap_and_iter_messages(self):
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PONG)
        wrapped = _wrap_message(message)
        messages, tail = _iter_messages(wrapped)
        self.assertEqual(1, len(messages))
        self.assertEqual(b'', tail)
        self.assertEqual(qsclegacy_pb2.LegacyMessage.PONG, messages[0].func_name)

    def test_iter_messages_keeps_partial_frame(self):
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PONG)
        wrapped = _wrap_message(message)
        messages, tail = _iter_messages(wrapped[:-1])
        self.assertEqual([], messages)
        self.assertEqual(wrapped[:-1], tail)

    def test_iter_messages_limit_stops_parsing(self):
        message = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PONG)
        wrapped = _wrap_message(message)
        messages, tail = _iter_messages(wrapped + b'ciphertext', limit=1)
        self.assertEqual(1, len(messages))
        self.assertEqual(b'ciphertext', tail)

    def test_iter_messages_rejects_bad_frame_lengths(self):
        for size in (0, MAX_FRAME_BYTES + 1):
            with self.assertRaises(GenesisFetchError):
                _iter_messages(struct.pack('>L', size) + b'x')

    def test_parse_peer(self):
        self.assertEqual(('host', 8000), parse_peer('host:8000'))
        self.assertEqual(('::1', 8000), parse_peer('[::1]:8000'))
        self.assertEqual(('host', int(config.user.p2p_public_port)),
                         parse_peer('host'))
        with self.assertRaises(GenesisFetchError):
            parse_peer('   ')
        with self.assertRaises(GenesisFetchError):
            parse_peer('host:notaport')

    def test_fetch_requires_peer(self):
        with self.assertRaises(GenesisFetchError):
            fetch_genesis_block([])
        with self.assertRaises(GenesisFetchError):
            fetch_genesis_block(['   '])

    def test_cache_genesis_block_writes_atomically(self):
        pb = qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PONG)
        block = SimpleNamespace(pbdata=pb)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'nested', 'genesis.pb')
            self.assertEqual(path, cache_genesis_block(block, path))
            with open(path, 'rb') as infile:
                self.assertEqual(pb.SerializeToString(deterministic=True), infile.read())

    def test_cache_genesis_block_removes_temporary_file_on_error(self):
        block = SimpleNamespace(pbdata=Mock(SerializeToString=Mock(side_effect=RuntimeError('x'))))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'genesis.pb')
            with self.assertRaises(RuntimeError):
                cache_genesis_block(block, path)
            self.assertEqual([], os.listdir(tmp))


class TestVerifyGenesisBlock(TestCase):
    def _block(self, headerhash=b'\x11' * 32, computed=None, prev=b'\x22' * 32,
               root=b'\x33' * 32):
        if computed is None:
            computed = headerhash
        header = SimpleNamespace(
            generate_headerhash=Mock(return_value=computed),
            pbdata=SimpleNamespace(hash_header_prev=prev, state_root=root))
        return SimpleNamespace(block_number=0, headerhash=headerhash,
                               blockheader=header, pbdata=Mock())

    def test_rejects_non_genesis_block(self):
        block = self._block()
        block.block_number = 1
        with patch('qsc.core.Block.Block', return_value=block):
            with self.assertRaises(GenesisFetchError):
                verify_genesis_block(Mock())

    def test_rejects_unknown_network(self):
        block = self._block()
        with patch('qsc.core.Block.Block', return_value=block):
            with self.assertRaises(GenesisFetchError):
                verify_genesis_block(Mock(), network_type='unknown-network')

    def test_accepts_matching_genesis(self):
        expected = config.genesis_header_hashes['mainnet']
        prev = config.user.genesis_prev_headerhash
        block = self._block(headerhash=expected, prev=prev, root=b'\x33' * 32)
        with patch('qsc.core.Block.Block', return_value=block), \
                patch('qsc.core.genesis_state.compute_genesis_state_root',
                      return_value=b'\x33' * 32):
            self.assertIs(block, verify_genesis_block(Mock(), 'mainnet'))

    def test_rejects_hash_mismatch(self):
        block = self._block(headerhash=b'\x00' * 32, computed=b'\x00' * 32)
        with patch('qsc.core.Block.Block', return_value=block):
            with self.assertRaises(GenesisFetchError):
                verify_genesis_block(Mock(), 'mainnet')

    def test_rejects_previous_hash_mismatch(self):
        expected = config.genesis_header_hashes['mainnet']
        block = self._block(headerhash=expected, prev=b'\x99' * 32)
        with patch('qsc.core.Block.Block', return_value=block):
            with self.assertRaises(GenesisFetchError):
                verify_genesis_block(Mock(), 'mainnet')

    def test_rejects_state_root_mismatch(self):
        expected = config.genesis_header_hashes['mainnet']
        block = self._block(headerhash=expected,
                            prev=config.user.genesis_prev_headerhash,
                            root=b'\x44' * 32)
        with patch('qsc.core.Block.Block', return_value=block), \
                patch('qsc.core.genesis_state.compute_genesis_state_root',
                      return_value=b'\x33' * 32):
            with self.assertRaises(GenesisFetchError):
                verify_genesis_block(Mock(), 'mainnet')
