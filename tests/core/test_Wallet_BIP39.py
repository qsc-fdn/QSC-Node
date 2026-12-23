# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.Wallet import Wallet, WalletEncryptionError
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import bip39
from qsc.crypto.bip39_derivation import derive_keypair
from tests.misc.helper import set_qsc_dir, get_bob_key

PHRASE = ('abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon art')


class TestWalletBIP39(TestCase):
    def test_phrase_address_needs_encryption_and_round_trips(self):
        with set_qsc_dir('no_data'):
            wallet = Wallet()
            key = wallet.add_new_address(0, 'ml_dsa_44', mnemonic=PHRASE, index=3)
            self.assertEqual(derive_keypair(PHRASE, 'ml_dsa_44', 3).qaddress, key.qaddress)
            with self.assertRaises(WalletEncryptionError):
                wallet.save()

            wallet.encrypt('password')
            wallet.save()

            reloaded = Wallet()
            self.assertTrue(reloaded.encrypted)
            item = reloaded.address_items[0]
            self.assertEqual(3, item.index)
            self.assertNotIn(PHRASE, item.mnemonic)
            reloaded.decrypt('password')
            item = reloaded.address_items[0]
            self.assertEqual(PHRASE, item.mnemonic)
            loaded_key = reloaded.get_key_by_index(0)
            self.assertEqual(key.qaddress, loaded_key.qaddress)
            self.assertEqual(PHRASE, loaded_key.mnemonic)
            self.assertEqual(3, loaded_key.ots_index)

            tx = TransferTransaction.create(addrs_to=[get_bob_key().address], amounts=[1],
                                            message_data=None, fee=1, public_key=loaded_key.pk)
            tx.sign(loaded_key)
            self.assertTrue(tx.validate(True))

    def test_decrypted_phrase_wallet_cannot_be_saved(self):
        with set_qsc_dir('no_data'):
            wallet = Wallet()
            wallet.add_new_address(0, 'ml_dsa_44', mnemonic=PHRASE)
            wallet.encrypt('password')
            wallet.save()
            wallet.decrypt('password')
            with self.assertRaises(WalletEncryptionError):
                wallet.save()

    def test_previous_generation_wallet_fixture(self):
        with set_qsc_dir('wallet_prev_generation'):
            wallet = Wallet()
            self.assertEqual(2, len(wallet.address_items))
            old_items = list(wallet.address_items)
            self.assertEqual('', old_items[0].mnemonic)
            old_keys = [wallet.get_key_by_index(0), wallet.get_key_by_index(1)]
            self.assertEqual(['ml_dsa_44', 'slh_dsa_sha2_256s'],
                             [item.hashFunction for item in old_items])

            new_key = wallet.add_address_from_mnemonic(PHRASE, 'ml_dsa_44', index=0)
            self.assertEqual(derive_keypair(PHRASE, 'ml_dsa_44', 0).qaddress, new_key.qaddress)
            self.assertEqual(old_items, wallet.address_items[:2])
            with self.assertRaises(WalletEncryptionError):
                wallet.save()

            wallet.encrypt('password')
            wallet.save()
            reloaded = Wallet()
            reloaded.decrypt('password')
            self.assertEqual(old_items, reloaded.address_items[:2])
            for idx, old_key in enumerate(old_keys):
                loaded = reloaded.get_key_by_index(idx)
                self.assertEqual(old_key.qaddress, loaded.qaddress)
                self.assertEqual(old_key.hexseed, loaded.hexseed)
                self.assertEqual(old_key.pk, loaded.pk)
            reloaded_key = reloaded.get_key_by_index(2)
            self.assertEqual(new_key.qaddress, reloaded_key.qaddress)
            self.assertEqual(PHRASE, reloaded_key.mnemonic)
            self.assertTrue(reloaded_key.sign and getattr(reloaded_key, 'pk'))

    def test_passphrase_and_slh_address_round_trip(self):
        with set_qsc_dir('no_data'):
            wallet = Wallet()
            expected = derive_keypair(PHRASE, 'ml_dsa_44', 1, 'my passphrase')
            self.assertNotEqual(
                expected.qaddress,
                derive_keypair(PHRASE, 'ml_dsa_44', 1).qaddress)
            passphrase_key = wallet.add_new_address(
                0, 'ml_dsa_44', mnemonic=PHRASE, index=1,
                passphrase='my passphrase')
            self.assertEqual(expected.qaddress, passphrase_key.qaddress)
            slh_key = wallet.add_new_address(
                0, 'slh_dsa_sha2_256s', mnemonic=PHRASE, index=2)
            self.assertEqual(
                derive_keypair(PHRASE, 'slh_dsa_sha2_256s', 2).qaddress,
                slh_key.qaddress)
            wallet.encrypt('password')
            wallet.save()
            reloaded = Wallet()
            reloaded.decrypt('password')
            loaded = reloaded.get_key_by_index(0)
            self.assertEqual(expected.pk, loaded.pk)
            self.assertEqual(expected.sk, loaded.sk)
            self.assertEqual(PHRASE, loaded.mnemonic)
            slh_loaded = reloaded.get_key_by_index(1)
            self.assertEqual(slh_key.pk, slh_loaded.pk)
            self.assertEqual(2, slh_loaded.ots_index)

    def test_add_new_address_rules(self):
        with set_qsc_dir('no_data'):
            wallet = Wallet()
            with self.assertRaises(ValueError):
                wallet.add_new_address(0, 'ml_dsa_44', index=1)
            with self.assertRaises(ValueError):
                wallet.add_new_address(0, 'unknown')
            with self.assertRaises(ValueError):
                wallet.add_new_address(0, 'ml_dsa_44', mnemonic=PHRASE,
                                       index=-1)
            plain = wallet.add_new_address(0, 'daily')
            self.assertEqual('ml_dsa_44', plain.hash_function)
            critical = wallet.add_new_address(0, 'critical')
            self.assertEqual('slh_dsa_sha2_256s', critical.hash_function)
            wallet.save()
            wallet.encrypt('password')
            with self.assertRaises(WalletEncryptionError):
                wallet.add_new_address(0, 'ml_dsa_44')
            with self.assertRaises(WalletEncryptionError):
                wallet.add_address_from_mnemonic(PHRASE)
