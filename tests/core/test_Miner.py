from unittest import TestCase

from unittest.mock import Mock, patch, MagicMock
from pyqryptonight.pyqryptonight import StringToUInt256

import unittest.mock as mock
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.Block import Block
from qsc.core.misc import logger
from qsc.core.ChainManager import ChainManager
from qsc.core.StateContainer import StateContainer
from qsc.core.Miner import Miner
from qsc.core.TransactionPool import TransactionPool
from qsc.core.misc.helper import parse_qaddress
from qsc.core.node import POW
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_alice_xmss, get_bob_xmss, replacement_getTime

logger.initialize_default()


alice = get_alice_xmss()
bob = get_bob_xmss()


@patch('qsc.core.Miner.logger')
@patch('qsc.core.misc.ntp.getTime')
class TestMiner(TestCase):
    def setUp(self):
        self.time = 1728271370
        self.m_mining_qaddress = alice.qaddress
        self.m_mining_address = parse_qaddress(self.m_mining_qaddress)

        self.chain_manager = Mock(spec=ChainManager)
        self.chain_manager.get_block_size_limit.return_value = 500
        self.chain_manager.get_config_by_block_number.return_value = config.dev
        self.chain_manager.get_block_by_number.return_value = Mock(autospec=Block,
                                                                   block_number=0,
                                                                   headerhash=bytes(32))
        self.chain_manager.compute_block_state_root.return_value = bytes(32)
        self.chain_manager.next_base_fee.return_value = 0

        self.parent_block = Block()
        self.parent_difficulty = StringToUInt256('0')  # tuple (0,0,0,0,0...) length 32

        self.m_pre_block_logic = Mock(spec=POW.pre_block_logic, name='hello')
        mining_thread_count = 1

        self.miner = Miner(self.chain_manager,
                           self.m_pre_block_logic,
                           self.m_mining_address,
                           mining_thread_count)

        self.txpool = Mock(spec=TransactionPool)
        self.txpool.transactions = []

    def test_prepare_next_unmined_block_template_works(self, m_getTime, m_logger):
        """
        All the setup stuff you need before you actually mine a block goes here.
        It's broken out into this function, because if you have a mining pool, this function prepares the
        getblocktemplate for the pool.
        """
        m_getTime.return_value = self.time

        self.chain_manager.get_measurement.return_value = 60
        self.txpool.transactions = []

        self.assertIsNone(self.miner._current_difficulty)
        self.assertIsNone(self.miner._current_target)
        self.assertIsNone(self.miner._measurement)
        self.miner.prepare_next_unmined_block_template(self.m_mining_address,
                                                       self.txpool,
                                                       self.parent_block,
                                                       self.parent_difficulty,
                                                       config.dev)

        self.assertEqual(self.miner._current_difficulty, StringToUInt256('2'))
        self.assertEqual(self.miner._current_target, StringToUInt256(
            '115792089237316195423570985008687907853269984665640564039457584007913129639807'))
        self.assertEqual(self.miner._measurement, 60)  # because we set it earlier in this test

    def test_prepare_next_unmined_block_template_exception(self, m_getTime, m_logger):
        """
        If this function should throw an exception, nothing should happen except a call to the logger.
        """
        m_getTime.return_value = self.time

        self.chain_manager.get_measurement.side_effect = ValueError
        self.txpool.transactions = []

        self.assertIsNone(self.miner._current_difficulty)
        self.assertIsNone(self.miner._current_target)
        self.assertIsNone(self.miner._measurement)
        self.miner.prepare_next_unmined_block_template(self.m_mining_address,
                                                       self.txpool,
                                                       self.parent_block,
                                                       self.parent_difficulty,
                                                       config.dev)

        self.assertIsNone(self.miner._current_difficulty)
        self.assertIsNone(self.miner._current_target)
        self.assertIsNone(self.miner._measurement)
        m_logger.warning.assert_called_once()
        m_logger.exception.assert_called_once()

    def test_start_mining_works(self, m_getTime, m_logger):
        m_getTime.return_value = self.time

        # Do prepare_next_unmined_block_template()'s job
        self.miner._mining_block = Block()
        # From sample run of test_prepare_next_unmined_block_template_works()
        self.miner._measurement = 60
        self.miner._current_difficulty = StringToUInt256('0')
        self.miner._current_target = \
            StringToUInt256('115792089237316195423570985008687907853269984665640564039457584007913129639807')

        # start_mining() is from the miner, let's not actually mine in a test
        with patch('qsc.core.miners.qrandomx.QRXMiner.QRandomXMiner.start_mining', spec=True) as m_start:
            self.miner.start_mining(self.parent_block, self.parent_difficulty, config.dev)
            m_start.assert_called_once()

    def test_get_block_to_mine_no_existing_block_being_mined_upon(self, m_getTime, m_logger):
        """
        This function takes a Qaddress, and returns a blob for the miner/mining pool to work on.
        It makes sure we have a block we're trying to mine and that the coinbase points to the Qaddress.
        In this test we  check that:
        1. If we don't have a block we're trying to mine on, it generates one on the fly.
        """
        m_getTime.return_value = 1728271370
        self.miner._current_difficulty = StringToUInt256('1')

        blob, difficulty = self.miner.get_block_to_mine(self.m_mining_qaddress.encode(), self.txpool, self.parent_block,
                                                        self.parent_difficulty)

        self.assertEqual(difficulty, 1)  # because self.miner._current_difficulty was set above
        self.assertEqual(blob,
                         '00df6e94c7e016ba45e12e52dfc69e00f7667fb80734accce26643e21f167d0c92b59ee02b64df0000000000000000000000000000000000d7c025c0d33869bc85b017c0b0a0b0f2ae4396a5')  # noqa

    def test_get_block_to_mine_not_mining_upon_last_block(self, m_getTime, m_logger):
        """
        In this test we  check that:
        2. If we aren't mining upon the last block, it regenerates the blocktemplate.
        """
        m_getTime.return_value = 1728271370
        self.miner._current_difficulty = StringToUInt256('1')
        m_mining_block = Mock(autospec=Block)
        m_mining_block.mining_blob.return_value = b'big_bad_blob'
        m_mining_block.prev_headerhash = b'nothing should be equal to this'
        self.miner._mining_block = m_mining_block

        blob, difficulty = self.miner.get_block_to_mine(self.m_mining_qaddress.encode(), self.txpool, self.parent_block,
                                                        self.parent_difficulty)

        self.assertEqual(difficulty, 1)  # because self.miner._current_difficulty was set above
        self.assertEqual(blob,
                         '00df6e94c7e016ba45e12e52dfc69e00f7667fb80734accce26643e21f167d0c92b59ee02b64df0000000000000000000000000000000000d7c025c0d33869bc85b017c0b0a0b0f2ae4396a5')  # noqa

    def test_get_block_to_mine_perfect_block_no_changes(self, m_getTime, m_logger):
        """
        In this test, we check that the function makes no changes to the block if the coinbase addr is our addr,
        and we are on the latest block.
        """
        m_coinbase = Mock(autospec=CoinBase, name='I am a Coinbase')
        m_coinbase.coinbase.addr_to = self.m_mining_address

        m_parent_block = Mock(autospec=Block, name='mock parent_block')
        m_parent_block.block_number = 10
        m_parent_block.timestamp = 0
        m_parent_block.transactions = [m_coinbase]

        m_mining_block = Mock(autospec=Block, name='mock _mining_block')
        m_mining_block.transactions = [m_coinbase]
        m_mining_block.mining_blob.return_value = b'this is the blob you should iterate the nonce upon'

        self.miner._mining_block = m_mining_block
        self.miner._current_difficulty = StringToUInt256('1')

        m_parent_block.headerhash = b'block_headerhash'
        m_mining_block.prev_headerhash = b'block_headerhash'
        blob, difficulty = self.miner.get_block_to_mine(self.m_mining_qaddress.encode(), self.txpool, m_parent_block,
                                                        self.parent_difficulty)

        self.assertEqual(blob,
                         '746869732069732074686520626c6f6220796f752073686f756c64206974657261746520746865206e6f6e63652075706f6e')
        self.assertEqual(difficulty, 1)

    def test_get_block_to_mine_we_have_a_block_in_mind(self, m_getTime, m_logger):
        """
        In this test, we check that
        1. The function checks that the blocktemplate's coinbase points to the given Qaddress
        2. The function checks that we are mining on the tip
        :param m_logger:
        :return:
        """
        m_coinbase = Mock(autospec=CoinBase, name='I am a Coinbase')
        m_coinbase.coinbase.addr_to = self.m_mining_address

        m_parent_block = Mock(autospec=Block, name='mock parent_block')
        m_parent_block.block_number = 10
        m_parent_block.timestamp = 0
        m_parent_block.transactions = [m_coinbase]

        m_mining_block = Mock(autospec=Block, name='mock _mining_block')
        m_mining_block.transactions = [m_coinbase]
        m_mining_block.mining_blob.return_value = b'this is the blob you should iterate the nonce upon'

        self.miner._mining_block = m_mining_block
        self.miner._current_difficulty = StringToUInt256('1')

        # If the coinbase doesn't point to us, rebuild the template so the
        # state root matches the new coinbase recipient.
        foreign_qaddress = bob.qaddress
        m_parent_block.headerhash = b'block_headerhash'
        m_mining_block.prev_headerhash = b'block_headerhash'
        with patch.object(self.miner, 'prepare_next_unmined_block_template') as m_prepare:
            blob, difficulty = self.miner.get_block_to_mine(foreign_qaddress.encode(), self.txpool,
                                                            m_parent_block, self.parent_difficulty)
            m_prepare.assert_called_once()
        self.assertIsNotNone(blob)
        self.assertEqual(difficulty, 1)

    def test_get_block_to_mine_chokes_on_invalid_mining_address(self, m_getTime, m_logger):
        invalid_address = self.m_mining_qaddress + 'aaaa'
        m_parent_block = Mock(autospec=Block, name='mock parent_block')
        m_parent_block.block_number = 10
        with self.assertRaises(ValueError):
            self.miner.get_block_to_mine(invalid_address.encode(), self.txpool, m_parent_block, self.parent_difficulty)

    def test_submit_mined_block(self, m_getTime, m_logger):
        """
        This runs when a miner submits a blob with a valid nonce. It returns True only if
        BlockHeader says the nonce position is okay, and the PoWValidator says the nonce is valid.
        :param m_getTime:
        :param m_logger:
        :return:
        """
        m_mining_block = Mock(autospec=Block, name='mock _mining_block')
        m_mining_block.block_number = 10
        m_mining_block.verify_blob.return_value = False
        self.miner._mining_block = m_mining_block
        blob = 'this is a blob12345that was the nonce'.encode()

        result = self.miner.submit_mined_block(blob)
        self.assertFalse(result)

        m_mining_block.verify_blob.return_value = True
        self.chain_manager.validate_mining_nonce = MagicMock(return_value=False)
        result = self.miner.submit_mined_block(blob)
        self.assertFalse(result)

        m_mining_block.verify_blob.return_value = True
        self.chain_manager.validate_mining_nonce = MagicMock(return_value=True)
        self.m_pre_block_logic.return_value = True
        result = self.miner.submit_mined_block(blob)
        self.assertTrue(result)

    def test_get_miner_respects_hard_fork(self, m_getTime, m_logger):
        self.assertIs(self.miner.get_miner(0, config.dev), self.miner.qryptonight_7_miner)
        self.assertIs(self.miner.get_miner(1, config.dev), self.miner.qrandomx_miner)

    def test_cancel_cancels_all_miners(self, m_getTime, m_logger):
        with patch.object(self.miner.qryptonight_7_miner, 'cancel') as cancel_cn, \
                patch.object(self.miner.qrandomx_miner, 'cancel') as cancel_rx:
            self.miner.cancel()
        cancel_cn.assert_called_once_with()
        cancel_rx.assert_called_once_with()

    def test_submit_mined_block_pre_block_logic_failure(self, m_getTime, m_logger):
        m_mining_block = Mock(autospec=Block, name='mock _mining_block')
        m_mining_block.block_number = 10
        m_mining_block.verify_blob.return_value = True
        self.miner._mining_block = m_mining_block
        self.chain_manager.validate_mining_nonce = MagicMock(return_value=True)
        self.m_pre_block_logic.return_value = False
        self.assertFalse(self.miner.submit_mined_block(b'valid blob'))


@patch('qsc.core.Miner.logger')
@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestMinerWithRealTransactionPool(TestCase):
    def setUp(self):
        self.m_mining_qaddress = alice.qaddress
        self.m_mining_address = parse_qaddress(self.m_mining_qaddress)

        self.alice_address_state = Mock(autospec=OptimizedAddressState,
                                        name='mock alice OptimizedAddressState')

        self.chain_manager = Mock(spec=ChainManager)
        self.chain_manager.get_block_size_limit.return_value = 500
        self.chain_manager.get_address_state.return_value = self.alice_address_state
        self.chain_manager.get_config_by_block_number.return_value = config.dev
        self.chain_manager.next_base_fee.return_value = 0

        self.parent_block = Block()
        self.parent_difficulty = StringToUInt256('0')  # tuple (0,0,0,0,0...) length 32

        self.m_pre_block_logic = Mock(spec=POW.pre_block_logic, name='hello')
        mining_thread_count = 1

        self.miner = Miner(self.chain_manager,
                           self.m_pre_block_logic,
                           self.m_mining_address,
                           mining_thread_count)

        self.txpool = TransactionPool(None)

        def replacement_set_affected_address(addresses_set):
            return addresses_set.add(alice.address)

        self.m_tx_args = {"addr_from": alice.address,
                          "addrs_to": [bob.address],
                          "amounts": [10],
                          "fee": 1,
                          "PK": alice.pk,
                          "master_addr": None,
                          "size": 150,
                          "validate_extended.return_value": True,
                          "set_affected_address": replacement_set_affected_address
                          }

    def mock_new_state_container(self):
        addresses_state = {alice.address: self.alice_address_state}
        self.chain_manager.new_state_container.return_value = StateContainer(addresses_state=addresses_state,
                                                                             tokens=Indexer(b'token', None),
                                                                             slaves=Indexer(b'slave', None),
                                                                             lattice_pk=Indexer(b'lattice_pk', None),
                                                                             multi_sig_spend_txs=dict(),
                                                                             votes_stats=dict(),
                                                                             block_number=5,
                                                                             total_coin_supply=0,
                                                                             current_dev_config=config.dev,
                                                                             write_access=False,
                                                                             my_db=None,
                                                                             batch=None)

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_uses_canonical_block_order_for_state_root(self, m_create, m_logger):
        self.mock_new_state_container()
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        self.chain_manager.compute_block_state_root = MagicMock(return_value=b'root')
        result = self.miner.create_block(last_block=self.parent_block, mining_nonce=0,
                                         tx_pool=self.txpool,
                                         miner_address=self.m_mining_address)
        self.chain_manager.compute_block_state_root.assert_called_once_with(m_create.return_value)
        self.assertIsNotNone(result)

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_with_one_transaction(self, m_create, m_logger):
        self.mock_new_state_container()
        m_tx = Mock(autospec=TransferTransaction, name='mock TransferTransaction')
        m_tx.fee = 0
        m_tx.configure_mock(**self.m_tx_args)

        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)

        self.txpool.add_tx_to_pool(m_tx, 1, replacement_getTime())

        self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                miner_address=self.m_mining_address)

        seed_block = self.chain_manager.get_block_by_number(
            self.miner._qn.get_seed_height(self.parent_block.block_number + 1))
        m_create.assert_called_with(dev_config=config.dev, block_number=1, prev_headerhash=b'', prev_timestamp=0,
                                    transactions=[m_tx], miner_address=alice.address,
                                    seed_height=seed_block.block_number, seed_hash=seed_block.headerhash,
                                    base_fee=0)

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_does_not_include_invalid_txs_from_txpool(self, m_create, m_logger):
        self.mock_new_state_container()
        m_tx = Mock(autospec=TransferTransaction, name='mock TransferTransaction')
        m_tx.validate_all.return_value = False
        m_tx.configure_mock(**self.m_tx_args)

        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)

        self.txpool.add_tx_to_pool(m_tx, 1, replacement_getTime())

        self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                miner_address=self.m_mining_address)

        seed_block = self.chain_manager.get_block_by_number(
            self.miner._qn.get_seed_height(self.parent_block.block_number + 1))
        m_create.assert_called_with(dev_config=config.dev, block_number=1, prev_headerhash=b'', prev_timestamp=0,
                                    transactions=[], miner_address=alice.address,
                                    seed_height=seed_block.block_number, seed_hash=seed_block.headerhash,
                                    base_fee=0)

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_skips_tx_below_base_fee(self, m_create, m_logger):
        self.mock_new_state_container()
        self.chain_manager.next_base_fee.return_value = 100
        m_tx = Mock(autospec=TransferTransaction, name='below fee')
        m_tx.configure_mock(**self.m_tx_args)
        m_tx.fee = 0
        m_tx.size = 10
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        self.txpool.add_tx_to_pool(m_tx, 1, replacement_getTime())
        self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                miner_address=self.m_mining_address)
        self.assertEqual([], m_create.call_args.kwargs['transactions'])

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_skips_tx_over_size_limit(self, m_create, m_logger):
        self.mock_new_state_container()
        m_tx = Mock(autospec=TransferTransaction, name='too big')
        m_tx.configure_mock(**self.m_tx_args)
        m_tx.size = 1000
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        self.txpool.add_tx_to_pool(m_tx, 1, replacement_getTime())
        self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                miner_address=self.m_mining_address)
        self.assertEqual([], m_create.call_args.kwargs['transactions'])

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_includes_zero_fee_slash_tx(self, m_create, m_logger):
        self.mock_new_state_container()
        self.chain_manager.next_base_fee.return_value = 100
        regular = Mock(autospec=TransferTransaction, name='regular')
        regular.configure_mock(**self.m_tx_args)
        regular.fee = 0
        regular.size = 10
        slash = Mock(spec=SlashTransaction, name='slash')
        slash.configure_mock(addr_from=alice.address, addrs_to=[], amounts=[],
                             fee=0, size=10, PK=alice.pk, master_addr=None)
        slash.validate_all.return_value = True
        slash._data = Mock()
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        self.txpool.add_tx_to_pool(regular, 1, replacement_getTime())
        self.txpool.add_tx_to_pool(slash, 1, replacement_getTime())
        self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                miner_address=self.m_mining_address)
        self.assertEqual([slash], m_create.call_args.kwargs['transactions'])

    @patch('qsc.core.Miner.Block.create')
    def test_create_block_returns_none_when_tx_revert_fails(self, m_create, m_logger):
        self.mock_new_state_container()
        self.chain_manager.new_state_container.return_value.revert_update = MagicMock(return_value=False)
        self.chain_manager.update_state_container.return_value = True
        self.chain_manager.apply_txn.return_value = False
        m_tx = Mock(autospec=TransferTransaction, name='revert failure')
        m_tx.configure_mock(**self.m_tx_args)
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        self.txpool.add_tx_to_pool(m_tx, 1, replacement_getTime())
        result = self.miner.create_block(last_block=self.parent_block, mining_nonce=0, tx_pool=self.txpool,
                                         miner_address=self.m_mining_address)
        self.assertIsNone(result)
