# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from unittest.mock import Mock
from qsc.crypto.qrllib_compat import bin2hstr, hstr2bin

from qsc.crypto import slhdsa
from qsc.daemon.walletd import WalletD
from qsc.generated import qsc_pb2
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.misc import logger
from tests.misc.helper import set_qsc_dir, get_alice_key, get_bob_key


logger.initialize_default()


class TestWalletD(TestCase):
    def __init__(self, *args, **kwargs):
        self.passphrase = '你好'
        self.qaddress = "Q010400ff39df1ba4d1d5b8753e6d04c51c34b95b01fc3650c10ca7b296a18bdc105412c59d0b3b"
        self.hex_seed = "0104008441d43524996f76236141d16b7b324323abf796e77ad" \
                        "7c874622a82f5744bb803f9b404d25733d0db82be7ac6f3c4cf"
        self.mnemonic = "absorb drank lute brick cure evil inept group grey " \
                        "breed hood reefy eager depict weed image law legacy " \
                        "jockey calm lover freeze fact lively wide dread spiral " \
                        "jaguar span rinse salty pulsar violet fare"
        super(TestWalletD, self).__init__(*args, **kwargs)

    def test_init(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            self.assertIsNotNone(walletd)

    def test_add_slhdsa_address(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            qaddress = walletd.add_new_address(height=4, hash_function=slhdsa.SCHEME_NAME)
            self.assertEqual('Q', qaddress[0])
            self.assertEqual(1 + 2 * 64, len(qaddress))

    def test_relay_transfer_slhdsa(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            pushed = []

            def push(request, *args, **kwargs):
                pushed.append(request.transaction_signed)
                return qsc_pb2.PushTransactionResp(error_code=qsc_pb2.PushTransactionResp.SUBMITTED)

            walletd._public_stub.PushTransaction = Mock(side_effect=push)

            qaddress = walletd.add_new_address(height=4, hash_function=slhdsa.SCHEME_NAME)
            alice_key = get_alice_key(4)
            bob_key = get_bob_key(4)

            walletd.relay_transfer_txn(qaddresses_to=[alice_key.qaddress, bob_key.qaddress],
                                       amounts=[1, 1],
                                       fee=1,
                                       master_qaddress=None,
                                       signer_address=qaddress,
                                       ots_index=0)

            self.assertEqual(1, len(pushed))
            tx = TransferTransaction.from_pbdata(pushed[0])
            self.assertEqual(64, len(tx.addr_from))
            self.assertIsNone(tx.ots_key)
            self.assertTrue(tx.validate(True))

    def test_qaddress_to_address(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            qaddress = "Q010600968c3408cba5192d75c11cec909e803fc590e82463216b5a04ce8e447f76b4e02c0d3d81"
            address = walletd.qaddress_to_address(qaddress)
            self.assertEqual(qaddress[1:], bin2hstr(address))

    def test_to_plain_transaction_lattice(self):
        # The oneof case is 'latticePK' (not 'lattice_public_key'), and the
        # source pubkeys live in latticePK.pk1/pk2. The previous branch never
        # matched, so a lattice tx came back with an empty latticePK field.
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            alice_key = get_alice_key()

            pk1, pk2, pk3 = b'\xaa' * 5, b'\xbb' * 7, b'\xcc' * 3
            tx = qsc_pb2.Transaction()
            tx.public_key = alice_key.pk
            tx.latticePK.pk1 = pk1
            tx.latticePK.pk2 = pk2
            tx.latticePK.pk3 = pk3

            ptx = walletd.to_plain_transaction(tx)

            self.assertEqual(ptx.WhichOneof('transactionType'), 'latticePK')
            self.assertEqual(ptx.latticePK.kyber_pk, bin2hstr(pk1))
            self.assertEqual(ptx.latticePK.dilithium_pk, bin2hstr(pk2))

    def test_authenticate(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            walletd.authenticate()

            walletd._wallet = Mock()
            walletd._wallet.encrypted = Mock(return_value=True)
            with self.assertRaises(ValueError):
                walletd.authenticate()













    def test_validate_address(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()

            qaddress = 'Q' + 'ab' * 64
            self.assertTrue(walletd.validate_address(qaddress))

            qaddress = 'Q' + 'ab' * 63
            self.assertFalse(walletd.validate_address(qaddress))


    def test_get_wallet_info(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            version, len_address_items, encrypted = walletd.get_wallet_info()
            self.assertEqual(version, 1)
            self.assertEqual(len_address_items, 0)
            self.assertFalse(encrypted)

    def test_remove_address_clears_cached_keys(self):
        import os
        import tempfile
        from qsc.daemon.helper.DaemonHelper import Wallet
        with tempfile.TemporaryDirectory() as tmp:
            wallet = Wallet(os.path.join(tmp, 'walletd.json'))
            first = wallet.add_new_address(0, 'ml_dsa_44')
            second = wallet.add_new_address(0, 'ml_dsa_44')
            self.assertEqual(first.address, wallet.get_key_by_index(0).address)
            self.assertEqual(second.address, wallet.get_key_by_index(1).address)
            self.assertIsNone(wallet.get_key_by_index(2))

            self.assertTrue(wallet.remove(first.qaddress))
            self.assertEqual(second.address, wallet.get_key_by_index(0).address)
            self.assertIsNone(wallet.get_key_by_index(1))
            third = wallet.add_new_address(0, 'ml_dsa_44')
            self.assertEqual(third.address, wallet.get_key_by_index(1).address)

    def test_sign_and_push_transaction(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            walletd._public_stub.PushTransaction = Mock(
                return_value=qsc_pb2.PushTransactionResp(error_code=qsc_pb2.PushTransactionResp.SUBMITTED))

            alice_key = get_alice_key()
            bob_key = get_bob_key()
            tx = TransferTransaction.create(addrs_to=[bob_key.address],
                                            amounts=[1],
                                            message_data=None,
                                            fee=1,
                                            public_key=alice_key.pk)

            walletd.sign_and_push_transaction(tx, alice_key, 0, enable_save=False)

            walletd._public_stub.PushTransaction = Mock(
                return_value=qsc_pb2.PushTransactionResp(error_code=qsc_pb2.PushTransactionResp.UNKNOWN))

            with self.assertRaises(Exception):
                walletd.sign_and_push_transaction(tx, alice_key, 0, enable_save=False)




































    def test_get_mini_transactions_by_address(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()

            walletd._public_stub.GetMiniTransactionsByAddress = Mock(
                return_value=qsc_pb2.GetMiniTransactionsByAddressResp(mini_transactions=[],
                                                                      balance=0))
            mini_transactions, balance = walletd.get_mini_transactions_by_address(
                qaddress=get_alice_key(4).qaddress,
                item_per_page=10,
                page_number=1
            )
            self.assertEqual(len(mini_transactions), 0)
            self.assertEqual(balance, 0)


    def test_get_balance(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            walletd._public_stub.GetBalance = Mock(
                return_value=qsc_pb2.GetBalanceResp(balance=1000))

            balance = walletd.get_balance(self.qaddress)
            self.assertEqual(balance, 1000)

    def test_get_total_balance(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()

            walletd._public_stub.GetTotalBalance = Mock(
                return_value=qsc_pb2.GetTotalBalanceResp(balance=6000))

            balance = walletd.get_total_balance()
            self.assertEqual(balance, 6000)

    def test_get_ots(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            ots_bitfield_by_page = qsc_pb2.OTSBitfieldByPage(ots_bitfield=[b'\x00'] * 10,
                                                             page_number=1)
            walletd._public_stub.GetOTS = Mock(
                return_value=qsc_pb2.GetOTSResp(ots_bitfield_by_page=[ots_bitfield_by_page],
                                                next_unused_ots_index=1,
                                                unused_ots_index_found=True))

            ots_bitfield_by_page, next_unused_ots_index, unused_ots_index_found = walletd.get_ots(self.qaddress)
            self.assertEqual(ots_bitfield_by_page, ots_bitfield_by_page)
            self.assertEqual(next_unused_ots_index, 1)
            self.assertEqual(unused_ots_index_found, True)

    def test_get_height(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            walletd._public_stub.GetHeight = Mock(
                return_value=qsc_pb2.GetHeightResp(height=1001))

            height = walletd.get_height()
            self.assertEqual(height, 1001)

    def test_get_block(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()

            block = qsc_pb2.Block()
            block.header.hash_header = b'001122'
            block.header.block_number = 1

            walletd._public_stub.GetBlock = Mock(
                return_value=qsc_pb2.GetBlockResp(block=block))

            b = walletd.get_block('001122')
            self.assertEqual(b.header.hash_header, bin2hstr(block.header.hash_header))
            self.assertEqual(b.header.block_number, block.header.block_number)

    def test_get_block_by_number(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()

            block = qsc_pb2.Block()
            block.header.hash_header = b'001122'
            block.header.block_number = 1

            walletd._public_stub.GetBlockByNumber = Mock(
                return_value=qsc_pb2.GetBlockResp(block=block))

            b = walletd.get_block_by_number(1)
            self.assertEqual(b.header.hash_header, bin2hstr(block.header.hash_header))
            self.assertEqual(b.header.block_number, block.header.block_number)

    def test_get_block_by_number2(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            alice = get_alice_key()
            message = b'\xaf\xaf\xa2\xe4\xfc\xabv\xdb\xe5\xbf\xe9(\x9a\xe5\xf5\xfb' \
                      b'\xe5\x9a\x13\xde+\xe5{D_\x05m\x06\x1c\x8f\nG?\xed\xd6qip3'

            tx = MessageTransaction.create(message_hash=message,
                                           addr_to=None,
                                           fee=1,
                                           public_key=alice.pk)
            tx.sign(alice)

            block = qsc_pb2.Block()
            block.header.hash_header = b'001122'
            block.header.block_number = 1

            block.transactions.extend([tx.pbdata])

            walletd._public_stub.GetBlockByNumber = Mock(
                return_value=qsc_pb2.GetBlockResp(block=block))

            b = walletd.get_block_by_number(1)
            self.assertEqual(b.header.hash_header, bin2hstr(block.header.hash_header))
            self.assertEqual(b.header.block_number, block.header.block_number)

    def test_get_block_by_number3(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            alice = get_alice_key()

            message = b'\xaf\xaf\xa2B\x1f\xc7_\x1f\xfc;\xf5D^Hg\xb7R\x14\xa4Q\x82' \
                      b'\x1c \x9c\x861\x81\xa5\xdd\xe3\x81\x90\x89\xd6\xd4'

            tx = MessageTransaction.create(message_hash=message,
                                           addr_to=None,
                                           fee=1,
                                           public_key=alice.pk)
            tx.sign(alice)

            block = qsc_pb2.Block()
            block.header.hash_header = b'001122'
            block.header.block_number = 1

            block.transactions.extend([tx.pbdata])

            walletd._public_stub.GetBlockByNumber = Mock(
                return_value=qsc_pb2.GetBlockResp(block=block))

            b = walletd.get_block_by_number(1)
            self.assertEqual(b.header.hash_header, bin2hstr(block.header.hash_header))
            self.assertEqual(b.header.block_number, block.header.block_number)


    def test_get_node_info(self):
        with set_qsc_dir("wallet_ver1"):
            walletd = WalletD()
            block_last_hash_str = 'c23f47a10a8c53cc5ded096369255a32c4a218682a961d0ee7db22c500000000'

            version = "1.0.0"
            num_connections = 10
            num_known_peers = 200
            uptime = 10000
            block_height = 102345
            block_last_hash = bytes(hstr2bin(block_last_hash_str))
            network_id = "network id"
            node_info = qsc_pb2.NodeInfo(version=version,
                                         num_connections=num_connections,
                                         num_known_peers=num_known_peers,
                                         uptime=uptime,
                                         block_height=block_height,
                                         block_last_hash=block_last_hash,
                                         network_id=network_id)
            walletd._public_stub.GetNodeState = Mock(
                return_value=qsc_pb2.GetNodeStateResp(info=node_info))

            b = walletd.get_node_info()
            self.assertEqual(b.info.version, version)
            self.assertEqual(b.info.num_connections, num_connections)
            self.assertEqual(b.info.num_known_peers, num_known_peers)
            self.assertEqual(b.info.uptime, uptime)
            self.assertEqual(b.info.block_height, block_height)
            self.assertEqual(b.info.block_last_hash, block_last_hash)
            self.assertEqual(b.info.network_id, network_id)
