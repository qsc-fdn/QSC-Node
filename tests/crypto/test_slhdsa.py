# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa


class TestSchemeIds(TestCase):
    def test_live_ids_are_unique_and_clear_of_the_reserved_block(self):
        ids = list(slhdsa.SIGNATURE_TYPES.values())
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(set(ids).isdisjoint(slhdsa.RESERVED_SCHEME_IDS))

    def test_a_reserved_id_verifies_nothing(self):
        # A node that predates the assignment must reject, not resolve to some
        # scheme that happens to be first in the block.
        for reserved in slhdsa.RESERVED_SCHEME_IDS:
            self.assertIsNone(slhdsa.scheme_from_id(reserved))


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


class TestMLDSA(TestCase):
    SCHEMES = {
        'ml_dsa_44': (1312, 2560, 2420),
        'ml_dsa_65': (1952, 4032, 3309),
        'ml_dsa_87': (2592, 4896, 4627),
    }

    def test_scheme_detection_by_public_key_length(self):
        for scheme, (pk_size, sk_size, sig_size) in self.SCHEMES.items():
            key = slhdsa.KeyPair.generate(scheme)
            self.assertEqual(pk_size, len(key.pk))
            self.assertEqual(sk_size, len(key.sk))
            self.assertEqual(sig_size, slhdsa.SCHEMES[scheme].SIGNATURE_SIZE)
            self.assertEqual(scheme, slhdsa.scheme_from_public_key(key.pk))
            self.assertTrue(slhdsa.is_stateless_pk(key.pk))
            self.assertTrue(slhdsa.is_slhdsa_key(key))
            self.assertEqual(64, len(key.address))
            self.assertEqual(sig_size, len(key.sign(b'qsc')))

    def test_sign_verify_all_schemes(self):
        for scheme in self.SCHEMES:
            key = slhdsa.KeyPair.generate(scheme)
            signature = key.sign(b'message')
            self.assertTrue(slhdsa.verify(key.pk, b'message', signature))
            self.assertTrue(slhdsa.validate_signature(b'message', signature, key.pk))
            self.assertTrue(slhdsa.validate_signature_shape(signature, key.pk))
            self.assertFalse(slhdsa.verify(key.pk, b'other', signature))
            self.assertFalse(slhdsa.validate_signature(b'other', signature, key.pk))

            tampered = bytearray(signature)
            tampered[10] ^= 0xFF
            self.assertFalse(slhdsa.validate_signature(b'message', bytes(tampered), key.pk))

    def test_ml_dsa_public_key_not_derivable_from_secret(self):
        key = slhdsa.KeyPair.generate('ml_dsa_87')
        with self.assertRaises(ValueError):
            slhdsa.KeyPair.from_secret_key(key.sk, 'ml_dsa_87')
