from unittest import TestCase

from unittest.mock import patch, Mock, PropertyMock

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.misc import logger
from qsc.core.formulas import block_reward
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.BlockHeader import BlockHeader
from qsc.core.txs.CoinBase import CoinBase
from qsc.crypto.misc import sha256
from tests.misc.helper import get_alice_key, get_bob_key, set_qsc_dir

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestCoinBase(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestCoinBase, self).__init__(*args, **kwargs)
        self.alice = get_alice_key()
        self.alice.set_ots_index(11)

        self.mock_blockheader = Mock(spec=BlockHeader)
        self.mock_blockheader.stake_selector = self.alice.address
        self.mock_blockheader.block_reward = 50
        self.mock_blockheader.fee_reward = 40
        self.mock_blockheader.prev_headerhash = sha256(b'prev_headerhash')
        self.mock_blockheader.block_number = 1
        self.mock_blockheader.headerhash = sha256(b'headerhash')

        self.amount = self.mock_blockheader.block_reward + self.mock_blockheader.fee_reward
        self.maxDiff = None

    def setUp(self):
        self._qrl_dir_ctx = set_qsc_dir('no_data')
        self._qrl_dir_ctx.__enter__()
        self.state = State()

    def tearDown(self):
        self.state._db.close()
        self._qrl_dir_ctx.__exit__(None, None, None)

    def test_create(self, m_logger):
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        self.assertIsInstance(tx, CoinBase)


    def test_size_allows_stateless_pq_address(self, m_logger):
        from qsc.crypto import slhdsa
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = CoinBase.create(config.dev, config.dev.supplied_coins, key.address, 0)
        self.assertEqual(64, len(tx.addr_to))
        self.assertTrue(tx.validate_size())

    def test_size_limit_caps_large_address(self, m_logger):
        tx = CoinBase()
        tx._data.coinbase.addr_to = b'x' * 1000
        self.assertEqual(133 + 16 + 32, tx.max_size_limit)


    def test_validate_custom(self, m_logger):
        """
        CoinBase _validate_custom() only checks if fee == 0
        """
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        tx._data.fee = 1
        tx._data.signature = b'0' * 3172
        tx._data.public_key = b'0' * 67
        result = tx._validate_custom()
        self.assertEqual(tx.fee, 0)
        self.assertEqual(tx.signature, b'')
        self.assertEqual(tx.PK, b'')
        self.assertTrue(result)

        tx._data.fee = 0
        result = tx._validate_custom()
        self.assertTrue(result)

    def test_validate_extended(self, m_logger):
        """
        CoinBase validate_extended() checks for
        1. valid coinbase address (the coinbase address must be config.dev.coinbase_address)
        2. valid addr_to
        then calls _validate_custom()
        """
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        tx._data.master_addr = self.alice.address

        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000

        state_container = StateContainer(addresses_state=addresses_state,
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=self.mock_blockheader.block_number,
                                         total_coin_supply=100,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=self.state._db,
                                         batch=None)

        result = tx._validate_extended(state_container)
        self.assertFalse(result)

        tx._data.master_addr = config.dev.coinbase_address
        with patch('qsc.core.txs.CoinBase.CoinBase.addr_to', new_callable=PropertyMock) as m_addr_to:
            m_addr_to.return_value = b'Fake Address'
            result = tx._validate_extended(state_container)
            self.assertFalse(result)

        result = tx._validate_extended(state_container)
        self.assertTrue(result)

    def test_apply_coinbase_txn(self, m_logger):
        """
        Alice earned some coins.
        """
        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000000000000
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        state_container = StateContainer(addresses_state=addresses_state,
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=self.mock_blockheader.block_number,
                                         total_coin_supply=100,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=self.state._db,
                                         batch=None)
        # self.state.apply(tx, addresses_state)
        tx.apply(self.state, state_container)
        reward = int(block_reward(self.mock_blockheader.block_number, config.dev))
        self.assertEqual(1000000000000000 - reward, addresses_state[config.dev.coinbase_address].balance)

        storage_key = state_container.paginated_tx_hash.generate_key(config.dev.coinbase_address, 1)
        self.assertEqual([tx.txhash], state_container.paginated_tx_hash.key_value[storage_key])
        self.assertEqual(tx.amount, addresses_state[self.alice.address].balance)

        storage_key = state_container.paginated_tx_hash.generate_key(self.alice.address, 1)
        self.assertEqual([tx.txhash], state_container.paginated_tx_hash.key_value[storage_key])

    def test_revert_coinbase_txn(self, m_logger):
        """
        Alice earned some coins. Undo this.
        """
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000000000000

        state_container = StateContainer(addresses_state=addresses_state,
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=self.mock_blockheader.block_number,
                                         total_coin_supply=100,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=self.state._db,
                                         batch=None)
        tx.apply(self.state, state_container)
        tx.revert(self.state, state_container)

        self.assertEqual(1000000000000000, addresses_state[config.dev.coinbase_address].balance)

        storage_key = state_container.paginated_tx_hash.generate_key(config.dev.coinbase_address, 1)
        self.assertEqual([], state_container.paginated_tx_hash.key_value[storage_key])
        self.assertEqual(0, addresses_state[self.alice.address].balance)

        storage_key = state_container.paginated_tx_hash.generate_key(config.dev.coinbase_address, 1)
        self.assertEqual([], state_container.paginated_tx_hash.key_value[storage_key])

    def test_affected_address(self, m_logger):
        # This transaction can only involve 2 addresses.
        affected_addresses = set()
        tx = CoinBase.create(config.dev, self.amount, self.alice.address, self.mock_blockheader.block_number)
        tx.set_affected_address(affected_addresses)
        self.assertEqual(2, len(affected_addresses))

    def test_apply_reward_accumulation_and_flush(self, m_logger):
        bob = get_bob_key()
        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
            bob.address: OptimizedAddressState.get_default(bob.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000000000000

        container = StateContainer(addresses_state=addresses_state,
                                   tokens=Indexer(b'token', None),
                                   slaves=Indexer(b'slave', None),
                                   lattice_pk=Indexer(b'lattice_pk', None),
                                   multi_sig_spend_txs=dict(),
                                   votes_stats=dict(),
                                   block_number=self.mock_blockheader.block_number,
                                   total_coin_supply=100,
                                   current_dev_config=config.dev,
                                   write_access=True,
                                   my_db=self.state._db,
                                   batch=None)

        tx1 = CoinBase.create(config.dev, self.amount, self.alice.address,
                              self.mock_blockheader.block_number,
                              rewards=[(bob.address, 40, 0, 0)])
        tx1.apply(self.state, container)
        self.assertEqual(40, addresses_state[bob.address].pending_reward)
        self.assertEqual(0, addresses_state[bob.address].balance)

        tx2 = CoinBase.create(config.dev, self.amount, self.alice.address,
                              self.mock_blockheader.block_number,
                              rewards=[(bob.address, 20, 60, 0)])
        tx2.apply(self.state, container)
        self.assertEqual(0, addresses_state[bob.address].pending_reward)
        self.assertEqual(60, addresses_state[bob.address].balance)

        tx2.revert(self.state, container)
        self.assertEqual(40, addresses_state[bob.address].pending_reward)
        self.assertEqual(0, addresses_state[bob.address].balance)

    def test_apply_reward_mode2_auto_stake(self, m_logger):
        bob = get_bob_key()
        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            self.alice.address: OptimizedAddressState.get_default(self.alice.address),
            bob.address: OptimizedAddressState.get_default(bob.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000000000000

        container = StateContainer(addresses_state=addresses_state,
                                   tokens=Indexer(b'token', None),
                                   slaves=Indexer(b'slave', None),
                                   lattice_pk=Indexer(b'lattice_pk', None),
                                   multi_sig_spend_txs=dict(),
                                   votes_stats=dict(),
                                   block_number=self.mock_blockheader.block_number,
                                   total_coin_supply=100,
                                   current_dev_config=config.dev,
                                   write_access=True,
                                   my_db=self.state._db,
                                   batch=None)

        # Mode 2 accumulate: credit 40, no payout, no stake -> pending only.
        tx1 = CoinBase.create(config.dev, self.amount, self.alice.address,
                              self.mock_blockheader.block_number,
                              rewards=[(bob.address, 40, 0, 0)])
        tx1.apply(self.state, container)
        self.assertEqual(40, addresses_state[bob.address].pending_reward)
        self.assertEqual(0, addresses_state[bob.address].balance)
        self.assertEqual(0, addresses_state[bob.address].staked_balance)

        # Mode 2 auto-stake: pending (40) + credit (20) crosses the threshold,
        # so the full 60 is moved from pending into staked_balance.
        tx2 = CoinBase.create(config.dev, self.amount, self.alice.address,
                              self.mock_blockheader.block_number,
                              rewards=[(bob.address, 20, 0, 60)])
        tx2.apply(self.state, container)
        self.assertEqual(0, addresses_state[bob.address].pending_reward)
        self.assertEqual(0, addresses_state[bob.address].balance)
        self.assertEqual(60, addresses_state[bob.address].staked_balance)

        tx2.revert(self.state, container)
        self.assertEqual(40, addresses_state[bob.address].pending_reward)
        self.assertEqual(0, addresses_state[bob.address].staked_balance)

    def test_validate_tx_max_size(self, m_logger):
        amount = 2 ** 64 - 1

        tx = CoinBase.create(dev_config=config.dev,
                             amount=amount,
                             miner_address=self.alice.address,
                             block_number=2 ** 64 - 2)

        self.assertTrue(tx._validate_custom())
        self.assertLessEqual(tx.size, tx.max_size_limit)

    def test_validate_tx_exceeds_max_size(self, m_logger):
        amount = 2 ** 64 - 1

        tx = CoinBase.create(dev_config=config.dev,
                             amount=amount,
                             miner_address=self.alice.address,
                             block_number=2 ** 64 - 2)
        # Add extra bytes to master_addr to push past the size limit
        tx._data.master_addr = b'0' * 49

        self.assertGreater(tx.size, tx.max_size_limit)
        self.assertFalse(tx._validate_custom())

    # Regression: coinbase transaction_hash must be bound to the coinbase body.
    def test_validate_custom_accepts_honest_coinbase(self, m_logger):
        """A coinbase whose transaction_hash equals get_data_hash() is accepted."""
        tx = CoinBase.create(config.dev, self.amount, self.alice.address,
                             self.mock_blockheader.block_number)
        self.assertEqual(tx.txhash, tx.get_data_hash())
        self.assertTrue(tx._validate_custom())

    def test_validate_custom_rejects_tampered_addr_to(self, m_logger):
        """Reject tampered body when transaction_hash no longer equals get_data_hash()."""
        tx = CoinBase.create(config.dev, self.amount, self.alice.address,
                             self.mock_blockheader.block_number)
        self.assertTrue(tx._validate_custom())

        stale_hash = tx.txhash
        tx._data.coinbase.addr_to = get_bob_key().address   # change the body, leave transaction_hash as-is
        self.assertEqual(stale_hash, tx.txhash)
        self.assertNotEqual(tx.txhash, tx.get_data_hash())

        self.assertFalse(tx._validate_custom())

    def test_validate_custom_rejects_chosen_transaction_hash(self, m_logger):
        """A transaction_hash that does not equal get_data_hash() is rejected."""
        tx = CoinBase.create(config.dev, self.amount, self.alice.address,
                             self.mock_blockheader.block_number)
        tx._data.transaction_hash = b'not-the-body-hash'
        self.assertNotEqual(tx.txhash, tx.get_data_hash())

        self.assertFalse(tx._validate_custom())

    def test_validate_extended_rejects_tampered_addr_to(self, m_logger):
        """Reject tampered body through _validate_extended, the coinbase validation entry point."""
        bob = get_bob_key()
        tx = CoinBase.create(config.dev, self.amount, self.alice.address,
                             self.mock_blockheader.block_number)
        tx._data.master_addr = config.dev.coinbase_address
        tx._data.coinbase.addr_to = bob.address              # change the body, leave transaction_hash as-is

        addresses_state = {
            config.dev.coinbase_address: OptimizedAddressState.get_default(config.dev.coinbase_address),
            bob.address: OptimizedAddressState.get_default(bob.address),
        }
        addresses_state[config.dev.coinbase_address].pbdata.balance = 1000000

        state_container = StateContainer(addresses_state=addresses_state,
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=self.mock_blockheader.block_number,
                                         total_coin_supply=100,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=self.state._db,
                                         batch=None)

        self.assertFalse(tx._validate_extended(state_container))


class TestCoinBaseRewards(TestCase):
    def test_multi_recipient_rewards_change_hash_and_are_listed(self):
        from qsc.core import config as cfg
        from tests.misc.helper import get_alice_key, get_bob_key
        alice = get_alice_key()
        bob = get_bob_key()
        base = CoinBase.create(cfg.dev, 1000, alice.address, 1)
        rewarded = CoinBase.create(cfg.dev, 1000, alice.address, 1,
                                   rewards=[(bob.address, 200, 200, 0)])
        self.assertEqual([(bob.address, 200, 200, 0)], rewarded.rewards)
        self.assertNotEqual(base.txhash, rewarded.txhash)
        self.assertGreater(rewarded.max_size_limit, base.max_size_limit)
