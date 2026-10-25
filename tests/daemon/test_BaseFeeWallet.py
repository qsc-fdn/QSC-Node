# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.daemon.walletd import WalletD
from qsc.generated import qsc_pb2
from tests.misc.helper import set_qrl_dir


class TestWalletBaseFee(TestCase):
    def test_ensure_base_fee_raises_below_floor(self):
        with set_qrl_dir('wallet_ver1'):
            walletd = WalletD()
            walletd._public_stub.GetNodeState = Mock(return_value=qsc_pb2.GetNodeStateResp(
                info=qsc_pb2.NodeInfo(block_height=10, base_fee=10)))

            tx = Mock()
            tx.size = 150
            tx.fee = 1
            tx._data = Mock()
            walletd.ensure_base_fee(tx)
            self.assertEqual(1500, tx._data.fee)

            class FundedTx:
                size = 150
                fee = 2000

                class Data:
                    pass

                _data = Data()

            funded = FundedTx()
            walletd.ensure_base_fee(funded)
            self.assertEqual(2000, funded.fee)
            self.assertFalse(hasattr(funded._data, 'fee'))
