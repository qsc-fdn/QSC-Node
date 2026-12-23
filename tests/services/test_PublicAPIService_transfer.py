# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from grpc import ServicerContext
from unittest.mock import Mock, patch
from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core.ChainManager import ChainManager
from qsc.core.txs.Transaction import Transaction
from qsc.core.State import State
from qsc.core.misc import logger
from qsc.core.node import BlockProcessor
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.qrlnode import QRLNode
from qsc.crypto.misc import sha256
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService
from tests.misc.helper import get_alice_key, get_bob_key, set_default_balance_size, set_qsc_dir, replacement_getTime

logger.initialize_default()


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestPublicAPI(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestPublicAPI, self).__init__(*args, **kwargs)

    @set_default_balance_size()
    def test_messageTxn_sign(self):
        with set_qsc_dir('wallet_ver1'):
            with State() as db_state:
                p2p_factory = Mock(spec=P2PFactory)
                p2p_factory.block_processor = Mock(spec=BlockProcessor)
                chain_manager = ChainManager(db_state)

                qsc_node = QRLNode(mining_address=b'')
                qsc_node.set_chain_manager(chain_manager)
                qsc_node._p2pfactory = p2p_factory
                qsc_node._block_processor = p2p_factory.block_processor
                qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

                service = PublicAPIService(qsc_node)

                context = Mock(spec=ServicerContext, peer=Mock(return_value='ipv4:127.0.0.1:12345'))

                alice = get_alice_key()
                my_message = b'Hello QRL!'

                request = qsc_pb2.MessageTxnReq(
                    message=my_message,
                    fee=12,
                    xmss_pk=alice.pk
                )

                response = service.GetMessageTxn(request=request, context=context)
                context.set_code.assert_not_called()
                context.set_details.assert_not_called()

                self.assertIsNotNone(response)
                self.assertIsNotNone(response.extended_transaction_unsigned.tx)
                self.assertEqual('message', response.extended_transaction_unsigned.tx.WhichOneof('transactionType'))

                self.assertEqual(12, response.extended_transaction_unsigned.tx.fee)
                self.assertEqual(alice.pk, response.extended_transaction_unsigned.tx.public_key)
                self.assertEqual(0, response.extended_transaction_unsigned.tx.nonce)
                self.assertEqual(b'', response.extended_transaction_unsigned.tx.signature)
                self.assertEqual(b'', response.extended_transaction_unsigned.tx.transaction_hash)
                self.assertEqual(my_message, response.extended_transaction_unsigned.tx.message.message_hash)

                tmp_hash_pre = response.extended_transaction_unsigned.tx.master_addr
                tmp_hash_pre += response.extended_transaction_unsigned.tx.fee.to_bytes(8, byteorder='big', signed=False)
                tmp_hash_pre += response.extended_transaction_unsigned.tx.message.message_hash

                tmp_hash = sha256(tmp_hash_pre)
                hash_found = bin2hstr(Transaction.from_pbdata(response.extended_transaction_unsigned.tx).
                                      get_data_hash())
                self.assertEqual(hash_found,
                                 bin2hstr(tmp_hash))

                signed_transaction = response.extended_transaction_unsigned.tx
                signed_obj = Transaction.from_pbdata(signed_transaction)
                signed_obj.sign(alice)
                signed_transaction = signed_obj.pbdata

                req_push = qsc_pb2.PushTransactionReq(transaction_signed=signed_transaction)

                resp_push = service.PushTransaction(req_push, context=context)
                context.set_code.assert_not_called()
                context.set_details.assert_not_called()

                self.assertIsNotNone(resp_push)
                self.assertEqual(qsc_pb2.PushTransactionResp.SUBMITTED,
                                 resp_push.error_code)
                self.assertEqual(bin2hstr(signed_obj.txhash), bin2hstr(resp_push.tx_hash))

    @set_default_balance_size()
    def test_transferCoins_get_unsigned(self):
        with set_qsc_dir('wallet_ver1'):
            with State() as db_state:
                p2p_factory = Mock(spec=P2PFactory)
                p2p_factory.block_processor = Mock(spec=BlockProcessor)
                chain_manager = ChainManager(db_state)

                qsc_node = QRLNode(mining_address=b'')
                qsc_node.set_chain_manager(chain_manager)
                qsc_node._p2pfactory = p2p_factory
                qsc_node._block_processor = p2p_factory.block_processor
                qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

                service = PublicAPIService(qsc_node)

                context = Mock(spec=ServicerContext, peer=Mock(return_value='ipv4:127.0.0.1:12345'))

                alice = get_alice_key()
                bob = get_bob_key()

                request = qsc_pb2.TransferCoinsReq(
                    addresses_to=[bob.address],
                    amounts=[101],
                    fee=12,
                    xmss_pk=alice.pk
                )

                response = service.TransferCoins(request=request, context=context)
                context.set_code.assert_not_called()
                context.set_details.assert_not_called()

                self.assertIsNotNone(response)
                self.assertIsNotNone(response.extended_transaction_unsigned)
                self.assertEqual('transfer',
                                 response.extended_transaction_unsigned.tx.WhichOneof('transactionType'))

                self.assertEqual(12, response.extended_transaction_unsigned.tx.fee)
                self.assertEqual(alice.pk, response.extended_transaction_unsigned.tx.public_key)
                self.assertEqual(0, response.extended_transaction_unsigned.tx.nonce)

                self.assertEqual(b'', response.extended_transaction_unsigned.tx.signature)
                self.assertEqual(b'', response.extended_transaction_unsigned.tx.transaction_hash)

                self.assertEqual(bob.address, response.extended_transaction_unsigned.tx.transfer.addrs_to[0])
                self.assertEqual(101, response.extended_transaction_unsigned.tx.transfer.amounts[0])

    @set_default_balance_size()
    def test_transferCoins_push_unsigned(self):
        with set_qsc_dir('wallet_ver1'):
            with State() as db_state:
                p2p_factory = Mock(spec=P2PFactory)
                p2p_factory.block_processor = Mock(spec=BlockProcessor)
                chain_manager = ChainManager(db_state)

                qsc_node = QRLNode(mining_address=b'')
                qsc_node.set_chain_manager(chain_manager)
                qsc_node._p2pfactory = p2p_factory
                qsc_node._block_processor = p2p_factory.block_processor
                qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

                service = PublicAPIService(qsc_node)

                context = Mock(spec=ServicerContext, peer=Mock(return_value='ipv4:127.0.0.1:12345'))

                alice = get_alice_key()
                bob = get_bob_key()

                request = qsc_pb2.TransferCoinsReq(
                    addresses_to=[bob.address],
                    amounts=[101],
                    fee=12,
                    xmss_pk=alice.pk
                )

                response = service.TransferCoins(request=request, context=context)
                context.set_code.assert_not_called()
                context.set_details.assert_not_called()

                self.assertIsNotNone(response)
                self.assertIsNotNone(response.extended_transaction_unsigned)
                self.assertEqual('transfer', response.extended_transaction_unsigned.tx.WhichOneof('transactionType'))

                self.assertEqual(12, response.extended_transaction_unsigned.tx.fee)
                self.assertEqual(alice.pk, response.extended_transaction_unsigned.tx.public_key)
                self.assertEqual(0, response.extended_transaction_unsigned.tx.nonce)
                self.assertEqual(b'', response.extended_transaction_unsigned.tx.signature)
                self.assertEqual(b'', response.extended_transaction_unsigned.tx.transaction_hash)
                self.assertEqual(bob.address, response.extended_transaction_unsigned.tx.transfer.addrs_to[0])
                self.assertEqual(101, response.extended_transaction_unsigned.tx.transfer.amounts[0])

                req_push = qsc_pb2.PushTransactionReq(transaction_signed=response.extended_transaction_unsigned.tx)

                resp_push = service.PushTransaction(req_push, context=context)
                context.set_code.assert_not_called()
                context.set_details.assert_not_called()

                self.assertIsNotNone(resp_push)
                self.assertEqual(qsc_pb2.PushTransactionResp.VALIDATION_FAILED,
                                 resp_push.error_code)

