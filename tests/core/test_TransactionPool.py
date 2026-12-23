# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.Block import Block
from qsc.core.State import State
from qsc.core.ChainManager import ChainManager
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.TransactionPool import TransactionPool
from tests.misc.helper import replacement_getTime, set_qsc_dir, get_alice_key, get_bob_key
from tests.misc.MockHelper.mock_function import MockFunction


def make_tx(txhash=b'hashbrownies', fee=1, autospec=TransferTransaction, PK=b'publickey', **kwargs):
    return Mock(autospec=autospec, txhash=txhash, fee=fee, PK=PK, **kwargs)


def replacement_from_pbdata(protobuf_tx):
    return protobuf_tx


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestTransactionPool(TestCase):
    """
    TransactionPool sits between incoming Transactions from the network and Blocks.
    First, incoming Transactions are pending Transactions and go into TransactionPool.pending_tx_pool.
    The TxnProcessor has to validate them. Once they are validated, the TxnProcessor puts them into
    TransactionPool.transaction_pool, where they wait to be put into the next mined Block.
    """

    def setUp(self):
        self.txpool = TransactionPool(None)

    def test_add_tx_to_pool(self):
        tx = make_tx(size=10)
        result = self.txpool.add_tx_to_pool(tx, 1, replacement_getTime())
        self.assertTrue(result)
        self.assertEqual(len(self.txpool.transactions), 1)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx.size)

    def test_zero_fee_slash_bypasses_positive_relay_minimum(self):
        previous = config.user.transaction_minimum_fee
        self.addCleanup(setattr, config.user, 'transaction_minimum_fee', previous)
        config.user.transaction_minimum_fee = 100
        slash = SlashTransaction()
        slash._data.fee = 0
        slash._data.transaction_hash = b'slash'
        self.assertTrue(self.txpool.update_pending_tx_pool(slash, '1.1.1.1'))
        self.assertTrue(self.txpool.add_tx_to_pool(slash, 1, replacement_getTime()))
        free = make_tx(txhash=b'free', fee=0, size=10)
        self.assertFalse(self.txpool.update_pending_tx_pool(free, '1.1.1.1'))
        self.assertFalse(self.txpool.add_tx_to_pool(free, 1, replacement_getTime()))

    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', autospec=True)
    def test_add_tx_to_pool_while_full(self, m_is_full_func):
        m_is_full_func.return_value = True
        tx = make_tx()
        result = self.txpool.add_tx_to_pool(tx, 1, replacement_getTime())
        self.assertFalse(result)  # refused to add to the pool
        self.assertEqual(len(self.txpool.transactions), 0)  # remains untouched

    @patch('qsc.core.TransactionPool.config', autospec=True)
    def test_is_full_transaction_pool_by_pool_size(self, m_config):
        m_config.user.transaction_pool_size = 2
        m_config.user.transaction_pool_size_in_bytes = 200

        result = self.txpool.is_full_transaction_pool()
        self.assertFalse(result)

        tx1 = make_tx(fee=1, size=5)
        tx2 = make_tx(fee=2, size=15)
        tx3 = make_tx(fee=3, size=10)

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        self.txpool.add_tx_to_pool(tx2, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size)

        # A full pool evicts its cheapest entry for a better fee rate.
        self.assertTrue(self.txpool.add_tx_to_pool(tx3, 1, replacement_getTime()))
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx3.size)

        result = self.txpool.is_full_transaction_pool()
        self.assertTrue(result)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    def test_is_full_transaction_pool_by_pool_size_in_bytes(self, m_config):
        m_config.user.transaction_pool_size = 200
        m_config.user.transaction_pool_size_in_bytes = 20

        result = self.txpool.is_full_transaction_pool()
        self.assertFalse(result)

        tx1 = make_tx(fee=1, size=5)
        tx2 = make_tx(fee=2, size=15)
        # Large enough that the pool is still over its byte limit after eviction.
        tx3 = make_tx(fee=3, size=20)

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        self.txpool.add_tx_to_pool(tx2, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size)

        # A full pool evicts its cheapest entry for a better fee rate.
        self.assertTrue(self.txpool.add_tx_to_pool(tx3, 1, replacement_getTime()))
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx3.size)

        result = self.txpool.is_full_transaction_pool()
        self.assertTrue(result)

    def test_get_tx_index_from_pool(self):
        tx1 = make_tx(txhash=b'red', size=5)
        tx2 = make_tx(txhash=b'blue', size=15)
        tx3 = make_tx(txhash=b'qrlpink', size=10)

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        self.txpool.add_tx_to_pool(tx2, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size)

        self.txpool.add_tx_to_pool(tx3, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size + tx3.size)

        idx = self.txpool.get_tx_index_from_pool(b'qrlpink')
        self.assertEqual(idx, 2)

        idx = self.txpool.get_tx_index_from_pool(b'red')
        self.assertEqual(idx, 0)

        idx = self.txpool.get_tx_index_from_pool(b'ultraviolet')
        self.assertEqual(idx, -1)

    def test_remove_tx_from_pool(self):
        tx1 = make_tx(txhash=b'red', size=5)
        tx2 = make_tx(txhash=b'blue', size=15)
        tx3 = make_tx(txhash=b'qrlpink', size=10)

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        # If we try to remove a tx that wasn't there, the transaction pool should be untouched
        self.assertEqual(len(self.txpool.transaction_pool), 1)
        self.txpool.remove_tx_from_pool(tx2)
        self.assertEqual(len(self.txpool.transaction_pool), 1)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        # Now let's remove a tx from the heap. The size should decrease.
        self.txpool.add_tx_to_pool(tx2, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size)

        self.txpool.add_tx_to_pool(tx3, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size + tx3.size)

        self.assertEqual(len(self.txpool.transaction_pool), 3)
        self.txpool.remove_tx_from_pool(tx2)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx3.size)

        self.assertEqual(len(self.txpool.transaction_pool), 2)

    @patch('qsc.core.TransactionPool.TransactionPool.is_full_pending_transaction_pool', autospec=True)
    def test_update_pending_tx_pool(self, m_is_full_pending_transaction_pool):
        tx1 = make_tx(size=10)
        ip = '127.0.0.1'
        m_is_full_pending_transaction_pool.return_value = False

        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, 0)

        # Due to the straightforward way the function is written, no special setup is needed to get the tx to go in.
        result = self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertTrue(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, tx1.size)

        # If we try to re-add the same tx to the pending_tx_pool, though, it should fail.
        result = self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertFalse(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, tx1.size)

    @patch('qsc.core.TransactionPool.TransactionPool.is_full_pending_transaction_pool', autospec=True)
    def test_update_pending_tx_pool_tx_already_validated(self, m_is_full_pending_transaction_pool):
        """
        If the tx is already in TransactionPool.transaction_pool, do not add it to pending_tx_pool.
        """
        tx1 = make_tx(size=10)
        ip = '127.0.0.1'
        m_is_full_pending_transaction_pool.return_value = False

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        result = self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertFalse(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, 0)

    @patch('qsc.core.TransactionPool.TransactionPool.is_full_pending_transaction_pool', autospec=True)
    def test_update_pending_tx_pool_is_full_already(self, m_is_full_pending_transaction_pool):
        tx1 = make_tx(size=10)
        ip = '127.0.0.1'
        m_is_full_pending_transaction_pool.return_value = True

        result = self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertFalse(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, 0)

    @patch('qsc.core.TransactionPool.logger')
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_pending_transaction_pool', autospec=True)
    def test_update_pending_tx_pool_rejects_coinbase_txs(self, m_is_full_pending_transaction_pool, m_logger):
        tx1 = CoinBase()
        ip = '127.0.0.1'
        m_is_full_pending_transaction_pool.return_value = False

        result = self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertFalse(result)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, 0)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    def test_is_full_pending_transaction_pool(self, m_config):
        """
        pending_transaction_pool_size is 3, and pending_transaction_pool_reserve is subtracted out of that, so it's 2.
        Trying to add in 3 transactions with ignore_reserve=True will fail, but if ignore_reserve=False, it will go in.
        However, after that, adding even more transactions will always fail.
        """
        m_config.user.pending_transaction_pool_size = 3
        m_config.user.pending_transaction_pool_size_in_bytes = 300
        m_config.user.pending_transaction_pool_reserve = 1

        tx4 = make_tx(txhash=b'red', size=5)
        tx1 = make_tx(txhash=b'green', size=15)
        tx3 = make_tx(txhash=b'blue', size=10)
        tx2 = make_tx(txhash=b'pink', size=20)
        ip = '127.0.0.1'

        self.txpool.update_pending_tx_pool(tx1, ip)
        self.txpool.update_pending_tx_pool(tx2, ip)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, tx1.size + tx2.size)

        # A full pool evicts its cheapest entry (tx2: 1/20) for tx3 (1/10).
        result = self.txpool.update_pending_tx_pool(tx3, ip, ignore_reserve=True)
        self.assertTrue(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, tx1.size + tx3.size)
        self.assertNotIn(tx2.txhash, self.txpool.pending_tx_pool_hash)

        # The hard limit still has room for one entry.
        result = self.txpool.update_pending_tx_pool(tx4, ip, ignore_reserve=False)
        self.assertTrue(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes,
                         tx1.size + tx3.size + tx4.size)

        # At the hard limit tx5 (1/5) beats tx1 (1/15) and displaces it.
        tx5 = make_tx(txhash=b'grey', size=5)
        result = self.txpool.update_pending_tx_pool(tx5, ip, ignore_reserve=False)
        self.assertTrue(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes,
                         tx3.size + tx4.size + tx5.size)

        # Equal fee rate does not win: a full pool still refuses it.
        tx6 = make_tx(txhash=b'black', size=10)
        result = self.txpool.update_pending_tx_pool(tx6, ip, ignore_reserve=False)
        self.assertFalse(result)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes,
                         tx3.size + tx4.size + tx5.size)

    def test_duplicate_pending_tx_does_not_evict_another_tx(self):
        previous = (config.user.pending_transaction_pool_size,
                    config.user.pending_transaction_pool_reserve,
                    config.user.pending_transaction_pool_size_in_bytes)
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_size', previous[0])
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_reserve', previous[1])
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_size_in_bytes', previous[2])
        config.user.pending_transaction_pool_size = 2
        config.user.pending_transaction_pool_reserve = 0
        config.user.pending_transaction_pool_size_in_bytes = 10 ** 9
        ip = '127.0.0.1'
        low = make_tx(txhash=b'lowfee', fee=1, size=10)
        high = make_tx(txhash=b'highfee', fee=10, size=10)
        self.assertTrue(self.txpool.update_pending_tx_pool(low, ip, ignore_reserve=False))
        self.assertTrue(self.txpool.update_pending_tx_pool(high, ip, ignore_reserve=False))

        # A replay of a transaction that is already pending is still a duplicate
        # and must be refused without displacing the cheaper entry.
        self.assertFalse(self.txpool.update_pending_tx_pool(high, ip, ignore_reserve=False))
        self.assertIn(low.txhash, self.txpool.pending_tx_pool_hash)
        self.assertEqual(2, len(self.txpool.pending_tx_pool_hash))

    def test_pending_eviction_keeps_heap_order(self):
        previous = (config.user.pending_transaction_pool_size,
                    config.user.pending_transaction_pool_reserve,
                    config.user.pending_transaction_pool_size_in_bytes)
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_size', previous[0])
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_reserve', previous[1])
        self.addCleanup(setattr, config.user, 'pending_transaction_pool_size_in_bytes', previous[2])
        config.user.pending_transaction_pool_size = 11
        config.user.pending_transaction_pool_reserve = 0
        config.user.pending_transaction_pool_size_in_bytes = 10 ** 9
        ip = '127.0.0.1'
        # This insertion order puts the cheapest entry at a middle heap index.
        fees = [881, 495, 488, 583, 133, 11, 249, 580, 179, 288, 259]
        for index, fee in enumerate(fees):
            self.assertTrue(self.txpool.update_pending_tx_pool(
                make_tx(txhash=index.to_bytes(2, 'big'), fee=fee, size=10),
                ip, ignore_reserve=False))
        self.assertTrue(self.txpool.update_pending_tx_pool(
            make_tx(txhash=b'new', fee=10000, size=10), ip, ignore_reserve=False))

        selected = []
        while self.txpool.pending_tx_pool_hash:
            selected.append(self.txpool.get_pending_transaction()[0].fee)
        # The miner must still pop transactions in descending fee order.
        expected = sorted([fee for fee in fees if fee != 11] + [10000], reverse=True)
        self.assertEqual(expected, selected)

    @patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
    def test_get_pending_transaction(self):
        """
        Getting a pending transaction also removes it from the TransactionPool.
        Because it may return a single None, or two variables, a funny hack is used in TxnProcessor where the return
        from this function is stored in one variable then unpacked later if it is not None.
        """
        tx1 = make_tx(size=5)
        ip = '127.0.0.1'
        self.txpool.update_pending_tx_pool(tx1, ip)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, tx1.size)

        self.assertEqual(len(self.txpool.pending_tx_pool_hash), 1)
        tx_timestamp = self.txpool.get_pending_transaction()
        self.assertEqual(tx_timestamp[0], tx1)
        self.assertEqual(len(self.txpool.pending_tx_pool_hash), 0)
        self.assertEqual(self.txpool._pending_tx_pool_size_in_bytes, 0)

        tx_timestamp = self.txpool.get_pending_transaction()
        self.assertIsNone(tx_timestamp)


    def test_get_pending_ots_index_none(self):
        alice = get_alice_key()
        self.assertIsNone(self.txpool.get_pending_ots_index(alice.address))

    def test_get_pending_ots_index_ignores_other_signers(self):
        alice = get_alice_key()
        bob = get_bob_key()

        tx = TransferTransaction.create(addrs_to=[alice.address],
                                        amounts=[1],
                                        message_data=None,
                                        fee=1,
                                        public_key=bob.pk)
        tx.sign(bob)
        self.txpool.add_tx_to_pool(tx, 1, replacement_getTime())

        self.assertIsNone(self.txpool.get_pending_ots_index(alice.address))
        self.assertEqual(tx.ots_key, self.txpool.get_pending_ots_index(bob.address))

    def test_get_pending_transactions(self):
        alice = get_alice_key()
        bob = get_bob_key()

        tx1 = TransferTransaction.create(addrs_to=[bob.address],
                                         amounts=[1],
                                         message_data=None,
                                         fee=1,
                                         public_key=alice.pk)
        tx1.sign(alice)
        tx2 = TransferTransaction.create(addrs_to=[alice.address],
                                         amounts=[1],
                                         message_data=None,
                                         fee=1,
                                         public_key=bob.pk)
        tx2.sign(bob)

        self.txpool.add_tx_to_pool(tx1, 1, replacement_getTime())
        self.txpool.update_pending_tx_pool(tx2, '127.0.0.1')

        hashes = {tx.txhash for tx in self.txpool.get_pending_transactions()}
        self.assertEqual({tx1.txhash, tx2.txhash}, hashes)

    @patch('qsc.core.TransactionPool.logger')
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', return_value=make_tx())
    @patch('qsc.core.TransactionPool.TransactionPool.add_tx_to_pool', return_value=True)
    def test_add_tx_from_block_to_pool(self, m_add_tx_to_pool, m_from_pbdata, m_logger):
        m_block = Mock(autospec=Block, block_number=5, headerhash=b'test block header')
        m_block.transactions = [CoinBase(), make_tx(), make_tx()]

        self.txpool.add_tx_from_block_to_pool(m_block, 5)

        self.assertEqual(m_add_tx_to_pool.call_count, 2)  # 2 because the function ignores the Coinbase tx

        # If there is a problem adding to the tx_pool, the logger should be invoked.
        m_add_tx_to_pool.return_value = False
        self.txpool.add_tx_from_block_to_pool(m_block, 5)
        m_logger.warning.assert_called()

    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_remove_tx_in_block_from_pool(self):
        m_block = Mock(autospec=Block)
        tx1 = make_tx(name='Mock TX 1', ots_key=1, PK=b'pk', size=5)
        tx2 = make_tx(name='Mock TX 2', ots_key=2, PK=b'pk', size=10)
        m_block.transactions = [CoinBase(), tx1, tx2]

        # To remove the tx from the pool we have to add it first!
        self.txpool.add_tx_to_pool(tx1, 5)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size)

        self.txpool.add_tx_to_pool(tx2, 5)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, tx1.size + tx2.size)
        self.assertEqual(len(self.txpool.transaction_pool), 2)

        self.txpool.remove_tx_in_block_from_pool(m_block)
        self.assertEqual(len(self.txpool.transaction_pool), 0)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes, 0)

    @patch('qsc.core.TransactionInfo.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    def test_check_stale_txn(self, m_is_full_transaction_pool, m_config):
        """
        Stale Transactions are Transactions that were supposed to go into block 5, but for some reason didn't make it.
        They languish in TransactionPool until check_stale_txn() checks the Pool and updates the tx_info to make them
        go into a higher block.
        For each stale transaction, P2PFactory.broadcast_tx() will be called.
        """

        # Redefine at what point should txs be considered stale
        m_config.user.stale_transaction_threshold = 2
        bob_key = get_bob_key(4)
        alice_key = get_alice_key(4)

        tx1 = TransferTransaction.create(addrs_to=[bob_key.address], amounts=[1000000],
                                         message_data=None, fee=1, public_key=alice_key.pk)
        tx1.sign(alice_key)
        tx2 = TransferTransaction.create(addrs_to=[bob_key.address], amounts=[10000],
                                         message_data=None, fee=1, public_key=alice_key.pk)
        tx2.sign(alice_key)
        m_broadcast_tx = Mock(name='Mock Broadcast TX function (in P2PFactory)')
        self.txpool.add_tx_to_pool(tx1, 5)
        self.txpool.add_tx_to_pool(tx2, 5)
        self.txpool.set_broadcast_tx(m_broadcast_tx)

        with set_qsc_dir('no_data'):
            state = State()
            chain_manager = ChainManager(state)
            self.txpool.check_stale_txn(chain_manager.new_state_container, chain_manager.update_state_container, 8)

            self.assertEqual(m_broadcast_tx.call_count, 0)

            m = MockFunction()
            bob_address_state = OptimizedAddressState.get_default(bob_key.address)
            bob_address_state.pbdata.balance = 1000000000000
            m.put(bob_key.address, bob_address_state)
            chain_manager.get_optimized_address_state = m.get
            tx3 = TransferTransaction.create(addrs_to=[alice_key.address], amounts=[10000],
                                             message_data=None, fee=1, public_key=bob_key.pk)
            tx3.sign(bob_key)
            self.txpool.add_tx_to_pool(tx3, 5)
            self.txpool.check_stale_txn(chain_manager.new_state_container, chain_manager.update_state_container, 8)

            self.assertEqual(m_broadcast_tx.call_count, 1)


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestTransactionPoolRemoveTxInBlockFromPool(TestCase):
    @patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
    def setUp(self):

        self.txpool = TransactionPool(None)

        self.tx_3907 = make_tx(name='Mock TX 3907', txhash=b'h3907', ots_key=3907, size=5)

        self.tx_4095 = make_tx(name='Mock TX 4095', txhash=b'h4095', ots_key=4095, size=15)
        self.tx_4096 = make_tx(name='Mock TX 4096', txhash=b'h4096', ots_key=4096, size=10)
        self.tx_4097 = make_tx(name='Mock TX 4097', txhash=b'h4097', ots_key=4097, size=20)
        self.tx_4098 = make_tx(name='Mock TX 4098', txhash=b'h4098', ots_key=4098, size=30)
        self.tx_4099 = make_tx(name='Mock TX 4099', txhash=b'h4099', ots_key=4099, size=25)
        self.tx_4100 = make_tx(name='Mock TX 4100', txhash=b'h4100', ots_key=4100, size=40)
        self.tx_4200 = make_tx(name='Mock TX 4200', txhash=b'h4200', ots_key=4200, size=100)

        # To remove the tx from the pool we have to add it first!
        self.txpool.add_tx_to_pool(self.tx_4095, 5)
        self.txpool.add_tx_to_pool(self.tx_4096, 5)
        self.txpool.add_tx_to_pool(self.tx_4097, 5)
        self.txpool.add_tx_to_pool(self.tx_4098, 5)
        self.txpool.add_tx_to_pool(self.tx_4099, 5)
        self.txpool.add_tx_to_pool(self.tx_4100, 5)
        self.txpool.add_tx_to_pool(self.tx_4200, 5)

        self.transaction_pool_current_size_in_bytes = self.txpool._transaction_pool_size_in_bytes

    @patch('qsc.core.TransactionPool.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_block_4098_4099(self, m_is_full_transaction_pool, m_config):
        """
        TxPool = [4095-4100, 4200]
        Block = [4098, 4099]
        TxPool Afterwards = [4095-4097, 4100, 4200]
        """
        # Ensure that a "large OTS index" is 4096
        m_config.dev.max_ots_tracking_index = 4096

        m_block = Mock(autospec=Block)
        m_block.transactions = [CoinBase(), self.tx_4098, self.tx_4099]

        print(self.txpool._transaction_pool_size_in_bytes, len(self.txpool.transaction_pool))
        self.txpool.remove_tx_in_block_from_pool(m_block)
        txs_in_txpool = [t[1].transaction for t in self.txpool.transaction_pool]

        self.assertEqual(len(self.txpool.transaction_pool), 5)
        self.assertNotIn(self.tx_4098, txs_in_txpool)
        self.assertNotIn(self.tx_4099, txs_in_txpool)
        self.assertEqual(self.txpool._transaction_pool_size_in_bytes,
                         self.transaction_pool_current_size_in_bytes - self.tx_4098.size - self.tx_4099.size)

        self.assertIn(self.tx_4095, txs_in_txpool)
        self.assertIn(self.tx_4096, txs_in_txpool)
        self.assertIn(self.tx_4097, txs_in_txpool)
        self.assertIn(self.tx_4100, txs_in_txpool)
        self.assertIn(self.tx_4200, txs_in_txpool)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_txpool_3907_block_4098_4099(self, m_is_full_transaction_pool, m_config):
        """
        TxPool = [3907, 4095-4100, 4200]
        Block = [4098, 4099]
        TxPool Afterwards = [3907, 4095-4097, 4100, 4200]
        """
        # Ensure that a "large OTS index" is 4096
        m_config.dev.max_ots_tracking_index = 4096

        m_block = Mock(autospec=Block)
        m_block.transactions = [CoinBase(), self.tx_4098, self.tx_4099]

        self.txpool.add_tx_to_pool(self.tx_3907, 5)

        self.txpool.remove_tx_in_block_from_pool(m_block)
        txs_in_txpool = [t[1].transaction for t in self.txpool.transaction_pool]

        # 3907 should also be in the Pool since it is exempt from the counter
        self.assertEqual(len(self.txpool.transaction_pool), 6)
        self.assertNotIn(self.tx_4098, txs_in_txpool)
        self.assertNotIn(self.tx_4099, txs_in_txpool)

        self.assertIn(self.tx_3907, txs_in_txpool)
        self.assertIn(self.tx_4095, txs_in_txpool)
        self.assertIn(self.tx_4096, txs_in_txpool)
        self.assertIn(self.tx_4097, txs_in_txpool)
        self.assertIn(self.tx_4100, txs_in_txpool)
        self.assertIn(self.tx_4200, txs_in_txpool)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_block_4200(self, m_is_full_transaction_pool, m_config):
        """
        TxPool = [3907, 4095-4100, 4200]
        Block = [4200]
        TxPool Afterwards = [3907, 4095-4100]
        """
        # Ensure that a "large OTS index" is 4096
        m_config.dev.max_ots_tracking_index = 4096

        m_block = Mock(autospec=Block)
        m_block.transactions = [CoinBase(), self.tx_4200]

        self.txpool.add_tx_to_pool(self.tx_3907, 5)

        self.txpool.remove_tx_in_block_from_pool(m_block)
        txs_in_txpool = [t[1].transaction for t in self.txpool.transaction_pool]

        self.assertEqual(len(self.txpool.transaction_pool), 7)
        self.assertIn(self.tx_3907, txs_in_txpool)
        self.assertIn(self.tx_4095, txs_in_txpool)
        self.assertIn(self.tx_4096, txs_in_txpool)
        self.assertIn(self.tx_4097, txs_in_txpool)
        self.assertIn(self.tx_4098, txs_in_txpool)
        self.assertIn(self.tx_4099, txs_in_txpool)
        self.assertIn(self.tx_4100, txs_in_txpool)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_txpool_4095_4096_4097_otherppl_block_4098_4099(self, m_is_full_transaction_pool, m_config):
        """
        TxPool = [4096-4100, 4200, 4095-4097_otherppl]
        Block = [4200]
        TxPool Afterwards = [4095, 4095-4097_otherppl]
        """
        # Ensure that a "large OTS index" is 4096
        m_config.dev.max_ots_tracking_index = 4096

        m_block = Mock(autospec=Block)
        m_block.transactions = [CoinBase(), self.tx_4200]

        tx_other_4095 = make_tx(name='Mock TX 4095', txhash=b'h4095_other', ots_key=4095, PK='otherppl', size=10)
        tx_other_4096 = make_tx(name='Mock TX 4096', txhash=b'h4096_other', ots_key=4096, PK='otherppl', size=15)
        tx_other_4097 = make_tx(name='Mock TX 4097', txhash=b'h4097_other', ots_key=4097, PK='otherppl', size=25)

        self.txpool.add_tx_to_pool(tx_other_4095, 5)
        self.txpool.add_tx_to_pool(tx_other_4096, 5)
        self.txpool.add_tx_to_pool(tx_other_4097, 5)

        self.txpool.remove_tx_in_block_from_pool(m_block)
        txs_in_txpool = [t[1].transaction for t in self.txpool.transaction_pool]

        self.assertEqual(len(self.txpool.transaction_pool), 9)
        self.assertIn(self.tx_4095, txs_in_txpool)
        self.assertIn(tx_other_4095, txs_in_txpool)
        self.assertIn(tx_other_4096, txs_in_txpool)
        self.assertIn(tx_other_4097, txs_in_txpool)
        self.assertIn(self.tx_4098, txs_in_txpool)
        self.assertIn(self.tx_4099, txs_in_txpool)
        self.assertIn(self.tx_4100, txs_in_txpool)

    @patch('qsc.core.TransactionPool.config', autospec=True)
    @patch('qsc.core.TransactionPool.TransactionPool.is_full_transaction_pool', return_value=False)
    @patch('qsc.core.txs.Transaction.Transaction.from_pbdata', new=replacement_from_pbdata)
    def test_block_1000(self, m_is_full_transaction_pool, m_config):
        """
        TxPool = [4095-4100, 4200]
        Block = [1000]
        TxPool Afterwards = [4095-4100, 4200]
        """
        # Ensure that a "large OTS index" is 4096
        m_config.dev.max_ots_tracking_index = 4096

        tx_1000 = make_tx(name='Mock TX 1000', txhash=b'h1000', ots_key=1000)
        m_block = Mock(autospec=Block)
        m_block.transactions = [CoinBase(), tx_1000]
        self.assertEqual(7, len(self.txpool.transaction_pool))

        self.txpool.remove_tx_in_block_from_pool(m_block)

        txs_in_txpool = [t[1].transaction for t in self.txpool.transaction_pool]
        self.assertEqual(7, len(txs_in_txpool))


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestReplacement(TestCase):
    """A stuck transaction can be bumped, but not for free."""

    SENDER = b'\x01' * 64

    def setUp(self):
        self.txpool = TransactionPool(None)

    def _pooled(self):
        # ``transactions`` is the heap's entries; the transaction is entry[1].
        return [entry[1].transaction for entry in self.txpool.transactions]

    def _tx(self, fee, nonce=1, size=100, sender=None, txhash=None):
        return make_tx(txhash=txhash or (b'tx-%d-%d' % (fee, nonce)),
                       fee=fee, size=size, nonce=nonce,
                       addr_from=sender or self.SENDER)

    def test_low_bump_is_rejected_and_the_original_stays(self):
        original = self._tx(1000)
        self.assertTrue(self.txpool.add_tx_to_pool(original, 1))
        # 9% is below the rule.
        weak = self._tx(1090, txhash=b'weak')
        self.assertFalse(self.txpool.add_tx_to_pool(weak, 1))
        self.assertEqual([original.txhash], [tx.txhash for tx in self._pooled()])

    def test_minimum_bump_replaces(self):
        original = self._tx(1000)
        self.assertTrue(self.txpool.add_tx_to_pool(original, 1))
        bumped = self._tx(TransactionPool.replacement_minimum_fee(1000), txhash=b'bumped')
        self.assertTrue(self.txpool.add_tx_to_pool(bumped, 1))
        self.assertEqual([bumped.txhash], [tx.txhash for tx in self._pooled()])
        self.assertEqual(TransactionPool.replacement_minimum_fee(1000), 1100)
        self.assertEqual(1, len(self._pooled()))

    def test_a_different_nonce_is_not_a_replacement(self):
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(1000, nonce=1), 1))
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(1000, nonce=2), 1))
        self.assertEqual(2, len(self._pooled()))

    def test_a_replacement_may_not_lower_the_fee_per_byte(self):
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(1000, size=100), 1))
        # 20% more fee but twice the size: the same block space would earn less.
        fatter = self._tx(1200, size=200, txhash=b'fat')
        self.assertFalse(self.txpool.add_tx_to_pool(fatter, 1))
        self.assertEqual(1, len(self._pooled()))

    def test_replacement_keeps_the_pool_ordered_by_fee(self):
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(500, nonce=1), 1))
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(900, nonce=2), 1))
        self.assertTrue(self.txpool.add_tx_to_pool(self._tx(2000, nonce=1, txhash=b'high'), 1))
        fees = [tx.fee for tx in self._pooled()]
        self.assertEqual([2000, 900], fees)

    def test_the_same_transaction_is_not_added_twice(self):
        tx = self._tx(1000)
        self.assertTrue(self.txpool.add_tx_to_pool(tx, 1))
        self.assertFalse(self.txpool.add_tx_to_pool(tx, 1))
        self.assertEqual(1, len(self._pooled()))
