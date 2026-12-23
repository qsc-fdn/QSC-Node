# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Chain-level tests for failure modes that can stall the chain or lose coin.

These tests build real blocks on a real ChainManager and state DB. They check
that a bad block is rejected without a partial state change, that coin cannot
be spent twice in one block or after a reorg, and that balances, nonces, stake
and tracked supply stay consistent.
"""
from unittest import TestCase

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.genesis_state import compute_genesis_state_root
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from tests.misc.helper import (get_alice_key, get_bob_key, get_random_key,
                               set_default_balance_size, set_qsc_dir)

SHOR = int(config.dev.shor_per_quanta)
INITIAL = 100_000 * SHOR


def build_funded_genesis(funds):
    """Genesis block whose allocation funds ``funds`` (address -> balance)."""
    treasury = get_random_key()
    block = Block.create(config.dev, 0, config.user.genesis_prev_headerhash,
                         config.user.genesis_timestamp, [], treasury.address,
                         None, None)
    block._data.ClearField('genesis_balance')
    max_supply = block._data.genesis_balance.add()
    max_supply.address = config.dev.coinbase_address
    max_supply.balance = int(config.dev.max_coin_supply * config.dev.shor_per_quanta)
    for address, balance in funds.items():
        entry = block._data.genesis_balance.add()
        entry.address = bytes(address)
        entry.balance = int(balance)
        max_supply.balance -= int(balance)
    block.set_state_root(config.dev, compute_genesis_state_root(block))
    return block


class ChainTestBase(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qsc_dir('no_data')
        self.qsc_dir.__enter__()
        self.balance = set_default_balance_size(0)
        self.balance.__enter__()
        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.miner = get_random_key()
        self.genesis = build_funded_genesis({self.alice.address: INITIAL})
        self.state = State()
        self.chain = ChainManager(self.state)
        self.assertTrue(self.chain.load(self.genesis))

    def tearDown(self):
        self.balance.__exit__(None, None, None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _account(self, address):
        return self.chain.get_optimized_address_state(address)

    def _transfer(self, sender, recipient, amount, fee, nonce):
        tx = TransferTransaction.create(addrs_to=[recipient.address],
                                        amounts=[int(amount)],
                                        message_data=None,
                                        fee=int(fee),
                                        public_key=sender.pk)
        tx._data.nonce = int(nonce)
        tx.sign(sender)
        return tx

    def _block(self, number, parent, transactions):
        block = Block.create(config.dev, number, parent.headerhash,
                             parent.timestamp, list(transactions),
                             self.miner.address, None, None, base_fee=0)
        root = self.chain.compute_block_state_root(block)
        block.set_state_root(config.dev,
                             root if root is not None else b'\x00' * 32)
        return block

    def _add(self, block):
        return self.chain.add_block(block, check_admission=False)

    def _assert_chain_unchanged(self, height, supply, snapshot):
        self.assertEqual(height, self.chain.height)
        self.assertEqual(supply, self.state.total_coin_supply)
        for address, expected in snapshot.items():
            self.assertEqual(expected, self._snapshot(address), address)

    def _snapshot(self, address):
        account = self._account(address)
        return {
            'balance': int(account.balance),
            'staked': int(account.staked_balance),
            'unbonding': int(account.unbonding_balance),
            'pending': int(account.pending_reward),
            'nonce': int(account.nonce),
        }


class TestBlockAtomicity(ChainTestBase):
    def test_same_block_double_spend_is_rejected(self):
        # Each transfer fits alone, but both together exceed the balance.
        first = self._transfer(self.alice, self.bob, 70000 * SHOR, 0, 1)
        second = self._transfer(self.alice, self.bob, 70000 * SHOR, 0, 2)
        supply = self.state.total_coin_supply
        snapshot = {address: self._snapshot(address)
                    for address in (self.alice.address, self.bob.address,
                                    self.miner.address)}

        block = self._block(1, self.genesis, [first, second])
        self.assertFalse(self._add(block))
        self._assert_chain_unchanged(0, supply, snapshot)

        # The account is still usable: a block with only the first transfer
        # must be accepted, so the rejected block did not consume the nonce.
        accepted = self._block(1, self.genesis, [first])
        self.assertTrue(self._add(accepted))
        self.assertEqual(INITIAL - 70000 * SHOR,
                         self._account(self.alice.address).balance)
        self.assertEqual(70000 * SHOR, self._account(self.bob.address).balance)
        self.assertEqual(1, self._account(self.alice.address).nonce)

    def test_duplicate_transaction_in_one_block_is_rejected(self):
        tx = self._transfer(self.alice, self.bob, 100 * SHOR, 1, 1)
        supply = self.state.total_coin_supply
        snapshot = {self.alice.address: self._snapshot(self.alice.address),
                    self.bob.address: self._snapshot(self.bob.address)}

        block = self._block(1, self.genesis, [tx, tx])
        self.assertFalse(self._add(block))
        self._assert_chain_unchanged(0, supply, snapshot)

        self.assertTrue(self._add(self._block(1, self.genesis, [tx])))
        self.assertEqual(100 * SHOR, self._account(self.bob.address).balance)

    def test_out_of_order_nonces_in_one_block_are_rejected(self):
        first = self._transfer(self.alice, self.bob, 100 * SHOR, 0, 1)
        second = self._transfer(self.alice, self.bob, 50 * SHOR, 0, 2)
        supply = self.state.total_coin_supply
        snapshot = {self.alice.address: self._snapshot(self.alice.address),
                    self.bob.address: self._snapshot(self.bob.address)}

        self.assertFalse(self._add(self._block(1, self.genesis, [second, first])))
        self._assert_chain_unchanged(0, supply, snapshot)

        self.assertTrue(self._add(self._block(1, self.genesis, [first, second])))
        self.assertEqual(150 * SHOR, self._account(self.bob.address).balance)
        self.assertEqual(2, self._account(self.alice.address).nonce)

    def test_failed_block_leaves_no_partial_state_change(self):
        # The first transaction is valid; the second cannot cover its amount.
        good = self._transfer(self.alice, self.bob, 100 * SHOR, 5, 1)
        bad = self._transfer(self.alice, self.bob, 999999 * SHOR, 0, 2)
        supply = self.state.total_coin_supply
        snapshot = {address: self._snapshot(address)
                    for address in (self.alice.address, self.bob.address,
                                    self.miner.address,
                                    config.dev.coinbase_address)}

        self.assertFalse(self._add(self._block(1, self.genesis, [good, bad])))
        self._assert_chain_unchanged(0, supply, snapshot)

        self.assertTrue(self._add(self._block(1, self.genesis, [good])))
        self.assertEqual(INITIAL - 100 * SHOR - 5,
                         self._account(self.alice.address).balance)
        self.assertEqual(100 * SHOR, self._account(self.bob.address).balance)
        self.assertEqual(1, self._account(self.alice.address).nonce)

    def test_bad_state_root_is_rejected_and_state_is_unchanged(self):
        tx = self._transfer(self.alice, self.bob, 100 * SHOR, 0, 1)
        supply = self.state.total_coin_supply
        snapshot = {self.alice.address: self._snapshot(self.alice.address),
                    self.bob.address: self._snapshot(self.bob.address)}

        block = self._block(1, self.genesis, [tx])
        block.set_state_root(config.dev, b'\x99' * 32)
        self.assertFalse(self._add(block))
        self._assert_chain_unchanged(0, supply, snapshot)

        self.assertTrue(self._add(self._block(1, self.genesis, [tx])))
        self.assertEqual(100 * SHOR, self._account(self.bob.address).balance)

    def test_recipient_can_spend_received_coins_in_the_same_block(self):
        fund = self._transfer(self.alice, self.bob, 500 * SHOR, 0, 1)
        spend = self._transfer(self.bob, self.miner, 200 * SHOR, 0, 1)
        block = self._block(1, self.genesis, [fund, spend])
        self.assertTrue(self._add(block))

        self.assertEqual(300 * SHOR, self._account(self.bob.address).balance)
        self.assertEqual(1, self._account(self.bob.address).nonce)
        self.assertEqual(INITIAL - 500 * SHOR,
                         self._account(self.alice.address).balance)


class TestCoinConservation(ChainTestBase):
    def test_transfer_conserves_coin_except_the_block_reward(self):
        amount = 123 * SHOR
        fee = 7
        tx = self._transfer(self.alice, self.bob, amount, fee, 1)
        reserve = config.dev.coinbase_address
        supply_before = self.state.total_coin_supply
        total_before = sum(self._account(address).balance for address in
                           (self.alice.address, self.bob.address,
                            self.miner.address, reserve))

        block = self._block(1, self.genesis, [tx])
        self.assertTrue(self._add(block))

        coinbase = Transaction.from_pbdata(block.transactions[0])
        reward = int(coinbase.amount) - fee
        alice = self._account(self.alice.address).balance
        bob = self._account(self.bob.address).balance
        miner = self._account(self.miner.address).balance
        reserve_after = self._account(reserve).balance
        total_after = alice + bob + miner + reserve_after

        self.assertEqual(INITIAL - amount - fee, alice)
        self.assertEqual(amount, bob)
        self.assertEqual(int(coinbase.amount), miner)
        self.assertEqual(total_before, total_after)
        self.assertEqual(supply_before + reward, self.state.total_coin_supply)

    def test_self_transfer_only_pays_the_fee(self):
        fee = 5
        tx = self._transfer(self.alice, self.alice, 100 * SHOR, fee, 1)
        self.assertTrue(self._add(self._block(1, self.genesis, [tx])))

        self.assertEqual(INITIAL - fee, self._account(self.alice.address).balance)
        self.assertEqual(0, self._account(self.bob.address).balance)
        self.assertEqual(1, self._account(self.alice.address).nonce)

    def test_reserve_account_pays_exactly_the_block_reward(self):
        tx = self._transfer(self.alice, self.bob, 100 * SHOR, 5, 1)
        reserve = config.dev.coinbase_address
        before = self._account(reserve).balance
        block = self._block(1, self.genesis, [tx])
        self.assertTrue(self._add(block))

        coinbase = Transaction.from_pbdata(block.transactions[0])
        reward = int(coinbase.amount) - 5
        self.assertEqual(before - reward, self._account(reserve).balance)

    def test_replay_of_a_mined_transaction_is_rejected(self):
        tx = self._transfer(self.alice, self.bob, 100 * SHOR, 0, 1)
        self.assertTrue(self.chain.validate_all(tx, check_nonce=True))
        first = self._block(1, self.genesis, [tx])
        self.assertTrue(self._add(first))
        self.assertEqual(100 * SHOR, self._account(self.bob.address).balance)

        # The same signed transaction may not be admitted or mined again.
        self.assertFalse(self.chain.validate_all(tx, check_nonce=True))
        supply = self.state.total_coin_supply
        snapshot = {self.alice.address: self._snapshot(self.alice.address),
                    self.bob.address: self._snapshot(self.bob.address)}

        replay = self._block(2, first, [tx])
        self.assertFalse(self._add(replay))
        self.assertEqual(1, self.chain.height)
        self.assertEqual(supply, self.state.total_coin_supply)
        for address, expected in snapshot.items():
            self.assertEqual(expected, self._snapshot(address))

    def test_rollback_restores_balances_nonce_and_supply(self):
        initial_supply = self.state.total_coin_supply
        tx_one = self._transfer(self.alice, self.bob, 100 * SHOR, 5, 1)
        block_one = self._block(1, self.genesis, [tx_one])
        self.assertTrue(self._add(block_one))

        tx_two = self._transfer(self.bob, self.alice, 40 * SHOR, 0, 1)
        block_two = self._block(2, block_one, [tx_two])
        self.assertTrue(self._add(block_two))
        self.assertEqual(2, self.chain.height)
        self.assertEqual(INITIAL - 60 * SHOR - 5,
                         self._account(self.alice.address).balance)
        self.assertEqual(60 * SHOR, self._account(self.bob.address).balance)

        removed, ok = self.chain.rollback_to_block(self.genesis.headerhash)
        self.assertTrue(ok)
        self.assertEqual([block_two.headerhash, block_one.headerhash], removed)
        self.assertEqual(0, self.chain.height)
        self.assertEqual(initial_supply, self.state.total_coin_supply)
        for address, expected in (
                (self.alice.address, {'balance': INITIAL, 'nonce': 0}),
                (self.bob.address, {'balance': 0, 'nonce': 0}),
                (self.miner.address, {'balance': 0, 'nonce': 0})):
            account = self._snapshot(address)
            for field, value in expected.items():
                self.assertEqual(value, account[field], (address, field))

    def test_alternate_branch_does_not_duplicate_or_replay_coin(self):
        original = self._transfer(self.alice, self.bob, 100 * SHOR, 5, 1)
        block_one = self._block(1, self.genesis, [original])
        self.assertTrue(self._add(block_one))

        removed, ok = self.chain.rollback_to_block(self.genesis.headerhash)
        self.assertTrue(ok)
        self.assertEqual([block_one.headerhash], removed)

        alternate = self._transfer(self.alice, self.miner, 60 * SHOR, 2, 1)
        self.assertTrue(self._add(self._block(1, self.genesis, [alternate])))
        self.assertEqual(0, self._account(self.bob.address).balance)
        self.assertEqual(INITIAL - 60 * SHOR - 2,
                         self._account(self.alice.address).balance)

        # The old transaction cannot be applied again: its nonce is spent.
        self.assertFalse(self._add(self._block(1, self.genesis, [original])))
        self.assertEqual(0, self._account(self.bob.address).balance)
        self.assertEqual(1, self.chain.height)

    def test_stake_and_unstake_rollback_restores_all_coin(self):
        previous = config.dev.stake_unbonding_blocks
        config.dev.stake_unbonding_blocks = 1
        self.addCleanup(setattr, config.dev, 'stake_unbonding_blocks', previous)
        key = self.alice

        stake = StakeTransaction.create(key.pk, 20000 * SHOR, 0)
        stake._data.nonce = 1
        stake.sign(key)
        block_one = self._block(1, self.genesis, [stake])
        self.assertTrue(self._add(block_one))
        self.assertEqual(80000 * SHOR, self._account(key.address).balance)
        self.assertEqual(20000 * SHOR, self._account(key.address).staked_balance)

        unstake = UnstakeTransaction.create(key.pk, 20000 * SHOR, 0)
        unstake._data.nonce = 2
        unstake.sign(key)
        block_two = self._block(2, block_one, [unstake])
        self.assertTrue(self._add(block_two))
        self.assertEqual(20000 * SHOR, self._account(key.address).unbonding_balance)

        # Reverting the unstake returns the coin to the staked balance.
        removed, ok = self.chain.rollback_to_block(block_one.headerhash)
        self.assertTrue(ok)
        self.assertEqual([block_two.headerhash], removed)
        account = self._snapshot(key.address)
        self.assertEqual(20000 * SHOR, account['staked'])
        self.assertEqual(0, account['unbonding'])
        self.assertEqual(80000 * SHOR, account['balance'])

        # Reverting the stake returns every shor to the spendable balance.
        removed, ok = self.chain.rollback_to_block(self.genesis.headerhash)
        self.assertTrue(ok)
        self.assertEqual([block_one.headerhash], removed)
        account = self._snapshot(key.address)
        self.assertEqual(0, account['staked'])
        self.assertEqual(INITIAL, account['balance'])
        self.assertEqual(0, account['nonce'])
