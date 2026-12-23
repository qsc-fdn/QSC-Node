# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Wallet-daemon regressions for the twelfth audit pass (D-07, D-08)."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.crypto import slhdsa
from qsc.daemon.walletd import WalletD
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.generated import qsc_pb2
from tests.misc.helper import set_qsc_dir


class TestWalletFeeAuditPass12(TestCase):
    def _walletd(self):
        walletd = WalletD()
        pushed = []

        def push(request, *args, **kwargs):
            pushed.append(request.transaction_signed)
            return qsc_pb2.PushTransactionResp(
                error_code=qsc_pb2.PushTransactionResp.SUBMITTED)

        walletd._public_stub.PushTransaction = Mock(side_effect=push)
        walletd.get_address_state = Mock(return_value=SimpleNamespace(nonce=7))
        walletd.get_height = Mock(return_value=100)
        token = Mock()
        item = Mock(qaddress='Q' + '00' * 64)
        walletd._wallet = Mock()
        walletd._wallet.get_address_item.return_value = (0, item)
        walletd._wallet.get_key_by_index.return_value = None
        return walletd, pushed

    def test_ensure_fee_covers_signed_transaction_size(self):
        with set_qsc_dir('wallet_ver1'):
            walletd, pushed = self._make_fee_wallet()
            key = slhdsa.KeyPair.generate('ml_dsa_44')
            tx = TransferTransaction.create(
                addrs_to=[key.address], amounts=[1], message_data=None,
                fee=0, public_key=key.pk)
            walletd.sign_and_push_transaction(tx, key, 0, enable_save=False)
            self.assertEqual(1, len(pushed))
            self.assertGreaterEqual(pushed[0].fee, pushed[0].ByteSize())
            self.assertEqual(8, pushed[0].nonce)

    def _make_fee_wallet(self):
        walletd, pushed = self._walletd()
        walletd._base_fee = Mock(return_value=1)
        return walletd, pushed

    def test_transfer_all_builds_a_valid_sweep_with_positive_base_fee(self):
        with set_qsc_dir('wallet_ver1'):
            walletd, pushed = self._walletd()
            key = slhdsa.KeyPair.generate('ml_dsa_44')
            walletd._wallet.get_address_item.return_value = (0, Mock())
            walletd._wallet.get_key_by_index.return_value = key
            walletd.get_balance = Mock(return_value=1_000_000)
            walletd._base_fee = Mock(return_value=2)
            walletd.qaddress_to_address = Mock(side_effect=lambda value:
                                               b'\x02' * 64 if value.startswith('Q11')
                                               else b'\x01' * 64)
            with patch.object(walletd, 'sign_and_push_transaction',
                              wraps=walletd.sign_and_push_transaction):
                walletd.transfer_all('Q' + '00' * 64, 'Q' + '11' * 64, 0)
            self.assertEqual(1, len(pushed))
            sent = TransferTransaction.from_pbdata(pushed[0])
            self.assertEqual(1_000_000, int(sent.total_amount) + int(sent.fee))
            self.assertGreaterEqual(int(sent.fee), 2 * pushed[0].ByteSize())
