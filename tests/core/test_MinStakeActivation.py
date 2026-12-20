# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import importlib.util
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import chainid, config, pos
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.genesis_state import compute_genesis_state_root
from qsc.core.misc.helper import parse_qaddress
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2
from tests.misc.helper import set_qrl_dir

SHOR = 10 ** 9


class _StakeChain(object):
    def __init__(self, registry, stakes, book=None):
        self.registry = registry
        self.stakes = stakes
        self.book = book if book is not None else qsc_pb2.DelegationBook()

    def get_validator_registry_at(self, height):
        return self.registry

    def get_validator_registry_at_hash(self, headerhash):
        return self.registry

    def get_delegation_book_at(self, height):
        return self.book

    def get_delegation_book_at_hash(self, headerhash):
        return self.book

    def get_staked_balance_at(self, height, address):
        return self.stakes.get((int(height), bytes(address)), 0)

    def get_staked_balance_at_hash(self, headerhash, address):
        return self.stakes.get((bytes(headerhash), bytes(address)), 0)


class _RewardChain(_StakeChain):
    def __init__(self, registry, stakes):
        super(_RewardChain, self).__init__(registry, stakes)
        self._validator_cache = {}

    def get_pending_reward_at_hash(self, headerhash, address):
        return 0

    def attester_addresses(self, parent_block, certificate):
        return []


def _registry_one_validator():
    registry = qsc_pb2.ValidatorRegistry()
    entry = registry.entries.add()
    entry.key_id = 'v0'
    entry.address = b'\x01' * 64
    entry.public_key = b'\x02' * 32
    entry.algorithm = 'ml_dsa_44'
    return registry


class TestMinStakeActivation(TestCase):
    def test_boundary(self):
        before = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        self.assertEqual(1_000 * SHOR, pos.min_stake_at(before))
        self.assertEqual(100_000 * SHOR, pos.min_stake_at(at))
        self.assertEqual(100_000 * SHOR, pos.min_stake_at(at + 100))

    def test_registration_bond_follows_min_stake(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        self.assertEqual(1_000 * SHOR, pos.registration_bond_at(at - 1))
        self.assertEqual(100_000 * SHOR, pos.registration_bond_at(at))

    def test_proposer_selection_uses_new_threshold_from_activation(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        with patch.object(pos, 'validators_from_registry', return_value=[]) as lookup:
            pos.proposer_for(Mock(), at - 1, parent_hash=b'')
            self.assertEqual(1_000 * SHOR, lookup.call_args.kwargs['min_stake'])
            pos.proposer_for(Mock(), at, parent_hash=b'')
            self.assertEqual(100_000 * SHOR, lookup.call_args.kwargs['min_stake'])

    def test_registration_and_eligibility_cutover_at_activation(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        self.assertEqual(pos.MIN_STAKE, pos.eligibility_min_stake_at(at - 1))
        self.assertEqual(pos.MIN_STAKE_100K, pos.eligibility_min_stake_at(at))
        self.assertEqual(pos.MIN_STAKE_100K, pos.registration_bond_at(at))

    def test_existing_validator_tops_up_and_proposes_across_activation(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        registry = _registry_one_validator()
        address = bytes(registry.entries[0].address)
        # 1,000 QSC at the parent of 4,799, then a top-up included in block
        # 4,799 leaves 100,000 QSC at the parent of 4,800. The same registry
        # entry proposes on both sides: no re-registration is needed.
        chain = _StakeChain(registry, {
            (at - 2, address): 1_000 * SHOR,
            (at - 1, address): 100_000 * SHOR,
        })
        before = pos.proposer_for(chain, at - 1, epoch_seed=b'\x01' * 64)
        after = pos.proposer_for(chain, at, epoch_seed=b'\x01' * 64)
        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        self.assertEqual('v0', before.key_id)
        self.assertEqual('v0', after.key_id)
        self.assertEqual(1, len(registry.entries))

    def test_cutover_shortfall_lists_validators_below_floor(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        registry = _registry_one_validator()
        first = bytes(registry.entries[0].address)
        second_entry = registry.entries.add()
        second_entry.key_id = 'v1'
        second_entry.address = b'\x03' * 64
        second_entry.public_key = b'\x04' * 32
        second_entry.algorithm = 'ml_dsa_44'
        second = bytes(second_entry.address)
        chain = _StakeChain(registry, {
            (at - 1, first): 99_999 * SHOR,
            (at - 1, second): 100_000 * SHOR,
        })
        short = pos.cutover_shortfall(chain, at)
        self.assertEqual([('v0', first, 99_999 * SHOR)], short)

    def test_cutover_shortfall_subtracts_delegated_out_stake(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        registry = _registry_one_validator()
        address = bytes(registry.entries[0].address)
        book = qsc_pb2.DelegationBook()
        entry = book.entries.add()
        entry.delegator = address
        entry.validator = b'\x09' * 64
        entry.amount = 50_000 * SHOR
        chain = _StakeChain(registry, {(at - 1, address): 100_000 * SHOR}, book=book)
        self.assertEqual(
            [('v0', address, 50_000 * SHOR)],
            pos.cutover_shortfall(chain, at))
        chain.stakes[(at - 1, address)] = 150_000 * SHOR
        self.assertEqual([], pos.cutover_shortfall(chain, at))

    def test_run_node_bond_follows_node_height(self):
        from qsc import run_node
        with patch.object(run_node, '_stub') as stub:
            stub.return_value.GetHeight.return_value = SimpleNamespace(
                height=pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 2)
            self.assertEqual(pos.MIN_STAKE,
                             run_node.registration_bond_from_targets([('h', 1)]))
            stub.return_value.GetHeight.return_value = SimpleNamespace(
                height=pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1)
            self.assertEqual(pos.MIN_STAKE_100K,
                             run_node.registration_bond_from_targets([('h', 1)]))

    def test_node_start_warns_about_cutover_shortfall(self):
        from qsc.core.qrlnode import QRLNode
        node = QRLNode(mining_address=b'')
        chain = Mock()
        chain.height = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1
        node.set_chain_manager(chain)
        short = [('v0', b'\x01' * 64, 1)]
        with patch.object(pos, 'cutover_shortfall', return_value=short) as lookup, \
                patch('qsc.core.qrlnode.logger') as log:
            node._warn_min_stake_cutover()
            lookup.assert_called_once()
            log.warning.assert_called_once()

    def test_delegated_weight_is_capped_at_own_stake(self):
        height = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        own = pos.MIN_STAKE_100K
        self.assertEqual(own, pos.delegated_weight(own, 0, 0, height))
        self.assertEqual(own + own, pos.delegated_weight(own, 700_000 * SHOR, 0, height))
        self.assertEqual(own + 700_000 * SHOR,
                         pos.delegated_weight(
                             own, 700_000 * SHOR, 0,
                             pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT - 1))

    def test_liveness_penalty_scales_at_new_floor(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        floor = pos.MIN_STAKE_100K
        self.assertEqual(pos.MIN_STAKE // 10,
                         pos.liveness_penalty(1, floor, height=at - 1))
        self.assertEqual(floor // 10,
                         pos.liveness_penalty(1, floor, height=at))
        self.assertEqual(floor // 10,
                         pos.liveness_penalty(1, floor, height=at))

    def test_reporter_cap_and_helpers_scale(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        self.assertEqual(pos.MIN_STAKE_100K // 100, pos.min_delegation_at(at))
        self.assertEqual(pos.MIN_STAKE_100K // 20, pos.attester_min_stake_at(at))
        self.assertEqual(pos.MIN_STAKE_100K * 500 // 10000,
                         pos.slash_reporter_reward(pos.MIN_STAKE_100K, at))
        self.assertEqual(pos.MIN_STAKE_100K * 500 // 10000,
                         pos.liveness_reporter_reward(pos.MIN_STAKE_100K, at))

    def test_coinbase_rewards_use_the_child_height_threshold(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        registry = _registry_one_validator()
        first = bytes(registry.entries[0].address)
        second_entry = registry.entries.add()
        second_entry.key_id = 'v1'
        second_entry.address = b'\x03' * 64
        second_entry.public_key = b'\x04' * 32
        second_entry.algorithm = 'ml_dsa_44'
        second = bytes(second_entry.address)
        before_hash = b'\x43' * 32
        parent_hash = b'\x44' * 32
        chain = _RewardChain(registry, {
            (before_hash, first): 1_000 * SHOR,
            (before_hash, second): 100_000 * SHOR,
            (parent_hash, first): 1_000 * SHOR,
            (parent_hash, second): 100_000 * SHOR,
        })
        reward = 1_000_000 * SHOR
        before = SimpleNamespace(block_number=at - 2, headerhash=before_hash)
        parent = SimpleNamespace(block_number=at - 1, headerhash=parent_hash)
        before_rewards = ChainManager.expected_coinbase_rewards(chain, before, reward)
        at_rewards = ChainManager.expected_coinbase_rewards(chain, parent, reward)
        self.assertEqual({first, second}, {entry[0] for entry in before_rewards})
        self.assertEqual({second}, {entry[0] for entry in at_rewards})

    def test_validate_coinbase_uses_the_child_threshold_for_proposer_split(self):
        reward = 1_000 * SHOR
        address = b'\x05' * 64
        coinbase = CoinBase.create(config.dev, reward, address, 4800, rewards=[],
                                   proposer_payout=0, proposer_stake=0)
        chain = Mock()
        chain.expected_coinbase_rewards.return_value = []
        chain.get_staked_balance_at_hash.return_value = 1_000 * SHOR
        chain.get_pending_reward_at_hash.return_value = 0
        block = SimpleNamespace(
            block_number=4800,
            transactions=[coinbase.pbdata],
            blockheader=SimpleNamespace(block_reward=reward),
            pbdata=SimpleNamespace(pos_certificate=b''))
        parent = SimpleNamespace(block_number=4799, headerhash=b'\x66' * 32)
        self.assertTrue(ChainManager.validate_coinbase_rewards(chain, block, parent, 0))


class TestRealStakeTopUp(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()
        names = ('pos_validators', 'pos_enabled', 'pos_activation_height',
                 'pos_signed_activation_height', 'pos_block_interval',
                 'pos_attester_fraction', 'deterministic_block_timestamp')
        self._prev = {name: getattr(config.user, name, None) for name in names}
        self.validator = slhdsa.KeyPair.generate('ml_dsa_44')
        self.pos_validators = [{
            'key_id': 'v0',
            'address': 'Q' + self.validator.address.hex(),
            'public_key': self.validator.pk.hex(),
            'algorithm': 'ml_dsa_44',
        }]
        config.user.pos_validators = self.pos_validators
        config.user.pos_enabled = True
        config.user.pos_activation_height = 0
        config.user.pos_signed_activation_height = 0
        config.user.pos_block_interval = 5
        config.user.pos_attester_fraction = 2000
        config.user.deterministic_block_timestamp = True
        previous_lead = config.dev.block_lead_timestamp
        config.dev.block_lead_timestamp = 3600
        self.addCleanup(setattr, config.dev, 'block_lead_timestamp', previous_lead)
        activation = patch.object(pos, 'MIN_STAKE_100K_ACTIVATION_HEIGHT', 3)
        activation.start()
        self.addCleanup(activation.stop)
        for name in ('CERTIFICATE_ACTIVATION_HEIGHT', 'CERTIFICATE_DIGEST_ACTIVATION_HEIGHT'):
            patcher = patch.object(pos, name, 1_000_000)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = State()
        self.chain = ChainManager(self.state)
        self.genesis = self._build_genesis()
        self.assertTrue(self.chain.load(self.genesis))

    def tearDown(self):
        for name, value in self._prev.items():
            setattr(config.user, name, value)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _build_genesis(self):
        treasury = slhdsa.KeyPair.generate('ml_dsa_44')
        block = Block.create(config.dev, 0,
                             config.user.genesis_prev_headerhash,
                             config.user.genesis_timestamp,
                             [], treasury.address, None, None)
        block._data.ClearField('genesis_balance')
        max_supply = block._data.genesis_balance.add()
        max_supply.address = b'\x00' * 32
        max_supply.balance = int(config.dev.max_coin_supply * config.dev.shor_per_quanta)
        entry = block._data.genesis_balance.add()
        entry.address = self.validator.address
        entry.balance = 99_000 * SHOR
        entry.staked_balance = 1_000 * SHOR
        max_supply.balance -= entry.balance + entry.staked_balance
        block.set_state_root(config.dev, compute_genesis_state_root(block))
        return block

    def _sign(self, block, proposer):
        block.pbdata.header.proposer_public_key = proposer.public_key
        block.pbdata.header.proposer_signature = pos.sign_header(
            {'algorithm': 'ml_dsa_44', 'public_key': self.validator.pk,
             'secret_key': self.validator.sk},
            block.headerhash, chainid.signing_chain_id(block.block_number))

    def _coinbase_rewards(self, parent):
        reward_total = int(BlockHeader.block_reward_calc(
            parent.block_number + 1, config.dev, self.chain.total_coin_supply))
        return self.chain.expected_coinbase_rewards(parent, reward_total, b'')

    def _produce_block(self, number, parent, transactions=()):
        proposer = pos.proposer_for(self.chain, number, parent.headerhash)
        self.assertIsNotNone(proposer)
        block = Block.create(config.dev, number, parent.headerhash,
                             parent.timestamp, list(transactions), proposer.address,
                             None, None, base_fee=0,
                             coinbase_rewards=self._coinbase_rewards(parent),
                             total_coin_supply=self.chain.total_coin_supply)
        root = self.chain.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self._sign(block, proposer)
        self.assertTrue(block.validate(self.chain, {}))
        return block, proposer

    def test_real_stake_transaction_top_up_continues_across_activation(self):
        block_one, _ = self._produce_block(1, self.genesis)
        self.assertTrue(self.chain.add_block(block_one))
        stake = StakeTransaction.create(self.validator.pk, 99_000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.validator, height=2)
        block_two, proposer = self._produce_block(2, block_one, [stake])
        self.assertEqual('v0', proposer.key_id)
        self.assertTrue(self.chain.add_block(block_two))
        self.assertEqual(
            100_000 * SHOR,
            self.chain.get_staked_balance_at_hash(block_two.headerhash,
                                                  self.validator.address))
        block_three, proposer_three = self._produce_block(3, block_two)
        self.assertEqual('v0', proposer_three.key_id)
        self.assertTrue(self.chain.add_block(block_three))


class TestKeyrotateBond(TestCase):
    def _module(self):
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'qsc_keyrotate.py')
        spec = importlib.util.spec_from_file_location('qsc_keyrotate_bond_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_register_bond_follows_the_node_height(self):
        kr = self._module()
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        args = SimpleNamespace(new_key='unused', node_ready=True, execute=False,
                               old_key=None, rpc='127.0.0.1:1')
        old_getter = chainid._height_getter
        self.addCleanup(setattr, chainid, '_height_getter', old_getter)
        cases = (
            (4798, 1_000 * SHOR, 0),
            (4799, 99_999 * SHOR, 1),
            (4799, 100_000 * SHOR, 0),
        )
        for height, balance, expected in cases:
            info = SimpleNamespace(block_height=height, finalized_height=height)
            state = SimpleNamespace(balance=balance, nonce=0, staked_balance=0)
            with patch.object(kr, 'load_key', return_value=(key, 'new-key', False)), \
                    patch.object(kr, 'stub', return_value=Mock()), \
                    patch.object(kr, 'node_info', return_value=info), \
                    patch.object(kr, 'registry', return_value=qsc_pb2.ValidatorRegistry()), \
                    patch.object(kr, 'address_state', return_value=state), \
                    patch('builtins.print'):
                self.assertEqual(expected, kr.cmd_register(args))
