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
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_alice_key, get_bob_key, replacement_getTime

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
