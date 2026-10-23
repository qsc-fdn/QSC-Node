# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa


class TestSLHDSA(TestCase):
    def test_sizes(self):
        self.assertEqual(64, slhdsa.PUBLIC_KEY_SIZE)
        self.assertEqual(128, slhdsa.SECRET_KEY_SIZE)
        self.assertEqual(29792, slhdsa.SIGNATURE_SIZE)

    def test_sign_verify(self):
        pk, sk = slhdsa.generate_keypair()
        self.assertEqual(slhdsa.PUBLIC_KEY_SIZE, len(pk))
        self.assertEqual(slhdsa.SECRET_KEY_SIZE, len(sk))

        message = b'qsc'
        signature = slhdsa.sign(sk, message)
        self.assertEqual(slhdsa.SIGNATURE_SIZE, len(signature))
        self.assertTrue(slhdsa.verify(pk, message, signature))
        self.assertTrue(slhdsa.validate_signature(message, signature, pk))
        self.assertTrue(slhdsa.validate_signature_shape(signature, pk))

        self.assertFalse(slhdsa.verify(pk, b'other', signature))
        self.assertFalse(slhdsa.validate_signature(b'other', signature, pk))

    def test_rejects_tampered_and_bad_shape(self):
        pk, sk = slhdsa.generate_keypair()
        signature = bytearray(slhdsa.sign(sk, b'message'))
        signature[100] ^= 0xFF

        self.assertFalse(slhdsa.validate_signature(b'message', bytes(signature), pk))
        self.assertFalse(slhdsa.validate_signature(b'message', b'', pk))
        self.assertFalse(slhdsa.validate_signature(b'message', bytes(signature), pk[:10]))
        self.assertFalse(slhdsa.validate_signature_shape(b'', pk))
        self.assertFalse(slhdsa.validate_signature_shape(bytes(signature), pk[:10]))
