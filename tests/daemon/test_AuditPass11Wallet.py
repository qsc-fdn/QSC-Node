# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Wallet-daemon regressions for the eleventh audit pass (C-10, C-11)."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from qsc.crypto import slhdsa
from qsc.daemon.helper.DaemonHelper import WalletDecryptionError
from qsc.daemon.walletd import WalletD
from qsc.generated import qsc_pb2
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import set_qsc_dir


class TestWalletDaemonAuditPass11(TestCase):
    def test_sign_and_push_sets_the_next_nonce(self):
        with set_qsc_dir('wallet_ver1'):
            walletd = WalletD()
            pushed = []

            def push(request, *args, **kwargs):
                pushed.append(request.transaction_signed)
                return qsc_pb2.PushTransactionResp(
                    error_code=qsc_pb2.PushTransactionResp.SUBMITTED)

            walletd._public_stub.PushTransaction = Mock(side_effect=push)
            walletd.get_address_state = Mock(
                return_value=SimpleNamespace(nonce=7))
            key = slhdsa.KeyPair.generate('ml_dsa_44')
            tx = TransferTransaction.create(
                addrs_to=[key.address], amounts=[1], message_data=None,
                fee=0, public_key=key.pk)
            walletd.sign_and_push_transaction(tx, key, 0, enable_save=False)
            self.assertEqual(8, tx._data.nonce)
            self.assertEqual(1, len(pushed))
            self.assertEqual(8, pushed[0].nonce)

    def test_failed_unlock_leaves_the_daemon_locked(self):
        with set_qsc_dir('wallet_ver1'):
            walletd = WalletD()
            walletd._wallet = Mock()
            walletd._wallet.is_encrypted.return_value = True
            walletd._wallet.decrypt.side_effect = WalletDecryptionError('bad')
            walletd._passphrase = None
            with self.assertRaises(ValueError):
                walletd.unlock_wallet('wrong')
            self.assertIsNone(walletd._passphrase)
            with self.assertRaises(ValueError):
                walletd.authenticate()
