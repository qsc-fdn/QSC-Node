# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.crypto.bip39_derivation import derive_keypair
from qsc.daemon.helper.DaemonHelper import Wallet
from qsc.daemon.walletd import WalletD
from tests.misc.helper import set_qrl_dir

PHRASE = ('abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon art')


class TestWalletDBIP39(TestCase):
    def test_add_address_from_seed_requires_encrypted_wallet(self):
        with set_qrl_dir('no_data'):
            walletd = WalletD()
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed=PHRASE)

    def test_add_address_from_mnemonic(self):
        with set_qrl_dir('no_data'):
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
        with set_qrl_dir('no_data'):
            walletd = WalletD()
            walletd.add_new_address(height=4, hash_function='ml_dsa_44')
            walletd.encrypt_wallet('secret')
            walletd.unlock_wallet('secret')
            with self.assertRaises(ValueError):
                walletd.add_address_from_seed(seed='not a phrase or hexseed')
