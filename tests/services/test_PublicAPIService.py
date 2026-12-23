# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import heapq
from unittest import TestCase

from grpc import ServicerContext, StatusCode
from unittest.mock import Mock, MagicMock, patch, PropertyMock
from qsc.crypto.qrllib_compat import str2bin, bin2hstr

from qsc.core import config
from qsc.core.AddressState import AddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.Block import Block
from qsc.core.TransactionMetadata import TransactionMetadata
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.TransactionInfo import TransactionInfo
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.misc import logger
from qsc.core.node import SyncState, BlockProcessor
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.qrlnode import QRLNode
from qsc.crypto.misc import sha256
from qsc.generated import qsc_pb2
from qsc.services.PublicAPIService import PublicAPIService
from tests.misc.helper import get_alice_key, get_bob_key, replacement_getTime, set_qsc_dir


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestPublicAPI(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestPublicAPI, self).__init__(*args, **kwargs)

    def test_getNodeState(self):
        p2p_factory = Mock(spec=P2PFactory)
        p2p_factory.sync_state = SyncState()
        p2p_factory.num_connections = 23
        p2p_factory.block_processor = Mock()

        chain_manager = Mock(spec=ChainManager)
        chain_manager.height = 0
        chain_manager.last_block = Block()

        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(chain_manager)
        qsc_node._p2pfactory = p2p_factory
        qsc_node._block_processor = p2p_factory.block_processor

        service = PublicAPIService(qsc_node)
        node_state = service.GetNodeState(request=qsc_pb2.GetNodeStateReq, context=None)

        # self.assertEqual(__version__, node_state.info.version)  # FIXME
        self.assertEqual(qsc_pb2.NodeInfo.UNSYNCED, node_state.info.state)
        self.assertEqual(23, node_state.info.num_connections)
        # self.assertEqual("testnet", node_state.info.network_id)  # FIXME

    def test_getKnownPeers(self):
        p2p_factory = Mock(spec=P2PFactory)
        p2p_factory.sync_state = SyncState()
        p2p_factory.num_connections = 23
        p2p_factory.block_processor = Mock()

        chain_manager = Mock(spec=ChainManager)
        chain_manager.height = 0
        chain_manager.last_block = Block()

        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(chain_manager)
        qsc_node._p2pfactory = p2p_factory
        qsc_node._block_processor = p2p_factory.block_processor
        qsc_node.peer_manager = Mock()
        qsc_node.peer_manager.known_peer_addresses = ['127.0.0.1', '192.168.1.1']

        service = PublicAPIService(qsc_node)
        response = service.GetKnownPeers(request=qsc_pb2.GetKnownPeersReq, context=None)

        self.assertEqual(2, len(response.known_peers))
        self.assertEqual('127.0.0.1', response.known_peers[0].ip)
        self.assertEqual('192.168.1.1', response.known_peers[1].ip)

        logger.info(response)

    def test_getStats(self):
        db_state = Mock(spec=State)
        db_state.total_coin_supply = 1000
        db_state.get_measurement = MagicMock(return_value=60)
        db_state.get_block_by_number = MagicMock(return_value=None)

        p2p_factory = Mock(spec=P2PFactory)
        p2p_factory.sync_state = SyncState()
        p2p_factory.num_connections = 23
        p2p_factory.block_processor = Mock()

        chain_manager = ChainManager(db_state)
        chain_manager._last_block = GenesisBlock()

        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(chain_manager)
        qsc_node._p2pfactory = p2p_factory
        qsc_node._block_processor = p2p_factory.block_processor

        service = PublicAPIService(qsc_node)
        request = qsc_pb2.GetStatsReq()
        stats = service.GetStats(request=request, context=None)

        # self.assertEqual(__version__, stats.node_info.version)  # FIXME

        self.assertEqual(qsc_pb2.NodeInfo.UNSYNCED, stats.node_info.state)
        self.assertEqual(23, stats.node_info.num_connections)
        # self.assertEqual("testnet", stats.node_info.network_id)  # FIXME

        self.assertEqual(0, stats.epoch)
        self.assertEqual(0, stats.uptime_network)

        self.assertEqual(40000000000000000, stats.block_last_reward)
        self.assertEqual(0, stats.block_time_mean)
        self.assertEqual(0, stats.block_time_sd)

        self.assertEqual(100000000, stats.coins_total_supply)
        self.assertEqual(1000, stats.coins_emitted)

        self.assertEqual(0, len(stats.block_timeseries))


    def test_getAddressState(self):
        with set_qsc_dir('no_data'):
            db_state = State()
            alice_key = get_alice_key()
            optimized_address_state = OptimizedAddressState.create(address=alice_key.address,
                                                                   nonce=25,
                                                                   balance=10,
                                                                   ots_bitfield_used_page=0,
                                                                   transaction_hash_count=0,
                                                                   tokens_count=0,
                                                                   lattice_pk_count=0,
                                                                   slaves_count=0,
                                                                   multi_sig_address_count=0)
            AddressState.put_address_state(db_state, optimized_address_state)

            p2p_factory = Mock(spec=P2PFactory)
            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetAddressStateReq()
            service.GetAddressState(request=request, context=context)
            context.set_code.assert_called()
            context.set_details.assert_called()

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetAddressStateReq()
            request.address = get_alice_key().address
            response = service.GetAddressState(request=request, context=context)
            context.set_code.assert_not_called()

            self.assertEqual(alice_key.address, response.state.address)
            self.assertEqual(25, response.state.nonce)
            self.assertEqual(10, response.state.balance)
            self.assertEqual([b'\x00'] * config.dev.ots_bitfield_size, response.state.ots_bitfield)
            self.assertEqual([], response.state.transaction_hashes)

    def test_getAddressState_slhdsa(self):
        with set_qsc_dir('no_data'):
            from qsc.crypto import slhdsa
            from qsc.crypto.address import address_from_pk
            pk, _ = slhdsa.generate_keypair()
            addr = address_from_pk(pk)

            db_state = State()
            optimized_address_state = OptimizedAddressState.create(address=addr,
                                                                   nonce=7,
                                                                   balance=123,
                                                                   ots_bitfield_used_page=0,
                                                                   transaction_hash_count=0,
                                                                   tokens_count=0,
                                                                   lattice_pk_count=0,
                                                                   slaves_count=0,
                                                                   multi_sig_address_count=0)
            AddressState.put_address_state(db_state, optimized_address_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(ChainManager(db_state))
            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)

            response = service.GetAddressState(
                request=qsc_pb2.GetAddressStateReq(address=addr), context=context)
            context.set_code.assert_not_called()
            self.assertEqual(addr, response.state.address)
            self.assertEqual(123, response.state.balance)
            self.assertEqual(7, response.state.nonce)
            self.assertEqual(config.dev.ots_bitfield_size, len(response.state.ots_bitfield))

    def test_getObject(self):
        SOME_ODD_HASH = sha256(b'this should not be found')

        with set_qsc_dir('no_data'):
            db_state = State()

            p2p_factory = Mock(spec=P2PFactory)
            p2p_factory.block_processor = Mock(spec=BlockProcessor)

            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._block_processor = p2p_factory.block_processor
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            # First try an empty request
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetObjectReq()
            response = service.GetObject(request=request, context=context)
            context.set_code.assert_not_called()
            context.set_details.assert_not_called()
            self.assertFalse(response.found)

            # Some odd address
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetObjectReq()
            request.query = SOME_ODD_HASH
            response = service.GetObject(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertFalse(response.found)

            # Find an address
            bob_key = get_bob_key()
            addr1_state = OptimizedAddressState.create(address=bob_key.address,
                                                       nonce=25,
                                                       balance=10,
                                                       ots_bitfield_used_page=0,
                                                       transaction_hash_count=0,
                                                       tokens_count=0,
                                                       lattice_pk_count=0,
                                                       slaves_count=0,
                                                       multi_sig_address_count=0)

            AddressState.put_address_state(db_state, addr1_state, None)

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetObjectReq()
            request.query = bob_key.address
            response = service.GetObject(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertTrue(response.found)
            self.assertIsNotNone(response.address_state)

            self.assertEqual(bob_key.address, response.address_state.address)
            self.assertEqual(25, response.address_state.nonce)
            self.assertEqual(10, response.address_state.balance)

            # Find a transaction
            alice_key = get_alice_key()
            db_state.address_used = MagicMock(return_value=False)
            tx1 = TransferTransaction.create(
                addrs_to=[bob_key.address],
                amounts=[125],
                message_data=None,
                fee=19,
                public_key=bob_key.pk,
                master_addr=alice_key.address)

            chain_manager.tx_pool.transaction_pool = [(0, TransactionInfo(tx1, 0))]

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetObjectReq()
            request.query = tx1.txhash
            response = service.GetObject(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertTrue(response.found)
            self.assertIsNotNone(response.transaction)
            self.assertEqual('transfer', response.transaction.tx.WhichOneof('transactionType'))
            self.assertEqual(alice_key.address, response.transaction.tx.master_addr)
            self.assertEqual(bob_key.pk, response.transaction.tx.public_key)
            self.assertEqual(tx1.txhash, response.transaction.tx.transaction_hash)
            self.assertEqual(b'', response.transaction.tx.signature)

            self.assertEqual(bob_key.address, response.transaction.tx.transfer.addrs_to[0])
            self.assertEqual(125, response.transaction.tx.transfer.amounts[0])
            self.assertEqual(19, response.transaction.tx.fee)

            alice_key = get_alice_key()
            # Find a block
            block = Block.create(dev_config=config.dev,
                                 block_number=1,
                                 prev_headerhash=sha256(b'reveal'),
                                 prev_timestamp=10,
                                 transactions=[],
                                 miner_address=alice_key.address,
                                 seed_height=0,
                                 seed_hash=None)

            Block.put_block(db_state, block, None)
            Block.put_block_number_mapping(db_state,
                                           block.block_number,
                                           qsc_pb2.BlockNumberMapping(headerhash=block.headerhash),
                                           None)
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetObjectReq()
            request.query = bytes(str2bin('1'))
            response = service.GetObject(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertTrue(response.found)
            self.assertIsNotNone(response.block_extended)
            self.assertEqual(1, response.block_extended.header.block_number)

    def test_getLatestData(self):
        with set_qsc_dir('no_data'):
            db_state = State()
            chain_manager = ChainManager(db_state)
            blocks = []
            txs = []
            alice_key = get_alice_key()
            bob_key = get_bob_key()
            for i in range(0, 4):
                for j in range(1, 3):
                    txs.append(TransferTransaction.create(addrs_to=[bob_key.address],
                                                          amounts=[i * 100 + j],
                                                          message_data=None,
                                                          fee=j,
                                                          public_key=alice_key.pk))

                blocks.append(Block.create(dev_config=config.dev,
                                           block_number=i,
                                           prev_headerhash=sha256(b'reveal'),
                                           prev_timestamp=10,
                                           transactions=txs,
                                           miner_address=alice_key.address,
                                           seed_height=10,
                                           seed_hash=None))
                block = blocks[i]
                Block.put_block(db_state,
                                block,
                                None)
                Block.put_block_number_mapping(db_state,
                                               block.block_number,
                                               qsc_pb2.BlockNumberMapping(headerhash=block.headerhash),
                                               None)
                TransactionMetadata.update_tx_metadata(db_state, block, None)
            chain_manager._last_block = blocks[-1]
            txpool = []
            txs = []
            for j in range(10, 15):
                tx = TransferTransaction.create(addrs_to=[bob_key.address],
                                                amounts=[1000 + j],
                                                message_data=None,
                                                fee=j,
                                                public_key=get_alice_key().pk)
                txpool.append((tx.fee, TransactionInfo(tx, 0)))
                txs.append(tx)

            p2p_factory = Mock(spec=P2PFactory)
            p2p_factory.block_processor = Mock(spec=BlockProcessor)

            chain_manager.tx_pool = Mock()
            chain_manager.tx_pool.transactions = heapq.nlargest(len(txpool), txpool)
            chain_manager.tx_pool.transaction_pool = txpool

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node.get_block_from_index = MagicMock(return_value=None)

            qsc_node._p2pfactory = p2p_factory
            qsc_node._block_processor = p2p_factory.block_processor

            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)

            request = qsc_pb2.GetLatestDataReq(filter=qsc_pb2.GetLatestDataReq.ALL,
                                               offset=0,
                                               quantity=3)

            response = service.GetLatestData(request=request, context=context)

            context.set_code.assert_not_called()
            context.set_details.assert_not_called()

            # Verify blockheaders
            self.assertEqual(3, len(response.blockheaders))
            self.assertEqual(1, response.blockheaders[0].header.block_number)
            self.assertEqual(2, response.blockheaders[1].header.block_number)
            self.assertEqual(3, response.blockheaders[2].header.block_number)

            # Verify transactions_unconfirmed
            self.assertEqual(3, len(response.transactions_unconfirmed))
            # TODO: Verify expected order
            self.assertEqual(1014, response.transactions_unconfirmed[0].tx.transfer.amounts[0])
            self.assertEqual(1013, response.transactions_unconfirmed[1].tx.transfer.amounts[0])
            self.assertEqual(1012, response.transactions_unconfirmed[2].tx.transfer.amounts[0])

            # Verify transactions
            self.assertEqual(3, len(response.transactions))
            self.assertEqual(2, response.transactions[0].tx.fee)
            self.assertEqual(1, response.transactions[1].tx.fee)
            self.assertEqual(2, response.transactions[2].tx.fee)

            self.assertEqual(302, response.transactions[0].tx.transfer.amounts[0])
            self.assertEqual(301, response.transactions[1].tx.transfer.amounts[0])
            self.assertEqual(202, response.transactions[2].tx.transfer.amounts[0])


    def test_GetTokenTxn_Error(self):
        p2p_factory = Mock(spec=P2PFactory)
        p2p_factory.sync_state = SyncState()
        p2p_factory.num_connections = 23
        p2p_factory.block_processor = Mock()

        chain_manager = Mock(spec=ChainManager)
        chain_manager.height = 0

        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(chain_manager)
        qsc_node._p2pfactory = p2p_factory
        qsc_node._block_processor = p2p_factory.block_processor

        service = PublicAPIService(qsc_node)
        request = qsc_pb2.TokenTxnReq()
        context = Mock(spec=ServicerContext)
        context.set_code = MagicMock()

        service.GetTokenTxn(request=request, context=context)
        context.set_code.assert_called_with(StatusCode.INVALID_ARGUMENT)

    @patch('qsc.core.config.DevConfig', new_callable=PropertyMock)
    def test_getMiniTransactionsByAddress(self, mock_dev_config):
        mock_dev_config.data_per_page = 5
        with set_qsc_dir('no_data'):
            db_state = State()

            p2p_factory = Mock(spec=P2PFactory)
            p2p_factory.block_processor = Mock(spec=BlockProcessor)

            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._block_processor = p2p_factory.block_processor
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            # Find a transaction
            alice_key = get_alice_key(8)

            context = Mock(spec=ServicerContext)
            bob_key = get_bob_key(4)
            txs = []
            for i in range(0, 100):
                tx = TransferTransaction.create(addrs_to=[bob_key.address],
                                                amounts=[10],
                                                message_data=None,
                                                fee=0,
                                                public_key=alice_key.pk)
                tx.sign(alice_key)
                txs.append(tx)
            addresses_set = {bob_key.address, alice_key.address}
            block = Block.create(config.dev, 10, b'', 100000000, txs,
                                 alice_key.address, seed_height=0, seed_hash=None)
            state_container = chain_manager.new_state_container(addresses_set,
                                                                5,
                                                                True,
                                                                None)
            for tx in txs:
                chain_manager.update_state_container(tx, state_container)

                address_state = state_container.addresses_state[tx.addr_from]
                state_container.paginated_tx_hash.insert(address_state, tx.txhash)

                address_state = state_container.addresses_state[tx.addrs_to[0]]
                state_container.paginated_tx_hash.insert(address_state, tx.txhash)
            state_container.paginated_tx_hash.put_paginated_data(None)
            OptimizedAddressState.put_optimized_addresses_state(db_state, state_container.addresses_state)

            TransactionMetadata.update_tx_metadata(db_state, block, None)
            request = qsc_pb2.GetMiniTransactionsByAddressReq(address=alice_key.address,
                                                              item_per_page=10,
                                                              page_number=1)
            response = service.GetMiniTransactionsByAddress(request=request, context=context)
            context.set_code.assert_not_called()

            self.assertEqual(len(response.mini_transactions), 10)
            for i in range(0, 10):
                self.assertEqual(bin2hstr(txs[len(txs) - i - 1].txhash),
                                 response.mini_transactions[i].transaction_hash)
            self.assertEqual(response.balance, 0)

            TransactionMetadata.update_tx_metadata(db_state, block, None)
            request = qsc_pb2.GetMiniTransactionsByAddressReq(address=alice_key.address,
                                                              item_per_page=8,
                                                              page_number=3)
            response = service.GetMiniTransactionsByAddress(request=request, context=context)
            context.set_code.assert_not_called()

            self.assertEqual(len(response.mini_transactions), 8)
            for i in range(0, 8):
                self.assertEqual(bin2hstr(txs[len(txs) - i - 17].txhash),
                                 response.mini_transactions[i].transaction_hash)
            self.assertEqual(response.balance, 0)

    def test_getTransaction(self):
        db_state = Mock(spec=State)
        db_state.get_tx_metadata = MagicMock(return_value=None)
        db_state.get_block = MagicMock(return_value=None)

        p2p_factory = Mock(spec=P2PFactory)
        p2p_factory.block_processor = Mock(spec=BlockProcessor)

        chain_manager = ChainManager(db_state)

        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(chain_manager)
        qsc_node._p2pfactory = p2p_factory
        qsc_node._block_processor = p2p_factory.block_processor
        qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

        service = PublicAPIService(qsc_node)

        # Find an address
        bob_key = get_bob_key()

        # Find a transaction
        alice_key = get_alice_key()
        db_state.address_used = MagicMock(return_value=False)
        tx1 = TransferTransaction.create(
            addrs_to=[bob_key.address],
            amounts=[125],
            message_data=None,
            fee=19,
            public_key=bob_key.pk,
            master_addr=alice_key.address)

        chain_manager.tx_pool.transaction_pool = [(0, TransactionInfo(tx1, 0))]

        context = Mock(spec=ServicerContext)
        request = qsc_pb2.GetTransactionReq()
        request.tx_hash = tx1.txhash
        response = service.GetTransaction(request=request, context=context)
        context.set_code.assert_not_called()
        self.assertIsNotNone(response.tx)
        self.assertEqual('transfer', response.tx.WhichOneof('transactionType'))
        self.assertEqual(alice_key.address, response.tx.master_addr)
        self.assertEqual(bob_key.pk, response.tx.public_key)
        self.assertEqual(tx1.txhash, response.tx.transaction_hash)
        self.assertEqual(b'', response.tx.signature)

        self.assertEqual(bob_key.address, response.tx.transfer.addrs_to[0])
        self.assertEqual(125, response.tx.transfer.amounts[0])
        self.assertEqual(19, response.tx.fee)

    def test_getBalance(self):
        with set_qsc_dir('no_data'):
            db_state = State()
            alice_key = get_alice_key()
            optimized_address_state = OptimizedAddressState.create(address=alice_key.address,
                                                                   nonce=25,
                                                                   balance=10,
                                                                   ots_bitfield_used_page=0,
                                                                   transaction_hash_count=0,
                                                                   tokens_count=0,
                                                                   lattice_pk_count=0,
                                                                   slaves_count=0,
                                                                   multi_sig_address_count=0)
            addresses_state = {optimized_address_state.address: optimized_address_state}
            OptimizedAddressState.put_optimized_addresses_state(db_state, addresses_state)

            p2p_factory = Mock(spec=P2PFactory)
            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetAddressStateReq()
            service.GetAddressState(request=request, context=context)
            context.set_code.assert_called()
            context.set_details.assert_called()

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetBalanceReq()
            request.address = get_alice_key().address
            response = service.GetBalance(request=request, context=context)
            context.set_code.assert_not_called()

            self.assertEqual(10, response.balance)



    def _ots_qsc_node(self, db_state):
        qsc_node = QRLNode(mining_address=b'')
        qsc_node.set_chain_manager(ChainManager(db_state))
        return qsc_node

    def test_getOTS_prefers_onchain_bitfield(self):
        """
        GetOTS returns the on-chain bitfield result and does not fall back to
        deriving the index from signatures.
        """
        with set_qsc_dir('no_data'):
            db_state = State()
            alice_key = get_alice_key()
            optimized_address_state = OptimizedAddressState.create(address=alice_key.address,
                                                                   nonce=0,
                                                                   balance=0,
                                                                   ots_bitfield_used_page=0,
                                                                   transaction_hash_count=0,
                                                                   tokens_count=0,
                                                                   lattice_pk_count=0,
                                                                   slaves_count=0,
                                                                   multi_sig_address_count=0)
            AddressState.put_addresses_state(db_state, {alice_key.address: optimized_address_state})

            qsc_node = self._ots_qsc_node(db_state)
            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetOTSReq(address=alice_key.address)

            qsc_node.get_OTS_from_signatures = Mock(return_value=42)
            response = service.GetOTS(request=request, context=context)

            self.assertEqual(0, response.next_unused_ots_index)
            qsc_node.get_OTS_from_signatures.assert_not_called()


    def _reserved_ots_setup(self):
        db_state = State()
        alice_key = get_alice_key()  # height 6 -> 64 keys, 63 is reserved
        optimized_address_state = OptimizedAddressState.create(address=alice_key.address,
                                                               nonce=0,
                                                               balance=0,
                                                               ots_bitfield_used_page=0,
                                                               transaction_hash_count=0,
                                                               tokens_count=0,
                                                               lattice_pk_count=0,
                                                               slaves_count=0,
                                                               multi_sig_address_count=0)
        AddressState.put_addresses_state(db_state, {alice_key.address: optimized_address_state})
        qsc_node = self._ots_qsc_node(db_state)
        return qsc_node, PublicAPIService(qsc_node), alice_key

    def test_getOTS_does_not_hand_out_reserved_key_from_bitfield(self):
        """
        Node-level enforcement: once only the reserved key(s) remain, GetOTS
        reports no unused index so clients cannot consume the sweep reserve.
        """
        with set_qsc_dir('no_data'):
            qsc_node, service, alice_key = self._reserved_ots_setup()
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetOTSReq(address=alice_key.address)

            qsc_node._chain_manager.get_unused_ots_index2 = Mock(return_value=63)
            response = service.GetOTS(request=request, context=context)

            self.assertFalse(response.unused_ots_index_found)

    def test_getOTS_does_not_hand_out_reserved_key_from_fallback(self):
        """
        The signature-derived fallback is clamped too, otherwise a restored
        wallet would be told the reserved key is the next one to use.
        """
        with set_qsc_dir('no_data'):
            qsc_node, service, alice_key = self._reserved_ots_setup()
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetOTSReq(address=alice_key.address)

            qsc_node.get_ots = Mock(return_value=([], None, False))
            qsc_node.get_OTS_from_signatures = Mock(return_value=63)
            response = service.GetOTS(request=request, context=context)

            self.assertFalse(response.unused_ots_index_found)


    def test_getOTS_rate_limited(self):
        with set_qsc_dir('no_data'):
            qsc_node, service, alice_key = self._reserved_ots_setup()
            context = Mock(spec=ServicerContext)
            context.peer.return_value = 'ipv4:1.2.3.4:1234'
            request = qsc_pb2.GetOTSReq(address=alice_key.address)

            with patch.object(config.user, 'public_api_ots_rate_limit', 2):
                service.GetOTS(request=request, context=context)
                service.GetOTS(request=request, context=context)
                response = service.GetOTS(request=request, context=context)

            context.set_code.assert_called_with(StatusCode.RESOURCE_EXHAUSTED)
            context.set_details.assert_called_with('rate limit exceeded')
            self.assertFalse(response.unused_ots_index_found)

    def test_parseAddress_slhdsa(self):
        with set_qsc_dir('no_data'):
            qsc_node = self._ots_qsc_node(State())
            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)

            from qsc.crypto import slhdsa
            from qsc.crypto.address import address_from_pk
            pk, _ = slhdsa.generate_keypair()
            request = qsc_pb2.ParseAddressReq(address=address_from_pk(pk))
            response = service.ParseAddress(request=request, context=context)

            self.assertTrue(response.is_valid)
            self.assertEqual('PQC', response.desc.signature_scheme)
            self.assertEqual('SHA2-512', response.desc.address_format)

    def test_getOTS_slhdsa_has_no_ots(self):
        with set_qsc_dir('no_data'):
            qsc_node = self._ots_qsc_node(State())
            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)
            context.peer.return_value = 'ipv4:1.2.3.4:1'

            from qsc.crypto import slhdsa
            from qsc.crypto.address import address_from_pk
            pk, _ = slhdsa.generate_keypair()
            request = qsc_pb2.GetOTSReq(address=address_from_pk(pk))
            response = service.GetOTS(request=request, context=context)

            self.assertFalse(response.unused_ots_index_found)

    def test_getHeight(self):
        with set_qsc_dir('no_data'):
            db_state = State()
            alice_key = get_alice_key()
            optimized_address_state = OptimizedAddressState.create(address=alice_key.address,
                                                                   nonce=25,
                                                                   balance=10,
                                                                   ots_bitfield_used_page=0,
                                                                   transaction_hash_count=0,
                                                                   tokens_count=0,
                                                                   lattice_pk_count=0,
                                                                   slaves_count=0,
                                                                   multi_sig_address_count=0)
            addresses_state = {optimized_address_state.address: optimized_address_state}
            AddressState.put_addresses_state(db_state, addresses_state)

            p2p_factory = Mock(spec=P2PFactory)
            chain_manager = ChainManager(db_state)
            chain_manager._last_block = Mock()
            chain_manager._last_block.block_number = 100

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)
            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetHeightReq()
            response = service.GetHeight(request=request, context=context)
            self.assertEqual(response.height, 100)

    def test_getBlock(self):
        with set_qsc_dir('no_data'):
            db_state = State()

            p2p_factory = Mock(spec=P2PFactory)
            p2p_factory.block_processor = Mock(spec=BlockProcessor)

            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._block_processor = p2p_factory.block_processor
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            alice_key = get_alice_key()
            b = Block.create(dev_config=config.dev,
                             block_number=1,
                             prev_headerhash=sha256(b'reveal'),
                             prev_timestamp=10,
                             transactions=[],
                             miner_address=alice_key.address,
                             seed_height=0,
                             seed_hash=None)
            Block.put_block(db_state, b, None)
            db_state.get_block = MagicMock(return_value=b)

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetBlockReq(header_hash=b.headerhash)
            response = service.GetBlock(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertEqual(1, response.block.header.block_number)

    def test_getBlockByNumber(self):
        with set_qsc_dir('no_data'):
            db_state = State()

            p2p_factory = Mock(spec=P2PFactory)
            p2p_factory.block_processor = Mock(spec=BlockProcessor)

            chain_manager = ChainManager(db_state)

            qsc_node = QRLNode(mining_address=b'')
            qsc_node.set_chain_manager(chain_manager)
            qsc_node._p2pfactory = p2p_factory
            qsc_node._block_processor = p2p_factory.block_processor
            qsc_node._peer_addresses = ['127.0.0.1', '192.168.1.1']

            service = PublicAPIService(qsc_node)

            alice_key = get_alice_key()
            b = Block.create(dev_config=config.dev,
                             block_number=1,
                             prev_headerhash=sha256(b'reveal'),
                             prev_timestamp=10,
                             transactions=[],
                             miner_address=alice_key.address,
                             seed_height=0,
                             seed_hash=None)
            Block.put_block(db_state, b, None)
            Block.put_block_number_mapping(db_state,
                                           b.block_number,
                                           qsc_pb2.BlockNumberMapping(headerhash=b.headerhash),
                                           None)
            db_state.get_block_by_number = MagicMock(return_value=b)

            context = Mock(spec=ServicerContext)
            request = qsc_pb2.GetBlockByNumberReq(block_number=b.block_number)
            response = service.GetBlockByNumber(request=request, context=context)
            context.set_code.assert_not_called()
            self.assertEqual(1, response.block.header.block_number)
