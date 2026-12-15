# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import chainid, config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.finality import make_vote
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.crypto import slhdsa
from tests.misc.helper import get_alice_key, set_default_balance_size, set_qrl_dir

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
        self.miner = get_alice_key(4)
        self.amount = 20000 * SHOR

    def tearDown(self):
        self.balance.__exit__(None, None, None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _add_block(self, number, parent, transactions):
        block = Block.create(config.dev, number, parent.headerhash, parent.timestamp,
                             transactions, self.miner.address, None, None, base_fee=0)
        block.set_state_root(config.dev, self.chain_manager.compute_block_state_root(block))
        self.assertTrue(self.chain_manager.add_block(block, check_admission=False))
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

        # The unbonding period is committed in the dev config, so tests must
        # change that value (not the local user config).
        config.dev.stake_unbonding_blocks = 1
        self.addCleanup(setattr, config.dev, 'stake_unbonding_blocks', 14 * 24 * 60)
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

    def test_stake_flushes_pending_reward(self):
        from qsc.generated import qsc_pb2
        from qsc.core.OptimizedAddressState import OptimizedAddressState
        account = OptimizedAddressState.get_default(self.key.address)
        account._data.pending_reward = 12345
        self.chain_manager._state._db.put_raw(self.key.address, account.pbdata.SerializeToString())

        stake = StakeTransaction.create(self.key.pk, self.amount, 0, pending_flush=12345)
        stake._data.nonce = 1
        stake.sign(self.key)
        self._add_block(1, self.genesis, [stake])

        account = qsc_pb2.OptimizedAddressState()
        account.ParseFromString(bytes(self.chain_manager._state._db.get_raw(self.key.address)))
        self.assertEqual(0, account.pending_reward)
        self.assertEqual(self.amount, account.staked_balance)
        self.assertEqual(100000 * SHOR - self.amount + 12345, account.balance)

    def test_stake_pending_flush_exceeds_pending_reward_is_rejected(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0, pending_flush=1)
        stake._data.nonce = 1
        stake.sign(self.key)
        block = Block.create(config.dev, 1, self.genesis.headerhash, self.genesis.timestamp,
                             [stake], self.key.address, None, None, base_fee=0)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self.assertFalse(self.chain_manager.add_block(block, check_admission=False))

    def test_unstake_requires_stake(self):
        unstake = UnstakeTransaction.create(self.key.pk, 1, 0)
        unstake._data.nonce = 1
        unstake.sign(self.key)
        block = Block.create(config.dev, 1, self.genesis.headerhash, self.genesis.timestamp,
                             [unstake], self.key.address, None, None, base_fee=0)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self.assertFalse(self.chain_manager.add_block(block, check_admission=False))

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
        self.assertFalse(self.chain_manager.add_block(block, check_admission=False))

    def test_stake_signature_is_bound_to_the_chain(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        # The chain ID is derived from the genesis block this node loaded, so a
        # different genesis (another chain) must invalidate the signature.
        with patch.object(chainid, 'genesis_header_hash', return_value=b'\x99' * 32):
            self.assertFalse(stake.validate(True))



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


    def test_slash_cannot_target_another_account(self):
        # A slashing transaction must slash the account that owns the evidence
        # key. Pointing master_addr at an unrelated account used to zero that
        # account's stake without any evidence against it.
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
        victim = slhdsa.KeyPair.generate('ml_dsa_44')
        slash._data.master_addr = victim.address
        slash.update_txhash()
        self.assertFalse(slash.validate(True))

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

    def _read_account(self, address):
        from qsc.generated import qsc_pb2
        account = qsc_pb2.OptimizedAddressState()
        account.ParseFromString(bytes(self.chain_manager._state._db.get_raw(address)))
        return account

    def _rejected_block(self, number, parent, transactions):
        block = Block.create(config.dev, number, parent.headerhash, parent.timestamp,
                             transactions, self.miner.address, None, None, base_fee=0)
        root = self.chain_manager.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        self.assertFalse(self.chain_manager.add_block(block, check_admission=False))

    def test_transfer_cannot_spend_staked_balance(self):
        # Stake 20,000 QSC, leaving 80,000 QSC spendable.
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        # 90,000 QSC exceeds the spendable balance; the locked stake must not
        # cover the shortfall.
        transfer = TransferTransaction.create(addrs_to=[self.miner.address],
                                              amounts=[90000 * SHOR],
                                              message_data=None, fee=0,
                                              public_key=self.key.pk)
        transfer._data.nonce = 2
        transfer.sign(self.key)
        self._rejected_block(2, block_one, [transfer])

    def test_transfer_preserves_staked_balance(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        transfer = TransferTransaction.create(addrs_to=[self.miner.address],
                                              amounts=[50000 * SHOR],
                                              message_data=None, fee=0,
                                              public_key=self.key.pk)
        transfer._data.nonce = 2
        transfer.sign(self.key)
        self._add_block(2, block_one, [transfer])

        account = self._read_account(self.key.address)
        self.assertEqual(100000 * SHOR - self.amount - 50000 * SHOR, account.balance)
        self.assertEqual(self.amount, account.staked_balance)

    # ------------------------------------------------------------------
    # Staking matrix
    # ------------------------------------------------------------------
    def _set_unbonding_blocks(self, blocks):
        previous = config.dev.stake_unbonding_blocks
        config.dev.stake_unbonding_blocks = blocks
        self.addCleanup(setattr, config.dev, 'stake_unbonding_blocks', previous)

    def test_stake_zero_amount_is_rejected(self):
        with self.assertRaises(ValueError):
            StakeTransaction.create(self.key.pk, 0, 0)
        with self.assertRaises(ValueError):
            StakeTransaction.create(self.key.pk, -1, 0)

    def test_stake_negative_fee_is_rejected(self):
        with self.assertRaises(ValueError):
            StakeTransaction.create(self.key.pk, self.amount, -1)

    def test_stake_above_balance_is_rejected(self):
        stake = StakeTransaction.create(self.key.pk, 100000 * SHOR + 1, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        self._rejected_block(1, self.genesis, [stake])

    def test_stake_exact_balance_succeeds(self):
        stake = StakeTransaction.create(self.key.pk, 100000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        self._add_block(1, self.genesis, [stake])

        account = self._read_account(self.key.address)
        self.assertEqual(100000 * SHOR, account.staked_balance)
        self.assertEqual(0, account.balance)

    def test_stake_charges_fee(self):
        amount = 100000 * SHOR - 5
        stake = StakeTransaction.create(self.key.pk, amount, 5)
        stake._data.nonce = 1
        stake.sign(self.key)
        self._add_block(1, self.genesis, [stake])

        account = self._read_account(self.key.address)
        self.assertEqual(amount, account.staked_balance)
        self.assertEqual(0, account.balance)

    def test_stake_amount_plus_fee_above_balance_is_rejected(self):
        # One shor short of covering amount + fee.
        stake = StakeTransaction.create(self.key.pk, 100000 * SHOR - 4, 5)
        stake._data.nonce = 1
        stake.sign(self.key)
        self._rejected_block(1, self.genesis, [stake])

    def test_second_stake_accumulates(self):
        first = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        first._data.nonce = 1
        first.sign(self.key)
        block_one = self._add_block(1, self.genesis, [first])

        second = StakeTransaction.create(self.key.pk, 5000 * SHOR, 0)
        second._data.nonce = 2
        second.sign(self.key)
        self._add_block(2, block_one, [second])

        account = self._read_account(self.key.address)
        self.assertEqual(25000 * SHOR, account.staked_balance)
        self.assertEqual(75000 * SHOR, account.balance)

    # ------------------------------------------------------------------
    # Unstaking matrix
    # ------------------------------------------------------------------
    def test_unstake_zero_amount_is_rejected(self):
        with self.assertRaises(ValueError):
            UnstakeTransaction.create(self.key.pk, 0, 0)

    def test_unstake_more_than_staked_is_rejected(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, self.amount + 1, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        self._rejected_block(2, block_one, [unstake])

    def test_unstake_partial_keeps_remainder_staked(self):
        self._set_unbonding_blocks(3)
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 5000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        self._add_block(2, block_one, [unstake])

        account = self._read_account(self.key.address)
        self.assertEqual(15000 * SHOR, account.staked_balance)
        self.assertEqual(5000 * SHOR, account.unbonding_balance)
        self.assertEqual(2 + 3, account.unbonding_height)

    def test_second_unstake_while_unbonding_is_rejected(self):
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        first = UnstakeTransaction.create(self.key.pk, 5000 * SHOR, 0)
        first._data.nonce = 2
        first.sign(self.key)
        block_two = self._add_block(2, block_one, [first])

        second = UnstakeTransaction.create(self.key.pk, 5000 * SHOR, 0)
        second._data.nonce = 3
        second.sign(self.key)
        self._rejected_block(3, block_two, [second])

    def test_unstake_fee_is_charged_from_spendable_balance(self):
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 20000 * SHOR, 5)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        self._add_block(2, block_one, [unstake])

        account = self._read_account(self.key.address)
        self.assertEqual(0, account.staked_balance)
        self.assertEqual(20000 * SHOR, account.unbonding_balance)
        self.assertEqual(80000 * SHOR - 5, account.balance)

    def test_unstake_fee_cannot_come_from_staked_balance(self):
        stake = StakeTransaction.create(self.key.pk, 100000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        # Nothing is spendable, so even a 1 shor fee must be refused.
        unstake = UnstakeTransaction.create(self.key.pk, 100000 * SHOR, 1)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        self._rejected_block(2, block_one, [unstake])

        # The same request with a zero fee is accepted.
        fee_free = UnstakeTransaction.create(self.key.pk, 100000 * SHOR, 0)
        fee_free._data.nonce = 2
        fee_free.sign(self.key)
        self._add_block(2, block_one, [fee_free])

        account = self._read_account(self.key.address)
        self.assertEqual(0, account.staked_balance)
        self.assertEqual(100000 * SHOR, account.unbonding_balance)

    # ------------------------------------------------------------------
    # Withdrawal matrix
    # ------------------------------------------------------------------
    def test_withdraw_without_unbonding_is_rejected(self):
        stake = StakeTransaction.create(self.key.pk, self.amount, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        withdraw = WithdrawStakeTransaction.create(self.key.pk, self.amount, 0)
        withdraw._data.nonce = 2
        withdraw.sign(self.key)
        self._rejected_block(2, block_one, [withdraw])

    def test_withdraw_before_unbonding_is_rejected(self):
        self._set_unbonding_blocks(2)
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        block_two = self._add_block(2, block_one, [unstake])
        # Unbonding completes at height 4.
        self.assertEqual(4, self._read_account(self.key.address).unbonding_height)

        withdraw = WithdrawStakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        withdraw._data.nonce = 3
        withdraw.sign(self.key)
        self._rejected_block(3, block_two, [withdraw])

    def test_withdraw_at_unbonding_height_succeeds(self):
        self._set_unbonding_blocks(1)
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        block_two = self._add_block(2, block_one, [unstake])

        withdraw = WithdrawStakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        withdraw._data.nonce = 3
        withdraw.sign(self.key)
        self._add_block(3, block_two, [withdraw])

        account = self._read_account(self.key.address)
        self.assertEqual(0, account.unbonding_balance)
        self.assertEqual(100000 * SHOR, account.balance)

    def test_withdraw_more_than_unbonding_is_rejected(self):
        self._set_unbonding_blocks(1)
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        block_two = self._add_block(2, block_one, [unstake])

        # The fee is paid out of the unbonding balance, so amount + fee must fit.
        withdraw = WithdrawStakeTransaction.create(self.key.pk, 20000 * SHOR, 1)
        withdraw._data.nonce = 3
        withdraw.sign(self.key)
        self._rejected_block(3, block_two, [withdraw])

    def test_withdraw_charges_fee_and_allows_partial_then_remainder(self):
        self._set_unbonding_blocks(1)
        stake = StakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        unstake = UnstakeTransaction.create(self.key.pk, 20000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(self.key)
        block_two = self._add_block(2, block_one, [unstake])

        partial = WithdrawStakeTransaction.create(self.key.pk, 10000 * SHOR, 7)
        partial._data.nonce = 3
        partial.sign(self.key)
        block_three = self._add_block(3, block_two, [partial])

        account = self._read_account(self.key.address)
        self.assertEqual(10000 * SHOR - 7, account.unbonding_balance)
        self.assertEqual(90000 * SHOR, account.balance)

        remainder = WithdrawStakeTransaction.create(self.key.pk, 10000 * SHOR - 7, 0)
        remainder._data.nonce = 4
        remainder.sign(self.key)
        self._add_block(4, block_three, [remainder])

        account = self._read_account(self.key.address)
        self.assertEqual(0, account.unbonding_balance)
        self.assertEqual(100000 * SHOR - 7, account.balance)

    def test_withdraw_zero_amount_is_rejected(self):
        with self.assertRaises(ValueError):
            WithdrawStakeTransaction.create(self.key.pk, 0, 0)

    def test_fully_staked_account_cannot_transfer(self):
        # Stake the entire balance: nothing spendable remains, so even a small
        # transfer fails even though the account holds a large locked stake.
        stake = StakeTransaction.create(self.key.pk, 100000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(self.key)
        block_one = self._add_block(1, self.genesis, [stake])

        transfer = TransferTransaction.create(addrs_to=[self.miner.address],
                                              amounts=[100 * SHOR],
                                              message_data=None, fee=0,
                                              public_key=self.key.pk)
        transfer._data.nonce = 2
        transfer.sign(self.key)
        self._rejected_block(2, block_one, [transfer])
