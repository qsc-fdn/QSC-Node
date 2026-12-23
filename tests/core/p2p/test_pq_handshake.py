# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import stat
import struct
import tempfile
from unittest import TestCase

from qsc.core.p2p.pq_handshake import (MAX_FRAME_SIZE, PQChannel, PQHandshake, PQHandshakeError,
                                       identity_fingerprint, load_or_create_identity)


class TestPQIdentity(TestCase):
    def test_identity_is_persisted_with_mode_0600(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, 'p2p_identity.json')
        first = load_or_create_identity(path)
        second = load_or_create_identity(path)
        self.assertEqual(first['public_key'], second['public_key'])
        self.assertEqual(first['secret_key'], second['secret_key'])
        if os.name == 'posix':  # Windows has no POSIX file modes
            self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertEqual(128, len(identity_fingerprint(first['public_key'])))


class TestPQHandshake(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.alice = load_or_create_identity(os.path.join(self.directory, 'alice.json'))
        self.bob = load_or_create_identity(os.path.join(self.directory, 'bob.json'))

    def _run_handshake(self, alice=None, bob=None):
        alice = alice or PQHandshake(self.alice)
        bob = bob or PQHandshake(self.bob)
        hello_a = alice.make_hello()
        hello_b = bob.make_hello()
        ack_a = alice.process_hello(hello_b)
        ack_b = bob.process_hello(hello_a)
        if alice.is_client:
            alice.process_ack(ack_b)
        else:
            bob.process_ack(ack_a)
        self.assertTrue(alice.complete)
        self.assertTrue(bob.complete)
        return alice, bob

    def test_handshake_derives_symmetric_channel_keys(self):
        alice, bob = self._run_handshake()
        client_handshake, server_handshake = ((alice, bob) if alice.is_client else (bob, alice))
        client = PQChannel(client_handshake._send_key, client_handshake._receive_key, True)
        server = PQChannel(server_handshake._send_key, server_handshake._receive_key, False)
        encrypted = client.encrypt(b'hello') + client.encrypt(b'world')
        frames, remainder = server.decrypt_frames(encrypted)
        self.assertEqual([b'hello', b'world'], frames)
        self.assertEqual(b'', remainder)

    def test_tampered_ciphertext_is_rejected(self):
        alice, bob = self._run_handshake()
        client_handshake, server_handshake = ((alice, bob) if alice.is_client else (bob, alice))
        client = PQChannel(client_handshake._send_key, client_handshake._receive_key, True)
        server = PQChannel(server_handshake._send_key, server_handshake._receive_key, False)
        encrypted = bytearray(client.encrypt(b'hello'))
        encrypted[-1] ^= 1
        with self.assertRaises(PQHandshakeError):
            server.decrypt_frames(bytes(encrypted))

    def test_wrong_pin_rejects_peer(self):
        bob = PQHandshake(self.bob, expected_peer_key=b'\x00' * 1793)
        hello_b = bob.make_hello()
        alice = PQHandshake(self.alice, expected_peer_key=b'\x00' * 1793)
        hello_a = alice.make_hello()
        with self.assertRaises(PQHandshakeError):
            alice.process_hello(hello_b)

    def test_tampered_hello_signature_is_rejected(self):
        alice = PQHandshake(self.alice)
        bob = PQHandshake(self.bob)
        hello_a = alice.make_hello()
        hello_b = bob.make_hello()
        hello_a.signature = b'\x00' * len(hello_a.signature)
        with self.assertRaises(PQHandshakeError):
            bob.process_hello(hello_a)

    def _channels(self):
        alice, bob = self._run_handshake()
        client_handshake, server_handshake = ((alice, bob) if alice.is_client else (bob, alice))
        client = PQChannel(client_handshake._send_key, client_handshake._receive_key, True)
        server = PQChannel(server_handshake._send_key, server_handshake._receive_key, False)
        return client, server

    def test_connection_key_matches_on_both_sides(self):
        alice, bob = self._run_handshake()
        self.assertEqual(alice.connection_key(), bob.connection_key())

    def test_partial_encrypted_frame_is_buffered(self):
        client, server = self._channels()
        encrypted = client.encrypt(b'hello')
        frames, remainder = server.decrypt_frames(encrypted[:6])
        self.assertEqual([], frames)
        self.assertEqual(encrypted[:6], remainder)
        frames, remainder = server.decrypt_frames(remainder + encrypted[6:])
        self.assertEqual([b'hello'], frames)
        self.assertEqual(b'', remainder)

    def test_invalid_encrypted_frame_length_is_rejected(self):
        _, server = self._channels()
        with self.assertRaises(PQHandshakeError):
            server.decrypt_frames(struct.pack('>L', 0))
        with self.assertRaises(PQHandshakeError):
            server.decrypt_frames(struct.pack('>L', MAX_FRAME_SIZE + 1))

    def test_replayed_encrypted_frame_is_rejected(self):
        client, server = self._channels()
        frame = client.encrypt(b'hello')
        server.decrypt_frames(frame)
        with self.assertRaises(PQHandshakeError):
            server.decrypt_frames(frame)

    def test_out_of_order_encrypted_frame_is_rejected(self):
        client, server = self._channels()
        first = client.encrypt(b'first')
        second = client.encrypt(b'second')
        with self.assertRaises(PQHandshakeError):
            server.decrypt_frames(second + first)

    def test_handshake_timestamp_outside_skew_is_rejected(self):
        alice = PQHandshake(self.alice)
        bob = PQHandshake(self.bob)
        hello_a = alice.make_hello()
        bob.make_hello()
        hello_a.timestamp -= 100000
        with self.assertRaises(PQHandshakeError):
            bob.process_hello(hello_a)

    def test_duplicate_hello_is_rejected(self):
        alice = PQHandshake(self.alice)
        bob = PQHandshake(self.bob)
        hello_a = alice.make_hello()
        hello_b = bob.make_hello()
        alice.process_hello(hello_b)
        bob.process_hello(hello_a)
        with self.assertRaises(PQHandshakeError):
            bob.process_hello(hello_a)

    def test_tampered_ack_is_rejected(self):
        alice = PQHandshake(self.alice)
        bob = PQHandshake(self.bob)
        hello_a = alice.make_hello()
        hello_b = bob.make_hello()
        ack_a = alice.process_hello(hello_b)
        ack_b = bob.process_hello(hello_a)
        if alice.is_client:
            client, ack = alice, ack_b
        else:
            client, ack = bob, ack_a
        ack.signature = b'\x00' * len(ack.signature)
        with self.assertRaises(PQHandshakeError):
            client.process_ack(ack)
