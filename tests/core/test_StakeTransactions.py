# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.finality import FinalityManager, make_vote
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.crypto import slhdsa
from tests.misc.helper import get_alice_xmss, set_default_balance_size, set_qrl_dir

SHOR = int(config.dev.shor_per_quanta)


class TestStakeTransactions(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()
        self.balance = set_default_balance_size(100000 * SHOR)
        self.balance.__enter__()
        self.state = State()
        self.chain_manager = ChainManager(self.state)
        self.genesis = GenesisBlock()
        self.assertTrue(self.chain_manager.load(self.genesis))
        self.key = slhdsa.KeyPair.generate('ml_dsa_44')
        self.miner = get_alice_xmss(4)
        self.amount = 20000 * SHOR

    def tearDown(self):
        self.balance.__exit__(None, None, None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _add_block(self, number, parent, transactions):
        block = Block.create(config.dev, number, parent.headerhash, parent.timestamp,
                             transactions, self.miner.address, None, None, base_fee=0)
        block.set_state_root(config.dev, self.chain_manager.compute_block_state_root(block))
        self.assertTrue(self.chain_manager.add_block(block))
        return block

    def test_stake_unstake_withdraw_flow(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)

        block_one = self._add_block(1, self.genesis, [stake])
        address_state = self.chain_manager._state._db.get_raw(self.key.address)
        from qsc.generated import qsc_pb2
        account = qsc_pb2.OptimizedAddressState()
        account.ParseFromString(bytes(address_state))
        self.assertEqual(self.amount, account.staked_balance)
        self.assertEqual(100000 * SHOR - self.amount, account.balance)

        config.dev.stake_unbonding_blocks = 1
        unstake = UnstakeTransaction.create(self.key.pk, self.amount, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        block_two = self._add_block(2, block_one, [unstake])

        withdraw = WithdrawStakeTransaction.create(self.key.pk, self.amount, 0)
        withdraw._data.nonce = 3
        withdraw.sign(self.key)
        block_three = self._add_block(3, block_two, [withdraw])

        address_state = self.chain_manager._state._db.get_raw(self.key.address)
        account = qsc_pb2.OptimizedAddressState()
        account.ParseFromString(bytes(address_state))
        self.assertEqual(0, account.staked_balance)
        self.assertEqual(0, account.unbonding_balance)
        self.assertEqual(100000 * SHOR, account.balance)
        self.assertEqual(3, block_three.block_number)

    def test_unstake_requires_stake(self):
        unstake = UnstakeTransaction.create(self.key.pk, 1, 0)
        unstake._data.nonce = 1
        unstake.sign(self.key)
        block = Block.create(config.dev, 1, self.genesis.headerhash, self.genesis.timestamp,
                             [unstake], self.key.address, None, None, base_fee=0)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self.assertFalse(self.chain_manager.add_block(block))

    def test_activation_height_gates_staking(self):
        config.dev.stake_activation_height = 10
        self.addCleanup(setattr, config.dev, 'stake_activation_height', 0)
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block = Block.create(config.dev, 1, self.genesis.headerhash, self.genesis.timestamp,
                             [stake], self.key.address, None, None, base_fee=0)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self.assertFalse(self.chain_manager.add_block(block))

    def test_stake_signature_is_bound_to_the_chain(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        old_genesis = config.genesis_header_hash
        try:
            config.genesis_header_hash = b'\x99' * 32
            self.assertFalse(stake.validate(True))
        finally:
            config.genesis_header_hash = old_genesis

    def test_staked_finality_weight(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        keyring = {'v0': {'algorithm': 'ml_dsa_44', 'public_key': self.key.pk.hex()}}
        manager = FinalityManager(self.chain_manager, keyring)
        vote = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        self.assertTrue(manager.on_vote(vote))
        self.assertEqual(1, self.chain_manager.finalized_height())


    def test_equivocation_slash_burns_stake(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        vote_a = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        vote_b = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, self.genesis.headerhash)
        slash = SlashTransaction.create(self.key.pk, 'ml_dsa_44', 1,
                                        vote_a.headerhash, vote_a.signature,
                                        vote_b.headerhash, vote_b.signature,
                                        self.amount, 0, 0, fee=0)
        self.assertTrue(slash.verify_evidence())
        self._add_block(2, block_one, [slash])

        from qsc.generated import qsc_pb2
        account = qsc_pb2.OptimizedAddressState()
        account.ParseFromString(bytes(self.chain_manager._state._db.get_raw(self.key.address)))
        self.assertEqual(0, account.staked_balance)
        self.assertEqual(0, account.unbonding_balance)


    def test_finality_uses_stake_at_voted_height(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, self.amount, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        self._add_block(2, block_one, [unstake])
        self.assertEqual(0, self.chain_manager.get_staked_balance(self.key.address))
        self.assertEqual(self.amount,
                         self.chain_manager.get_staked_balance_at(1, self.key.address))

        other = slhdsa.KeyPair.generate('ml_dsa_44')
        keyring = {
            'v0': {'algorithm': 'ml_dsa_44', 'public_key': self.key.pk.hex()},
            'v1': {'algorithm': 'ml_dsa_44', 'public_key': other.pk.hex()},
        }
        manager = FinalityManager(self.chain_manager, keyring)
        vote = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        self.assertTrue(manager.on_vote(vote))
        self.assertEqual(1, self.chain_manager.finalized_height())


    def test_slash_fee_must_be_zero(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])
        vote_a = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        vote_b = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, self.genesis.headerhash)
        slash = SlashTransaction.create(self.key.pk, 'ml_dsa_44', 1,
                                        vote_a.headerhash, vote_a.signature,
                                        vote_b.headerhash, vote_b.signature,
                                        self.amount, 0, 0, fee=0)
        slash._data.fee = 1
        self.assertFalse(slash.validate(True))

    def test_slash_transaction_is_exempt_from_base_fee(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])
        vote_a = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        vote_b = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, self.genesis.headerhash)
        slash = SlashTransaction.create(self.key.pk, 'ml_dsa_44', 1,
                                        vote_a.headerhash, vote_a.signature,
                                        vote_b.headerhash, vote_b.signature,
                                        self.amount, 0, 0, fee=0)
        block = Mock()
        block.blockheader.base_fee = 1000
        self.assertTrue(self.chain_manager.transaction_meets_base_fee(block, slash))


    def test_slash_transaction_hash_must_match(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])
        vote_a = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, block_one.headerhash)
        vote_b = make_vote('v0', 'ml_dsa_44', self.key.sk, 1, self.genesis.headerhash)
        slash = SlashTransaction.create(self.key.pk, 'ml_dsa_44', 1,
                                        vote_a.headerhash, vote_a.signature,
                                        vote_b.headerhash, vote_b.signature,
                                        self.amount, 0, 0, fee=0)
        original_hash = slash.txhash
        slash._data.transaction_hash = b'\x00' * 32
        self.assertFalse(slash.validate(True))
        slash._data.transaction_hash = original_hash
        self.assertTrue(slash.validate(True))
