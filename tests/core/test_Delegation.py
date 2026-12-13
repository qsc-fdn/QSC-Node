# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import delegation, pos
from qsc.core.delegation import (DELEGATION_BOOK_ADDRESS, MAX_DELEGATIONS, add,
                                 amount_of, book_from_value, book_value,
                                 delegated_in, delegated_out, delegated_totals,
                                 delegators_of, drop_delegator, subtract)
from qsc.core.txs.DelegateTransaction import DelegateTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.UndelegateTransaction import UndelegateTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.validator_registry import registry_from_records, to_validators
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2


class TestDelegationBook(TestCase):
    def test_book_value_round_trip(self):
        book = qsc_pb2.DelegationBook()
        add(book, b'\x01' * 32, b'\x02' * 32, 7)
        decoded = book_from_value(book_value(book))
        self.assertEqual(1, len(decoded.entries))
        self.assertEqual(b'\x01' * 32, bytes(decoded.entries[0].delegator))
        self.assertEqual(7, decoded.entries[0].amount)

    def test_book_is_committed_under_a_reserved_key(self):
        self.assertEqual(32, len(DELEGATION_BOOK_ADDRESS))
        self.assertNotEqual(DELEGATION_BOOK_ADDRESS, b'\x00' * 32)

    def test_add_merges_into_one_entry(self):
        book = qsc_pb2.DelegationBook()
        self.assertTrue(add(book, b'\x01' * 32, b'\x02' * 32, 5))
        self.assertTrue(add(book, b'\x01' * 32, b'\x02' * 32, 4))
        self.assertEqual(1, len(book.entries))
        self.assertEqual(9, amount_of(book, b'\x01' * 32, b'\x02' * 32))

    def test_add_rejects_zero_and_a_full_book(self):
        book = qsc_pb2.DelegationBook()
        self.assertFalse(add(book, b'\x01' * 32, b'\x02' * 32, 0))
        for index in range(MAX_DELEGATIONS):
            self.assertTrue(add(book, index.to_bytes(32, 'big'), b'\x02' * 32, 1))
        self.assertFalse(add(book, b'\xff' * 32, b'\x02' * 32, 1))
        # An existing pair may still grow: the cap is on entries, not stake.
        self.assertTrue(add(book, (0).to_bytes(32, 'big'), b'\x02' * 32, 1))

    def test_subtract_drops_the_entry_at_zero(self):
        book = qsc_pb2.DelegationBook()
        add(book, b'\x01' * 32, b'\x02' * 32, 5)
        self.assertFalse(subtract(book, b'\x01' * 32, b'\x02' * 32, 6))
        self.assertTrue(subtract(book, b'\x01' * 32, b'\x02' * 32, 2))
        self.assertEqual(3, amount_of(book, b'\x01' * 32, b'\x02' * 32))
        self.assertTrue(subtract(book, b'\x01' * 32, b'\x02' * 32, 3))
        self.assertEqual(0, len(book.entries))

    def test_drop_delegator_removes_only_its_entries(self):
        book = qsc_pb2.DelegationBook()
        add(book, b'\x01' * 32, b'\x02' * 32, 5)
        add(book, b'\x01' * 32, b'\x03' * 32, 6)
        add(book, b'\x09' * 32, b'\x02' * 32, 7)
        self.assertEqual(2, drop_delegator(book, b'\x01' * 32))
        self.assertEqual(1, len(book.entries))
        self.assertEqual(0, delegated_out(book, b'\x01' * 32))
        self.assertEqual(7, delegated_in(book, b'\x02' * 32))

    def test_totals_are_per_validator_and_sorted_for_delegators(self):
        book = qsc_pb2.DelegationBook()
        add(book, b'\x05' * 32, b'\x02' * 32, 5)
        add(book, b'\x01' * 32, b'\x02' * 32, 3)
        add(book, b'\x01' * 32, b'\x03' * 32, 2)
        self.assertEqual(8, delegated_in(book, b'\x02' * 32))
        self.assertEqual({b'\x02' * 32: 8, b'\x03' * 32: 2}, delegated_totals(book))
        self.assertEqual([(b'\x01' * 32, 3), (b'\x05' * 32, 5)],
                         delegators_of(book, b'\x02' * 32))


class TestDelegationRevert(TestCase):
    def test_slash_revert_restores_the_flag_and_the_dropped_delegations(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        book = qsc_pb2.DelegationBook()
        add(book, key.address, b'\x02' * 32, 500)

        tx = SlashTransaction.create(key.pk, 'ml_dsa_44', 5000, b'\x11' * 32, b'sig1',
                                     b'\x22' * 32, b'sig2', 10 ** 13, 0, 0, 0)
        dropped = tx._data.slash.dropped_delegations.add()
        dropped.delegator = key.address
        dropped.validator = b'\x02' * 32
        dropped.amount = 500

        address_state = Mock(staked_balance=10 ** 13, unbonding_balance=0,
                             unbonding_height=0)
        container = Mock(validator_registry=registry, delegation_book=book,
                         addresses_state={tx.addr_from: address_state},
                         paginated_tx_hash=Mock(), total_supply_delta=0,
                         block_number=pos.DELEGATION_TRIM_ACTIVATION_HEIGHT - 1)

        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(0, amount_of(book, key.address, b'\x02' * 32))
        self.assertTrue(registry.entries[0].slashed)

        # A revert runs on a fresh container, so it must restore from the
        # transaction rather than from anything the apply left in memory.
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(500, amount_of(book, key.address, b'\x02' * 32))
        self.assertFalse(registry.entries[0].slashed)


class TestDelegationWeight(TestCase):
    def _key(self):
        return slhdsa.KeyPair.generate('ml_dsa_44')

    def test_delegated_stake_adds_weight_but_not_eligibility(self):
        key = self._key()
        registry = registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        cm = Mock()
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE

        weighted = to_validators(registry, cm, 0, min_stake=pos.MIN_STAKE,
                                 delegated_lookup=lambda _address: 5000)
        self.assertEqual([pos.MIN_STAKE + 5000], [v.stake for v in weighted])

        # Own bond below MIN_STAKE: delegation must not buy a place in the set.
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE - 1
        excluded = to_validators(registry, cm, 0, min_stake=pos.MIN_STAKE,
                                 delegated_lookup=lambda _address: 10 ** 15)
        self.assertEqual([], excluded)


class TestDelegatedRewardSplit(TestCase):
    def _validators(self):
        return [pos.Validator(key_id='a', address=b'\x01' * 32, stake=100),
                pos.Validator(key_id='b', address=b'\x02' * 32, stake=100)]

    def test_delegators_are_paid_from_the_validator_share(self):
        book = qsc_pb2.DelegationBook()
        add(book, b'\x0a' * 32, b'\x01' * 32, 3000)
        add(book, b'\x0b' * 32, b'\x01' * 32, 1000)

        distribution = pos.attester_distribution(
            self._validators(), 1000, lambda _address: 0, 0,
            delegators_lookup=lambda address: delegators_of(book, address),
            commission_bps=1000)

        by_address = {address: (amount, payout, stake)
                      for address, amount, payout, stake in distribution}
        # Validator b keeps its whole 500; validator a keeps 10% commission plus
        # the rounding dust, and its delegators take the rest pro rata.
        self.assertEqual(500, by_address[b'\x02' * 32][0])
        self.assertEqual(337, by_address[b'\x0a' * 32][0])
        self.assertEqual(112, by_address[b'\x0b' * 32][0])
        self.assertEqual(51, by_address[b'\x01' * 32][0])
        self.assertEqual(51, by_address[b'\x01' * 32][1])
        self.assertEqual(0, by_address[b'\x01' * 32][2])
        self.assertEqual(1000, sum(entry[1] for entry in distribution))

    def test_split_is_a_no_op_without_delegations(self):
        without = pos.attester_distribution(self._validators(), 1000,
                                            lambda _address: 0, 0)
        with_lookup = pos.attester_distribution(
            self._validators(), 1000, lambda _address: 0, 0,
            delegators_lookup=lambda _address: [], commission_bps=1000)
        self.assertEqual(without, with_lookup)

    def test_split_is_independent_of_entry_order(self):
        first = qsc_pb2.DelegationBook()
        add(first, b'\x0a' * 32, b'\x01' * 32, 3000)
        add(first, b'\x0b' * 32, b'\x01' * 32, 1000)
        second = qsc_pb2.DelegationBook()
        add(second, b'\x0b' * 32, b'\x01' * 32, 1000)
        add(second, b'\x0a' * 32, b'\x01' * 32, 3000)
        split = lambda book: sorted(pos.attester_distribution(  # noqa: E731
            self._validators(), 1000, lambda _address: 0, 0,
            delegators_lookup=lambda address: delegators_of(book, address),
            commission_bps=1000))
        self.assertEqual(split(first), split(second))


class TestDelegationTransactions(TestCase):
    def _key(self):
        return slhdsa.KeyPair.generate('ml_dsa_44')

    def _container(self, block_number, validator_key, balance=10 ** 15,
                   staked=10 ** 15):
        registry = registry_from_records([
            {'key_id': 'v0', 'algorithm': 'ml_dsa_44',
             'public_key': validator_key.pk.hex()}])
        address_state = Mock()
        address_state.balance = balance
        address_state.staked_balance = staked
        address_state.unbonding_balance = 0
        container = Mock()
        container.block_number = block_number
        container.validator_registry = registry
        container.delegation_book = qsc_pb2.DelegationBook()
        container.addresses_state = {}
        container.paginated_tx_hash = Mock()
        container.current_dev_config = Mock(stake_unbonding_blocks=288)
        return container, address_state

    def _delegate(self, delegator, validator_key, amount=1000, block_number=70_000):
        tx = DelegateTransaction.create(delegator.pk, validator_key.address, amount, 0)
        tx._data.nonce = 0
        tx.sign(delegator)
        container, address_state = self._container(block_number, validator_key)
        container.addresses_state[tx.addr_from] = address_state
        return tx, container, address_state

    def test_delegate_rejects_before_activation(self):
        tx, container, _ = self._delegate(self._key(), self._key(),
                                          block_number=pos.DELEGATION_ACTIVATION_HEIGHT - 1)
        self.assertFalse(tx._validate_extended(container))
        tx, container, _ = self._delegate(self._key(), self._key(),
                                          amount=pos.MIN_DELEGATION)
        self.assertTrue(tx._validate_extended(container))

    def test_delegate_requires_a_registered_and_active_validator(self):
        tx, container, _ = self._delegate(self._key(), self._key())
        container.validator_registry = qsc_pb2.ValidatorRegistry()
        self.assertFalse(tx._validate_extended(container))

        tx, container, _ = self._delegate(self._key(), self._key())
        container.validator_registry.entries[0].slashed = True
        self.assertFalse(tx._validate_extended(container))

    def test_delegate_rejects_self_and_insufficient_balance(self):
        key = self._key()
        tx = DelegateTransaction.create(key.pk, key.address, 1000, 0)
        container, address_state = self._container(70_000, self._key())
        container.addresses_state[tx.addr_from] = address_state
        self.assertFalse(tx._validate_extended(container))

        tx, container, address_state = self._delegate(self._key(), self._key())
        address_state.balance = 999
        self.assertFalse(tx._validate_extended(container))

    def test_delegate_apply_and_revert(self):
        tx, container, address_state = self._delegate(self._key(), self._key())
        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(1000, amount_of(container.delegation_book, tx.addr_from,
                                         tx.validator))
        address_state.update_balance.assert_called_with(container, 1000, subtract=True)
        address_state.update_staked_balance.assert_called_with(1000)

        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(0, len(container.delegation_book.entries))
        address_state.update_staked_balance.assert_called_with(1000, subtract=True)
        address_state.update_balance.assert_called_with(container, 1000)

    def test_undelegate_apply_and_revert(self):
        delegator = self._key()
        validator = self._key()
        tx, container, address_state = self._delegate(delegator, validator)
        self.assertTrue(tx.apply(Mock(), container))

        out = UndelegateTransaction.create(delegator.pk, validator.address, 400, 0)
        out._data.nonce = 1
        out.sign(delegator)
        container.addresses_state[out.addr_from] = address_state
        self.assertTrue(out._validate_extended(container))
        self.assertTrue(out.apply(Mock(), container))
        self.assertEqual(600, amount_of(container.delegation_book, out.addr_from,
                                        out.validator))
        address_state.set_unbonding_height.assert_called_with(
            container.block_number + 288)
        address_state.update_unbonding_balance.assert_called_with(400)

        self.assertTrue(out.revert(Mock(), container))
        self.assertEqual(1000, amount_of(container.delegation_book, out.addr_from,
                                         out.validator))
        address_state.set_unbonding_height.assert_called_with(0)

    def test_undelegate_requires_a_delegation_and_no_pending_unbonding(self):
        delegator = self._key()
        validator = self._key()
        out = UndelegateTransaction.create(delegator.pk, validator.address, 400, 0)
        out._data.nonce = 0
        out.sign(delegator)
        container, address_state = self._container(70_000, validator)
        container.addresses_state[out.addr_from] = address_state
        self.assertFalse(out._validate_extended(container))

        add(container.delegation_book, out.addr_from, validator.address, 500)
        self.assertTrue(out._validate_extended(container))
        address_state.unbonding_balance = 1
        self.assertFalse(out._validate_extended(container))

    def test_unstake_cannot_move_delegated_stake(self):
        delegator = self._key()
        validator = self._key()
        unstake = UnstakeTransaction.create(delegator.pk, 400, 0)
        unstake._data.nonce = 0
        unstake.sign(delegator)
        container, address_state = self._container(70_000, validator,
                                                   balance=10 ** 15, staked=500)
        container.current_dev_config.stake_activation_height = 0
        container.addresses_state[unstake.addr_from] = address_state
        self.assertTrue(unstake._validate_extended(container))

        add(container.delegation_book, unstake.addr_from, validator.address, 200)
        # 500 staked of which 200 is promised: 400 cannot leave.
        self.assertFalse(unstake._validate_extended(container))
        address_state.staked_balance = 700
        self.assertTrue(unstake._validate_extended(container))
