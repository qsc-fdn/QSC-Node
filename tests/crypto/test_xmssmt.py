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
        self.assertEqual(39, len(address))
        # XMSS^MT descriptor: signature type 1, SHA2-256, height 20
        self.assertEqual(b'\x10\x0a\x00', bytes(address[:3]))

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
        self.assertEqual(b'\x10\x0a\x00', bytes(descr.getBytes()))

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
