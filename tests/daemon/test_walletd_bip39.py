# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto import slhdsa
from qsc.crypto.bip39_derivation import derive_keypair
from qsc.daemon.helper.DaemonHelper import Wallet, WalletEncryptionError
from qsc.daemon.walletd import WalletD
from tests.misc.helper import set_qsc_dir

PHRASE = ('abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon art')


class TestWalletDBIP39(TestCase):
    def test_add_address_from_seed_requires_encrypted_wallet(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed=PHRASE)

    def test_add_address_from_mnemonic(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            walletd.unlock_wallet('secret')
            address = walletd.add_address_from_seed(seed=PHRASE, hash_function='ml_dsa_44', index=2)
            self.assertEqual(derive_keypair(PHRASE, 'ml_dsa_44', 2).qaddress.lower(),
                             address.lower())

            wallet = Wallet(walletd._wallet_path)
            wallet.decrypt('secret')
            item = wallet.address_items[-1]
            self.assertEqual(PHRASE, item.mnemonic)
            self.assertEqual(2, item.index)
            self.assertEqual(address, item.qaddress)

    def test_rejects_unknown_seed(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            walletd.unlock_wallet('secret')
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed='not a phrase or hexseed')

    def test_locked_and_blank_seed_are_rejected(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed=PHRASE)
            walletd.unlock_wallet('secret')
            for bad in (None, '', '   '):
                with self.assertRaises(ValueError):
                    walletd.add_address_from_seed(seed=bad)

    def test_add_phrase_with_passphrase_and_recovery_seeds(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            walletd.unlock_wallet('secret')
            address = walletd.add_address_from_seed(
                seed=PHRASE, hash_function='ml_dsa_44', index=3,
                passphrase='my passphrase')
            expected = derive_keypair(PHRASE, 'ml_dsa_44', 3,
                                      'my passphrase')
            self.assertEqual(expected.qaddress.lower(), address.lower())
            hexseed, mnemonic = walletd.get_recovery_seeds(address)
            self.assertEqual(PHRASE, mnemonic)
            self.assertEqual(expected.sk.hex(), hexseed)
            with open(walletd._wallet_path) as handle:
                self.assertNotIn(PHRASE, handle.read())
            wallet = Wallet(walletd._wallet_path)
            self.assertTrue(wallet.encrypted)

    def test_add_slh_hexseed_and_reject_bad_hexseed(self):
        with set_qsc_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            walletd.unlock_wallet('secret')
            key = slhdsa.KeyPair.generate('slh_dsa_sha2_256s')
            address = walletd.add_address_from_seed(seed=key.hexseed.upper())
            self.assertEqual(key.qaddress.lower(), address.lower())
            hexseed, mnemonic = walletd.get_recovery_seeds(address)
            self.assertEqual('', mnemonic)
            self.assertEqual(key.hexseed, hexseed)
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed='zz')
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed='ab' * 64)
            with self.assertRaises(ValueError):
                bad = PHRASE.rsplit(' ', 1)[0] + ' abandon'
                walletd.add_address_from_seed(seed=bad)

    def test_helper_wallet_phrase_rules_and_round_trip(self):
        with set_qsc_dir('no_data'):
            wallet = Wallet()
            with self.assertRaises(ValueError):
                wallet.add_new_address(0, 'ml_dsa_44', index=1)
            expected = derive_keypair(PHRASE, 'ml_dsa_44', 2,
                                      'my passphrase')
            key = wallet.add_address_from_mnemonic(
                PHRASE, 'ml_dsa_44', index=2, passphrase='my passphrase')
            self.assertEqual(expected.qaddress, key.qaddress)
            with self.assertRaises(WalletEncryptionError):
                wallet.save()
            wallet.encrypt('password')
            wallet.save()
            reloaded = Wallet()
            self.assertTrue(reloaded.encrypted)
            reloaded.decrypt('password')
            item = reloaded.address_items[0]
            self.assertEqual(PHRASE, item.mnemonic)
            self.assertEqual(2, item.index)
            loaded = reloaded.get_key_by_index(0)
            self.assertEqual(expected.pk, loaded.pk)
            self.assertEqual(expected.sk, loaded.sk)
            self.assertEqual(PHRASE, loaded.mnemonic)
            self.assertEqual(2, loaded.ots_index)
