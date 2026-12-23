from unittest import TestCase

from unittest.mock import Mock, patch, MagicMock
from qsc.core.uint256 import string_to_uint256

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
from qsc.core.node import BlockProcessor
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import (get_alice_key, get_bob_key, get_random_key,
                                replacement_getTime, set_default_balance_size,
                                set_qsc_dir)

logger.initialize_default()


alice = get_alice_key()
bob = get_bob_key()


@patch('qsc.core.Miner.logger')
@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestMinerWithRealTransactionPool(TestCase):
    def setUp(self):
        self.m_mining_qaddress = alice.qaddress
        self.m_mining_address = parse_qaddress(self.m_mining_qaddress)

        self.alice_address_state = Mock(autospec=OptimizedAddressState,
                                        name='mock alice OptimizedAddressState')

        self.chain_manager = Mock(spec=ChainManager)
        self.chain_manager.total_coin_supply = 0
        self.chain_manager.get_block_size_limit.return_value = 500
        self.chain_manager.get_address_state.return_value = self.alice_address_state
        self.chain_manager.get_config_by_block_number.return_value = config.dev
        self.chain_manager.next_base_fee.return_value = 0

        self.parent_block = Block()
        self.parent_difficulty = string_to_uint256('0')  # tuple (0,0,0,0,0...) length 32

        self.m_pre_block_logic = Mock(spec=BlockProcessor.pre_block_logic, name='hello')
        self.miner = Miner(self.chain_manager,
                           self.m_pre_block_logic,
                           self.m_mining_address)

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
    @patch('qsc.core.pos.validators_from_registry')
    def test_create_block_rewards_bonded_validators(self, m_validators_from_registry, m_create, m_logger):
        from qsc.core import pos
        from qsc.core.formulas import block_reward
        self.mock_new_state_container()
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)

        prev = config.user.pos_enabled
        self.addCleanup(lambda: setattr(config.user, 'pos_enabled', prev))
        config.user.pos_enabled = True

        validator = pos.Validator('validator-a', bytes([1]) * 32, stake=pos.MIN_STAKE,
                                  public_key=b'', algorithm='ml_dsa_44')
        m_validators_from_registry.return_value = [validator]

        self.chain_manager._pos_state = Mock()
        self.chain_manager.get_pending_reward.return_value = 0
        self.chain_manager.expected_coinbase_rewards.side_effect = (
            lambda parent, reward_total, certificate=b'':
            pos.attester_distribution(
                [validator],
                pos.attester_only_split(
                    reward_total * pos.ATTESTER_FRACTION_BPS // 10000)[0],
                lambda address: 0, pos.MIN_STAKE))
        proposer_state = Mock()
        proposer_state.staked_balance = pos.MIN_STAKE
        self.chain_manager.get_optimized_address_state.return_value = proposer_state

        self.miner.create_block(last_block=self.parent_block,
                                tx_pool=self.txpool, miner_address=self.m_mining_address)

        kwargs = m_create.call_args.kwargs
        reward_total = int(block_reward(self.parent_block.block_number + 1, config.dev))
        pool = reward_total * pos.ATTESTER_FRACTION_BPS // 10000
        bonded = pos.attester_only_split(pool)[0]
        self.assertEqual([(validator.address, bonded, bonded, 0)], kwargs['coinbase_rewards'])
        self.assertEqual(reward_total - bonded, kwargs['proposer_payout'])
        self.assertEqual(0, kwargs['proposer_stake'])

    @patch('qsc.core.Miner.Block.create')
    @patch('qsc.core.pos.validators_from_registry')
    def test_create_block_no_signers_proposer_gets_full_reward(self, m_validators_from_registry, m_create, m_logger):
        from qsc.core import pos
        from qsc.core.formulas import block_reward
        self.mock_new_state_container()
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)

        prev = config.user.pos_enabled
        self.addCleanup(lambda: setattr(config.user, 'pos_enabled', prev))
        config.user.pos_enabled = True

        validator = pos.Validator('validator-a', bytes([1]) * 32, stake=1_000_000_000,
                                  public_key=b'', algorithm='ml_dsa_44')
        m_validators_from_registry.return_value = [validator]

        self.chain_manager._pos_state = Mock()
        self.chain_manager._pos_state.latest_votes = {}
        self.chain_manager.get_pending_reward.return_value = 0
        self.chain_manager.expected_coinbase_rewards.return_value = []
        proposer_state = Mock()
        proposer_state.staked_balance = pos.MIN_STAKE
        self.chain_manager.get_optimized_address_state.return_value = proposer_state

        self.miner.create_block(last_block=self.parent_block,
                                tx_pool=self.txpool, miner_address=self.m_mining_address)

        kwargs = m_create.call_args.kwargs
        self.assertEqual([], kwargs['coinbase_rewards'])
        self.assertEqual(0, kwargs['proposer_stake'])
        reward_total = int(block_reward(self.parent_block.block_number + 1, config.dev))
        self.assertEqual(reward_total, kwargs['proposer_payout'])




    @patch('qsc.core.Miner.Block.create')
    @patch('qsc.core.pos.reward_allocation', return_value=(0, 0))
    @patch('qsc.core.pos.CERTIFICATE_ACTIVATION_HEIGHT', 1_000_000)
    def test_create_block_proposer_split_uses_child_height(self, m_alloc, m_create, m_logger):
        from qsc.core import pos
        self.mock_new_state_container()
        m_create.return_value = Mock(autospec=Block, name='mock Block', size=205)
        prev = config.user.pos_enabled
        self.addCleanup(lambda: setattr(config.user, 'pos_enabled', prev))
        config.user.pos_enabled = True
        self.parent_block.pbdata.header.block_number = 4799
        self.chain_manager._pos_state = Mock()
        self.chain_manager.get_pending_reward.return_value = 0
        self.chain_manager.expected_coinbase_rewards.return_value = []
        proposer_state = Mock()
        proposer_state.staked_balance = 1_000 * 10 ** 9
        self.chain_manager.get_optimized_address_state.return_value = proposer_state

        self.miner.create_block(last_block=self.parent_block,
                                tx_pool=self.txpool, miner_address=self.m_mining_address)

        self.assertEqual(pos.MIN_STAKE_100K, m_alloc.call_args.args[3])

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
        result = self.miner.create_block(last_block=self.parent_block, tx_pool=self.txpool,
                                         miner_address=self.m_mining_address)
        self.assertIsNone(result)


@patch('qsc.core.misc.ntp.getTime', new=replacement_getTime)
class TestMinerWithRealChain(TestCase):
    """A bad transaction in the pool must not stop block production."""

    INITIAL = 1000 * int(config.dev.shor_per_quanta)

    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qsc_dir('no_data')
        self.qsc_dir.__enter__()
        self.balance = set_default_balance_size(0)
        self.balance.__enter__()
        self._domain = config.user.tx_signing_domain_enabled
        config.user.tx_signing_domain_enabled = True
        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.carol = get_random_key()
        self.miner_key = get_random_key()
        from tests.core.test_ChainCriticalPaths import build_funded_genesis
        self.genesis = build_funded_genesis({self.alice.address: self.INITIAL,
                                            self.carol.address: self.INITIAL})
        self.state = State()
        self.chain = ChainManager(self.state)
        self.assertTrue(self.chain.load(self.genesis))
        self.miner = Miner(self.chain, Mock(), self.miner_key.address)

    def tearDown(self):
        config.user.tx_signing_domain_enabled = self._domain
        self.balance.__exit__(None, None, None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _transfer(self, sender, recipient_address, amount, fee, nonce):
        tx = TransferTransaction.create(addrs_to=[recipient_address],
                                        amounts=[int(amount)],
                                        message_data=None,
                                        fee=int(fee),
                                        public_key=sender.pk)
        tx._data.nonce = int(nonce)
        tx.sign(sender)
        return tx

    def test_invalid_and_future_nonce_txs_do_not_block_block_creation(self):
        pool = self.chain.tx_pool
        self.assertEqual(0, self.chain.get_optimized_address_state(self.bob.address).balance)
        self.assertEqual(self.INITIAL,
                         self.chain.get_optimized_address_state(self.alice.address).balance)
        # Bob has no coin. Carol's only tx has nonce 2, so it cannot apply yet.
        receiver = get_random_key().address
        bob_bad = self._transfer(self.bob, self.alice.address, 100, 0, 1)
        carol_future = self._transfer(self.carol, receiver, 50, 1, 2)
        # Alice's transactions arrive out of order; the miner must sort them.
        # They pay a fresh address so Bob stays unfunded whatever the address
        # byte order is between Alice and Bob.
        alice_two = self._transfer(self.alice, receiver, 100, 1, 2)
        alice_one = self._transfer(self.alice, receiver, 200, 1, 1)
        for tx in (alice_two, bob_bad, carol_future, alice_one):
            self.assertTrue(pool.add_tx_to_pool(tx, 0, replacement_getTime()))

        block = self.miner.create_block(self.genesis, pool, self.miner_key.address)
        self.assertIsNotNone(block)
        transfers = [tx for tx in block.transactions
                     if tx.WhichOneof('transactionType') == 'transfer']
        # Only Alice's two transactions are executable in this block, in nonce
        # order. Bob has no coin yet and Carol's nonce 2 has no nonce 1 before it.
        self.assertEqual([1, 2], [int(tx.nonce) for tx in transfers])
        for tx in transfers:
            self.assertEqual(bytes(self.alice.pk), bytes(tx.public_key))

        self.assertTrue(self.chain.add_block(block, check_admission=False))
        alice = self.chain.get_optimized_address_state(self.alice.address)
        bob = self.chain.get_optimized_address_state(self.bob.address)
        carol = self.chain.get_optimized_address_state(self.carol.address)
        paid = self.chain.get_optimized_address_state(receiver)
        self.assertEqual(self.INITIAL - 300 - 2, alice.balance)
        self.assertEqual(2, alice.nonce)
        self.assertEqual(0, bob.balance)
        self.assertEqual(0, bob.nonce)
        self.assertEqual(300, paid.balance)
        self.assertEqual(0, paid.nonce)
        self.assertEqual(self.INITIAL, carol.balance)
        self.assertEqual(0, carol.nonce)
        self.assertEqual([], pool.get_pending_transactions())

    def test_pool_with_only_a_future_nonce_tx_still_produces_a_block(self):
        pool = self.chain.tx_pool
        future = self._transfer(self.alice, self.bob.address, 100, 1, 2)
        self.assertTrue(pool.add_tx_to_pool(future, 0, replacement_getTime()))

        block = self.miner.create_block(self.genesis, pool, self.miner_key.address)
        self.assertIsNotNone(block)
        transfers = [tx for tx in block.transactions
                     if tx.WhichOneof('transactionType') == 'transfer']
        self.assertEqual([], transfers)
        self.assertTrue(self.chain.add_block(block, check_admission=False))
        alice = self.chain.get_optimized_address_state(self.alice.address)
        self.assertEqual(self.INITIAL, alice.balance)
        self.assertEqual(0, alice.nonce)
