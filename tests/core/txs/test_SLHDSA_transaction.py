# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa
from qsc.crypto.address import address_from_pk as slhdsa_address_from_pk, address_is_well_formed
from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_bob_key, set_qsc_dir


class TestSLHDSATransaction(TestCase):
    def _tx(self, alice):
        bob = get_bob_key()
        return TransferTransaction.create(addrs_to=[bob.address],
                                          amounts=[1],
                                          message_data=None,
                                          fee=1,
                                          public_key=alice.pk)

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

    def test_validate_all_apply_revert(self):
        with set_qsc_dir('no_data'):
            state = State()
            alice = slhdsa.KeyPair.generate()
            bob = get_bob_key()

            alice_state = OptimizedAddressState.get_default(alice.address)
            alice_state.pbdata.balance = 200
            bob_state = OptimizedAddressState.get_default(bob.address)
            addresses_state = {alice.address: alice_state, bob.address: bob_state}
            container = StateContainer(addresses_state=addresses_state,
                                       tokens=Indexer(b'token', None),
                                       slaves=Indexer(b'slave', None),
                                       lattice_pk=Indexer(b'lattice_pk', None),
                                       multi_sig_spend_txs=dict(),
                                       votes_stats=dict(),
                                       block_number=1,
                                       total_coin_supply=100,
                                       current_dev_config=config.dev,
                                       write_access=True,
                                       my_db=state._db,
                                       batch=None)

            tx = TransferTransaction.create(addrs_to=[bob.address],
                                            amounts=[50],
                                            message_data=None,
                                            fee=5,
                                            public_key=alice.pk)
            tx._data.nonce = 1
            tx.sign(alice)

            self.assertTrue(tx.validate_all(container))
            tx.apply(state, container)
            self.assertEqual(145, addresses_state[alice.address].balance)
            self.assertEqual(50, addresses_state[bob.address].balance)
            self.assertEqual(1, addresses_state[alice.address].nonce)

            tx.revert(state, container)
            self.assertEqual(200, addresses_state[alice.address].balance)
            self.assertEqual(0, addresses_state[bob.address].balance)
            self.assertEqual(0, addresses_state[alice.address].nonce)

    def test_pool_accepts_slhdsa(self):
        alice = slhdsa.KeyPair.generate()
        tx = self._tx(alice)
        tx.sign(alice)
        self.assertTrue(tx.validate_transaction_pool([]))


class TestMLDSATransaction(TestCase):
    def test_transfer_signs_and_validates(self):
        for scheme in ('ml_dsa_44', 'ml_dsa_65', 'ml_dsa_87'):
            alice = slhdsa.KeyPair.generate(scheme)
            bob = get_bob_key()
            tx = TransferTransaction.create(addrs_to=[bob.address],
                                            amounts=[1],
                                            message_data=None,
                                            fee=1,
                                            public_key=alice.pk)
            self.assertEqual(slhdsa_address_from_pk(alice.pk), tx.addr_from)
            self.assertEqual(64, len(tx.addr_from))
            self.assertTrue(address_is_well_formed(tx.addr_from))
            self.assertIsNone(tx.ots_key)

            tx.sign(alice)
            self.assertEqual(slhdsa.SCHEMES[scheme].SIGNATURE_SIZE, len(tx.signature))
            self.assertTrue(tx.validate(True))
            self.assertTrue(tx.validate_size())

            tampered = bytearray(tx.signature)
            tampered[10] ^= 0xFF
            tx._data.signature = bytes(tampered)
            tx.update_txhash()
            self.assertFalse(tx.validate(True))
