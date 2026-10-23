# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa
from qsc.crypto.address import address_from_pk as slhdsa_address_from_pk, address_is_well_formed
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_bob_xmss


class TestSLHDSATransaction(TestCase):
    def _tx(self, alice):
        bob = get_bob_xmss()
        return TransferTransaction.create(addrs_to=[bob.address],
                                          amounts=[1],
                                          message_data=None,
                                          fee=1,
                                          xmss_pk=alice.pk)

    def test_address_derivation_and_no_ots(self):
        alice = slhdsa.KeyPair.generate()
        tx = self._tx(alice)

        self.assertEqual(slhdsa_address_from_pk(alice.pk), tx.addr_from)
        self.assertEqual(64, len(tx.addr_from))
        self.assertTrue(address_is_well_formed(tx.addr_from))
        self.assertIsNone(tx.ots_key)

    def test_transfer_signs_and_validates(self):
        alice = slhdsa.KeyPair.generate()
        tx = self._tx(alice)

        tx.sign(alice)
        self.assertEqual(slhdsa.SIGNATURE_SIZE, len(tx.signature))
        self.assertTrue(tx.validate(True))
        self.assertTrue(tx.validate_size())

    def test_tampered_signature_is_rejected(self):
        alice = slhdsa.KeyPair.generate()
        tx = self._tx(alice)
        tx.sign(alice)

        tampered = bytearray(tx.signature)
        tampered[100] ^= 0xFF
        tx._data.signature = bytes(tampered)
        tx.update_txhash()  # hash matches the tampered signature; SLH-DSA verify must fail

        self.assertFalse(tx.validate(True))
