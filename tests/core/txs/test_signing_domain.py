# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto.slhdsa import KeyPair
from qsc.generated import qsc_pb2


class TestSigningDomain(TestCase):
    def setUp(self):
        self.previous = config.user.tx_signing_domain_enabled
        config.user.tx_signing_domain_enabled = True
        self.key = KeyPair.generate('ml_dsa_44')
        self.recipient = KeyPair.generate('ml_dsa_44').address

    def tearDown(self):
        config.user.tx_signing_domain_enabled = self.previous

    def _tx(self):
        tx = TransferTransaction.create([self.recipient], [1000], None, 10, self.key.pk)
        tx._data.nonce = 7
        tx.sign(self.key)
        return tx

    def test_signed_transaction_validates(self):
        self.assertTrue(self._tx().validate(True))

    def test_nonce_is_authenticated(self):
        tx = self._tx()
        copy = qsc_pb2.Transaction(); copy.CopyFrom(tx.pbdata)
        altered = TransferTransaction.from_pbdata(copy)
        altered._data.nonce = 999999
        altered.update_txhash()
        self.assertNotEqual(altered.txhash, tx.txhash)
        self.assertFalse(altered.validate(True))

    def test_chain_and_type_are_authenticated(self):
        tx = self._tx()
        old_chain = config.user.genesis_prev_headerhash
        try:
            config.user.genesis_prev_headerhash = b'other-network'
            self.assertFalse(tx.validate(True))
        finally:
            config.user.genesis_prev_headerhash = old_chain
