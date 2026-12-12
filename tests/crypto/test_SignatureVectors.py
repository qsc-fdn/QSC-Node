# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Fixed signature vector, so a library change cannot split the chain.

Audit finding M-05: the signature layer is the supply chain of the chain. A
different ``pqcrypto`` version or a different native build must still verify the
signatures that are already on chain, and must derive the same address from a
public key. This test holds one key pair, one message and one signature that the
pinned library (``pqcrypto 0.3.4``) produced on 12 December 2026.

The secret key is not part of the vector. Verification needs only the public
key, the message and the signature, so no key material is stored here.

If this test fails after a dependency upgrade, do not edit the vector. The new
library disagrees with the chain, and every node that upgrades would reject
blocks that the old nodes accept.
"""
import base64
import json
from pathlib import Path
from unittest import TestCase

from qsc.crypto import address, slhdsa

VECTOR_PATH = Path(__file__).parent / 'data' / 'signature_vectors.json'


def load_vector():
    with VECTOR_PATH.open() as handle:
        return json.load(handle)


class TestSignatureVector(TestCase):
    def setUp(self):
        self.vector = load_vector()
        self.public_key = base64.b64decode(self.vector['public_key'])
        self.signature = base64.b64decode(self.vector['signature'])
        self.message = self.vector['message'].encode('ascii')

    def test_the_pinned_library_verifies_the_stored_signature(self):
        self.assertTrue(self.vector['expected_valid'])
        self.assertEqual(self.vector['algorithm'], slhdsa.scheme_from_public_key(self.public_key))
        self.assertTrue(slhdsa.verify(self.public_key, self.message, self.signature))
        self.assertTrue(slhdsa.validate_signature(self.message, self.signature, self.public_key))
        self.assertTrue(slhdsa.validate_signature_shape(self.signature, self.public_key))

    def test_the_vector_matches_the_declared_sizes(self):
        self.assertEqual(1312, len(self.public_key))
        self.assertEqual(2420, len(self.signature))
        self.assertEqual(slhdsa.SCHEMES['ml_dsa_44'].SIGNATURE_SIZE, len(self.signature))

    def test_a_changed_message_does_not_verify(self):
        self.assertFalse(slhdsa.verify(self.public_key, self.message + b'!', self.signature))

    def test_a_changed_signature_does_not_verify(self):
        tampered = bytearray(self.signature)
        tampered[0] ^= 0xFF
        self.assertFalse(slhdsa.verify(self.public_key, self.message, bytes(tampered)))

    def test_the_address_from_the_public_key_is_unchanged(self):
        derived = address.address_from_pk(self.public_key)
        self.assertEqual(self.vector['expected_address_hex'], derived.hex())
        self.assertEqual(self.vector['expected_address'],
                         address.address_to_string(derived))
