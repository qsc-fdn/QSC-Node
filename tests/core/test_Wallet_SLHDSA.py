# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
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


class TestSignatureSchemePolicy(TestCase):
    def tearDown(self):
        config.user.daily_signature_scheme = 'ml_dsa_44'
        config.user.critical_signature_scheme = 'slh_dsa_sha2_256s'

    def test_daily_default_is_ml_dsa_44(self):
        with set_qrl_dir('no_data'):
            config.user.daily_signature_scheme = 'ml_dsa_44'
            wallet = Wallet()
            key = wallet.add_new_address(4)

            self.assertEqual('ml_dsa_44', key.hash_function)
            self.assertEqual(64, len(key.address))
            self.assertEqual(slhdsa.SIGNATURE_TYPES['ml_dsa_44'],
                             wallet.address_items[0].signatureType)

    def test_daily_and_critical_aliases(self):
        with set_qrl_dir('no_data'):
            config.user.daily_signature_scheme = 'ml_dsa_44'
            config.user.critical_signature_scheme = 'ml_dsa_87'
            wallet = Wallet()

            daily = wallet.add_new_address(4, 'daily')
            self.assertEqual('ml_dsa_44', daily.hash_function)

            critical = wallet.add_new_address(4, 'critical')
            self.assertEqual('ml_dsa_87', critical.hash_function)

    def test_critical_address_is_slh_dsa(self):
        with set_qrl_dir('no_data'):
            wallet = Wallet()
            key = wallet.add_new_address(4, slhdsa.CRITICAL_SCHEME)

            self.assertEqual(slhdsa.CRITICAL_SCHEME, key.hash_function)
            self.assertEqual(slhdsa.SIGNATURE_TYPE, wallet.address_items[0].signatureType)

    def test_config_switch_falls_back_to_xmss_mt(self):
        with set_qrl_dir('no_data'):
            config.user.daily_signature_scheme = slhdsa.XMSS_MT_SCHEME
            wallet = Wallet()
            key = wallet.add_new_address(4)

            self.assertEqual('sha2_256', key.hash_function)
            self.assertEqual(20, key.height)
            self.assertTrue(key._is_xmssmt)
            self.assertEqual(1, key.signature_type)

            restored = wallet.get_xmss_by_index(0)
            self.assertTrue(restored._is_xmssmt)
            self.assertEqual(key.address, restored.address)
            self.assertEqual(key.height, restored.height)
