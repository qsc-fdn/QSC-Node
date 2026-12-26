# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
from unittest import TestCase

from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk


class TestPerformanceCaches(TestCase):
    def test_address_derivation_is_cached(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        before = address_from_pk.cache_info().hits
        first = address_from_pk(key.pk)
        second = address_from_pk(key.pk)
        self.assertEqual(first, second)
        self.assertGreater(address_from_pk.cache_info().hits, before)

    def test_transaction_hash_cache_invalidates_on_change(self):
        sender = slhdsa.KeyPair.generate('ml_dsa_44')
        recipient = slhdsa.KeyPair.generate('ml_dsa_44').address
        tx = TransferTransaction.create([recipient], [1], None, 1, sender.pk)
        tx._data.nonce = 1
        tx.sign(sender)
        first = tx.generate_txhash()
        self.assertEqual(first, tx.generate_txhash())
        tx._data.fee = 2
        self.assertNotEqual(first, tx.generate_txhash())
