# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

import pytest

try:
    from qsc.crypto.xmssmt.xmssmt import XMSSMT
except ImportError:  # pragma: no cover - depends on the compiled wrapper
    pytest.skip("xmssmt_wrapper extension is not available", allow_module_level=True)


class TestXMSSMT(TestCase):
    def test_keypair_address_sign_verify(self):
        seed = bytes([i for i in range(48)])
        xmssmt = XMSSMT(seed)

        self.assertEqual(20, xmssmt.getHeight())
        self.assertEqual(2 ** 20, xmssmt.getNumberSignatures())
        self.assertEqual(67, len(xmssmt.getPK()))
        self.assertEqual(0, xmssmt.getIndex())
        self.assertEqual(2 ** 20, xmssmt.getRemainingSignatures())

        address = xmssmt.getAddress()
        self.assertEqual(71, len(address))
        # XMSS^MT descriptor: signature type 1, SHA2-256, height 20
        self.assertEqual(b'\x10\x1a\x00', bytes(address[:3]))

        message = b'xmssmt test message'
        signature = xmssmt.sign(message)
        self.assertIsNotNone(signature)
        self.assertTrue(XMSSMT.validate_signature(message, signature, xmssmt.getPK()[3:]))
        self.assertFalse(XMSSMT.validate_signature(b'other message', signature, xmssmt.getPK()[3:]))

    def test_descriptor(self):
        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        descr = xmssmt.getDescriptor()
        self.assertEqual(0, descr.getHashFunction())
        self.assertEqual(1, descr.getSignatureType())
        self.assertEqual(20, descr.getHeight())
        self.assertEqual(b'\x10\x1a\x00', bytes(descr.getBytes()))

    def test_address_algorithm_matches_pyqrllib(self):
        """
        The XMSS^MT address is computed in Python (QRLHelper.getAddress rejects
        the XMSS^MT descriptor); the algorithm must still match pyqrllib for a
        standard XMSS key.
        """
        from pyqrllib.pyqrllib import QRLHelper, XmssFast

        xmss = XmssFast(bytes([i for i in range(48)]), 10)
        pk = bytes(xmss.getPK())
        self.assertEqual(bytes(QRLHelper.getAddress(pk)),
                         XMSSMT.address_from_extended_pk(pk))

    def test_set_index(self):
        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        xmssmt.setIndex(5)
        self.assertEqual(5, xmssmt.getIndex())
        self.assertEqual(2 ** 20 - 5, xmssmt.getRemainingSignatures())

        # The index must never go backwards (would reuse a one-time key)
        with self.assertRaises(ValueError):
            xmssmt.setIndex(2)

        # An index beyond the tree is rejected
        with self.assertRaises(ValueError):
            xmssmt.setIndex(2 ** 20)

    def test_multiple_signatures_increment_index(self):
        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        for expected_index in range(3):
            self.assertEqual(expected_index, xmssmt.getIndex())
            message = b'message-%d' % expected_index
            signature = xmssmt.sign(message)
            self.assertTrue(XMSSMT.validate_signature(message, signature, xmssmt.getPK()[3:]))

        self.assertEqual(3, xmssmt.getIndex())
        self.assertEqual(2 ** 20 - 3, xmssmt.getRemainingSignatures())

    def test_validate_rejects_tampered_signature(self):
        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        message = b'tamper me'
        signature = bytearray(xmssmt.sign(message))
        signature[100] ^= 0xFF
        self.assertFalse(XMSSMT.validate_signature(message, bytes(signature), xmssmt.getPK()[3:]))

    def test_address_deterministic_and_unique(self):
        seed_a = bytes([i for i in range(48)])
        seed_b = bytes([i + 1 for i in range(48)])
        self.assertEqual(XMSSMT(seed_a).getAddress(), XMSSMT(seed_a).getAddress())
        self.assertNotEqual(XMSSMT(seed_a).getAddress(), XMSSMT(seed_b).getAddress())

    def test_pk_layout(self):
        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        pk = xmssmt.getPK()
        self.assertEqual(67, len(pk))
        # descriptor(3) + root(32) + pub_seed(32)
        self.assertEqual(b'\x10\x1a\x00', bytes(pk[:3]))
        # The address carries the same descriptor and is 71 bytes (64-byte SHA-512 hash)
        self.assertEqual(bytes(pk[:3]), bytes(xmssmt.getAddress()[:3]))
        self.assertEqual(71, len(xmssmt.getAddress()))

    def test_signature_larger_than_xmss(self):
        """XMSS^MT signatures are much larger than standard XMSS ones."""
        from pyqrllib.pyqrllib import XmssFast

        seed = bytes([i for i in range(48)])
        xmssmt_signature = XMSSMT(seed).sign(b'x')
        xmss_signature = bytes(XmssFast(seed, 10).sign(b'x'))
        self.assertGreater(len(xmssmt_signature), len(xmss_signature))

    def test_xmss_routing_with_xmssmt_enabled(self):
        """
        With WITH_XMSSMT enabled, XMSS routes every key operation to the XMSS^MT
        backend: the descriptor/address differ and signatures are XMSS^MT sized.
        """
        import qsc.crypto.xmss as xmss_mod
        from pyqrllib.pyqrllib import XmssFast

        original = xmss_mod.WITH_XMSSMT
        xmss_mod.WITH_XMSSMT = True
        try:
            seed = bytes([i for i in range(48)])
            xmss = xmss_mod.XMSS(XmssFast(seed, 10))

            self.assertEqual(b'\x10\x1a\x00', bytes(xmss.pk[:3]))
            self.assertEqual(2 ** 20, xmss.number_signatures)
            self.assertEqual(2 ** 20, xmss.remaining_signatures)
            self.assertEqual(0, xmss.ots_index)
            self.assertEqual(71, len(xmss.address))

            message = b'hello xmssmt'
            signature = xmss.sign(message)
            self.assertGreater(len(signature), 4000)
            self.assertTrue(xmss_mod.XMSS.validate_signature(message, signature, xmss.pk))
            self.assertFalse(xmss_mod.XMSS.validate_signature(b'wrong', signature, xmss.pk))
            self.assertTrue(xmss_mod.XMSS.validate_signature_shape(signature, xmss.pk))
        finally:
            xmss_mod.WITH_XMSSMT = original

    def test_validate_signature_shape_xmssmt(self):
        """
        The cheap shape check accepts XMSS^MT signatures (whose size does not fit
        the XMSS size/height rule) but still requires a non-empty signature.
        """
        import qsc.crypto.xmss as xmss_mod

        xmssmt = XMSSMT(bytes([i for i in range(48)]))
        signature = xmssmt.sign(b'shape')
        pk = xmssmt.getPK()

        self.assertTrue(xmss_mod.XMSS.validate_signature_shape(signature, pk))
        self.assertFalse(xmss_mod.XMSS.validate_signature_shape(b'', pk))
        # Invalid public key length is rejected
        self.assertFalse(xmss_mod.XMSS.validate_signature_shape(signature, pk[:10]))
        self.assertFalse(xmss_mod.XMSS.validate_signature_shape(signature, None))

