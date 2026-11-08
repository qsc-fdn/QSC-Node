# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import stat
import tempfile
from unittest import TestCase

from qsc.core.p2p.pq_handshake import (PQChannel, PQHandshake, PQHandshakeError,
                                       identity_fingerprint, load_or_create_identity)


class TestPQIdentity(TestCase):
    def test_identity_is_persisted_with_mode_0600(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, 'p2p_identity.json')
        first = load_or_create_identity(path)
        second = load_or_create_identity(path)
        self.assertEqual(first['public_key'], second['public_key'])
        self.assertEqual(first['secret_key'], second['secret_key'])
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertEqual(64, len(identity_fingerprint(first['public_key'])))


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
