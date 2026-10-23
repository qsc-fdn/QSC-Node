# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa
from qsc.crypto.address import address_is_well_formed
from qsc.core.Wallet import Wallet
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import set_qrl_dir, get_bob_xmss


class TestWalletSLHDSA(TestCase):
    def test_create_save_reload_and_sign(self):
        with set_qrl_dir('no_data'):
            wallet = Wallet()
            key = wallet.add_new_address(height=4, hash_function=slhdsa.SCHEME_NAME)

            self.assertIsInstance(key, slhdsa.KeyPair)
            self.assertEqual(64, len(key.address))
            self.assertTrue(address_is_well_formed(key.address))
            self.assertEqual(slhdsa.SCHEME_NAME, wallet.address_items[0].hashFunction)
            self.assertEqual(slhdsa.SIGNATURE_TYPE, wallet.address_items[0].signatureType)

            wallet.save()

            reloaded = Wallet()
            key_b = reloaded.get_xmss_by_index(0)
            self.assertIsInstance(key_b, slhdsa.KeyPair)
            self.assertEqual(key.address, key_b.address)
            self.assertEqual(key.pk, key_b.pk)
            self.assertEqual(key.hexseed, key_b.hexseed)

            tx = TransferTransaction.create(addrs_to=[get_bob_xmss().address],
                                            amounts=[1],
                                            message_data=None,
                                            fee=1,
                                            xmss_pk=key_b.pk)
            tx.sign(key_b)

            self.assertEqual(key.address, tx.addr_from)
            self.assertIsNone(tx.ots_key)
            self.assertTrue(tx.validate(True))


class TestWalletMLDSA(TestCase):
    def test_create_save_reload_and_sign(self):
        with set_qrl_dir('no_data'):
            wallet = Wallet()
            key = wallet.add_new_address(height=4, hash_function='ml_dsa_87')

            self.assertIsInstance(key, slhdsa.KeyPair)
            self.assertEqual('ml_dsa_87', key.hash_function)
            self.assertEqual(64, len(key.address))
            self.assertTrue(address_is_well_formed(key.address))
            self.assertEqual('ml_dsa_87', wallet.address_items[0].hashFunction)
            self.assertEqual(slhdsa.SIGNATURE_TYPES['ml_dsa_87'], wallet.address_items[0].signatureType)
            self.assertTrue(wallet.address_items[0].pk)

            wallet.save()

            reloaded = Wallet()
            key_b = reloaded.get_xmss_by_index(0)
            self.assertIsInstance(key_b, slhdsa.KeyPair)
            self.assertEqual('ml_dsa_87', key_b.hash_function)
            self.assertEqual(key.address, key_b.address)
            self.assertEqual(key.pk, key_b.pk)
            self.assertEqual(key.hexseed, key_b.hexseed)

            tx = TransferTransaction.create(addrs_to=[get_bob_xmss().address],
                                            amounts=[1],
                                            message_data=None,
                                            fee=1,
                                            xmss_pk=key_b.pk)
            tx.sign(key_b)
            self.assertEqual(key.address, tx.addr_from)
            self.assertIsNone(tx.ots_key)
            self.assertTrue(tx.validate(True))
