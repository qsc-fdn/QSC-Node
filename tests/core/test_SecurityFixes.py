# coding=utf-8
"""Tests for the registry-slot fix and the free attester tier.

Attesters stay bond-free and need no balance. A bonded validator must keep
its bond or deregister, and the registry cap ignores expired voluntary-exit
tombstones, so a refundable bond cannot hold a registry slot forever and a
bonded validator cannot unstake or undelegate below its bond while active.
"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import pos
from qsc.core.ChainManager import ChainManager
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.UndelegateTransaction import UndelegateTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.validator_registry import (MAX_VALIDATORS, add_entry,
                                         count_free_attesters,
                                         registered_stake_floor,
                                         registration_has_room)
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2

HEIGHT = 50_000


def _registry_with(count, **extra):
    registry = qsc_pb2.ValidatorRegistry()
    for index in range(count):
        address = (index + 1).to_bytes(32, 'big')
        entry = registry.entries.add()
        entry.address = address
        entry.public_key = b'\x02' * 32
        entry.algorithm = 'ml_dsa_44'
        entry.key_id = 'k%d' % index
        for name, value in extra.items():
            setattr(entry, name, value)
    return registry


class TestAttesterStaysFree(TestCase):
    def test_attester_needs_no_stake_at_any_current_height(self):
        self.assertFalse(pos.attester_stake_required(HEIGHT - 1))
        self.assertFalse(pos.attester_stake_required(HEIGHT))
        self.assertFalse(pos.attester_stake_required(HEIGHT + 1))

    def test_stake_rule_only_applies_in_its_historical_range(self):
        self.assertFalse(pos.attester_stake_required(
            pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT))
        self.assertTrue(pos.attester_stake_required(
            pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT - 1))

    def _eligible(self, height, stake):
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = b'\x01' * 32
        entry.key_id = 'k1'
        entry.public_key = b'\x02' * 32
        entry.algorithm = 'ml_dsa_44'
        manager = ChainManager.__new__(ChainManager)
        manager.get_validator_registry_at_hash = lambda h: registry
        manager.get_staked_balance_at_hash = lambda h, a: stake
        return manager.eligible_attesters(b'\x00' * 32, height)

    def test_zero_balance_key_is_drawn(self):
        self.assertEqual({'k1'}, self._eligible(HEIGHT - 1, 0))
        self.assertEqual({'k1'}, self._eligible(HEIGHT, 0))

    def _register_state(self, tx, block_number, staked):
        state_container = Mock()
        state_container.block_number = block_number
        state_container.current_dev_config.stake_activation_height = 0
        state_container.policy_record = None
        state_container.validator_registry = qsc_pb2.ValidatorRegistry()
        address_state = Mock(balance=0, staked_balance=staked)
        state_container.addresses_state = {tx.addr_from: address_state}
        state_container.stake_lookup = lambda address: staked
        return state_container

    def _attester_tx(self, key_id='att'):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', key_id, 0,
                                                attester_only=True)
        tx._data.nonce = 0
        tx.sign(key)
        return tx

    def test_registration_needs_no_balance(self):
        tx = self._attester_tx()
        self.assertTrue(tx._validate_extended(self._register_state(tx, HEIGHT, 0)))
        self.assertTrue(tx._validate_extended(self._register_state(
            tx, pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT, 0)))

    def test_zero_balance_attesters_still_use_the_tier_cap(self):
        registry = _registry_with(pos.MAX_FREE_ATTESTERS, attester_only=True)
        lookup = lambda address: 0
        self.assertEqual(pos.MAX_FREE_ATTESTERS,
                         count_free_attesters(registry, staked_lookup=lookup,
                                              min_stake=pos.min_stake_at(HEIGHT)))


class TestRegistrySlots(TestCase):
    def test_expired_exit_tombstones_do_not_hold_the_cap_full(self):
        registry = _registry_with(MAX_VALIDATORS)
        for entry in registry.entries[:5]:
            entry.deregistered_height = 10
        at = pos.REGISTRY_FIX_ACTIVATION_HEIGHT
        # Below the fork the old rule still counts every tombstone.
        self.assertFalse(registration_has_room(registry, at - 1))
        self.assertFalse(registration_has_room(registry, 9))
        self.assertTrue(registration_has_room(registry, at))

    def test_slashed_tombstones_still_hold_their_slot(self):
        registry = _registry_with(MAX_VALIDATORS)
        registry.entries[0].slashed = True
        registry.entries[0].deregistered_height = 10
        self.assertFalse(registration_has_room(registry, 100))

    def test_add_entry_prunes_expired_exits_only_when_asked(self):
        registry = _registry_with(MAX_VALIDATORS)
        registry.entries[0].deregistered_height = 10
        self.assertFalse(add_entry(registry, b'\xaa' * 32, b'\x02', 'ml_dsa_44',
                                   'new', attester_only=True))
        self.assertEqual(MAX_VALIDATORS, len(registry.entries))
        self.assertTrue(add_entry(registry, b'\xaa' * 32, b'\x02', 'ml_dsa_44',
                                  'new', attester_only=True,
                                  prune_height=pos.REGISTRY_FIX_ACTIVATION_HEIGHT))
        self.assertEqual(MAX_VALIDATORS, len(registry.entries))
        self.assertIsNone(next((entry for entry in registry.entries
                                if bytes(entry.address) == (1).to_bytes(32, 'big')),
                               None))

    def test_pruning_and_rejoin_are_gated_before_the_fork(self):
        at = pos.REGISTRY_FIX_ACTIVATION_HEIGHT
        # A full registry does not free a slot before the fork.
        registry = _registry_with(MAX_VALIDATORS)
        registry.entries[0].deregistered_height = 10
        before = registry.SerializeToString()
        self.assertFalse(add_entry(registry, b'\xaa' * 32, b'\x02',
                                   'ml_dsa_44', 'new', attester_only=True,
                                   prune_height=at - 1))
        self.assertEqual(before, registry.SerializeToString())
        # An expired address cannot rejoin before the fork either.
        registry2 = _registry_with(3)
        old_address = bytes(registry2.entries[0].address)
        registry2.entries[0].deregistered_height = 10
        before2 = registry2.SerializeToString()
        self.assertFalse(add_entry(registry2, old_address, b'\x02',
                                   'ml_dsa_44', 'fresh', attester_only=True,
                                   prune_height=at - 1))
        self.assertEqual(before2, registry2.SerializeToString())

    def test_retired_key_id_cannot_be_reused(self):
        at = pos.REGISTRY_FIX_ACTIVATION_HEIGHT
        registry = _registry_with(3)
        registry.entries[0].key_id = 'retired'
        registry.entries[0].deregistered_height = 10
        self.assertTrue(add_entry(registry, b'\xaa' * 32, b'\x02',
                                  'ml_dsa_44', 'fresh', prune_height=at))
        self.assertIn('retired', list(registry.retired_key_ids))
        self.assertFalse(add_entry(registry, b'\xbb' * 32, b'\x03',
                                   'ml_dsa_44', 'retired', prune_height=at))
        # A duplicate key_id is refused before any prune runs.
        registry2 = _registry_with(3)
        registry2.entries[0].key_id = 'retired'
        registry2.entries[0].deregistered_height = 10
        before = registry2.SerializeToString()
        self.assertFalse(add_entry(registry2, b'\xbb' * 32, b'\x03',
                                   'ml_dsa_44', 'retired', prune_height=at))
        self.assertEqual(before, registry2.SerializeToString())

    def test_failed_add_does_not_prune_tombstones(self):
        registry = _registry_with(3)
        registry.entries[0].deregistered_height = 10
        registry.entries[1].ip = b'\x01\x02\x03\x04'
        before = registry.SerializeToString()
        self.assertFalse(add_entry(registry, b'\xaa' * 32, b'\x02',
                                   'ml_dsa_44', 'fresh',
                                   ip=b'\x01\x02\x03\x04',
                                   prune_height=pos.REGISTRY_FIX_ACTIVATION_HEIGHT))
        self.assertEqual(before, registry.SerializeToString())

    def test_register_revert_restores_pruned_entries(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = RegisterValidatorTransaction.create(
            key.pk, 'ml_dsa_44', 'new', 0, attester_only=True)
        tx._data.nonce = 0
        tx.sign(key)
        registry = _registry_with(3)
        registry.entries[0].deregistered_height = 10
        before = registry.SerializeToString()
        state_container = Mock()
        state_container.block_number = pos.REGISTRY_FIX_ACTIVATION_HEIGHT
        state_container.validator_registry = registry
        state_container.addresses_state = {tx.addr_from: Mock()}
        state_container.paginated_tx_hash = Mock()
        self.assertTrue(tx.apply(Mock(), state_container))
        self.assertEqual(3, len(registry.entries))
        self.assertIn('k0', list(registry.retired_key_ids))
        self.assertTrue(tx.revert(Mock(), state_container))
        self.assertEqual(before, registry.SerializeToString())

    def _attester_state(self, tx, registry, block_number, staked):
        state_container = Mock()
        state_container.block_number = block_number
        state_container.current_dev_config.stake_activation_height = 0
        state_container.policy_record = None
        state_container.validator_registry = registry
        address_state = Mock(balance=0, staked_balance=staked)
        state_container.addresses_state = {tx.addr_from: address_state}
        state_container.stake_lookup = lambda address: staked
        return state_container

    def _tx(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'new', 0,
                                                attester_only=True)
        tx._data.nonce = 0
        tx.sign(key)
        return tx

    def test_registration_uses_the_slot_rule_from_the_fix(self):
        tx = self._tx()
        full = _registry_with(MAX_VALIDATORS)
        self.assertFalse(tx._validate_extended(
            self._attester_state(tx, full, HEIGHT, 0)))
        # One expired exit gives its slot back.
        full.entries[0].deregistered_height = HEIGHT - 10
        self.assertTrue(tx._validate_extended(
            self._attester_state(tx, full, HEIGHT, 0)))

    def test_expired_address_rejoins_only_from_the_activation_height(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        address = address_from_pk(key.pk)
        at = pos.REGISTRY_FIX_ACTIVATION_HEIGHT

        def tombstone_registry():
            registry = qsc_pb2.ValidatorRegistry()
            add_entry(registry, address, key.pk, 'ml_dsa_44', 'old',
                      attester_only=True)
            registry.entries[0].deregistered_height = 10
            return registry

        def tx(key_id):
            item = RegisterValidatorTransaction.create(
                key.pk, 'ml_dsa_44', key_id, 0, attester_only=True)
            item._data.nonce = 0
            item.sign(key)
            return item

        # Below the fork an existing address is still refused.
        below = tx('new')
        self.assertFalse(below._validate_extended(self._attester_state(
            below, tombstone_registry(), at - 1, 0)))

        # At the fork a fresh key_id can take the expired address back.
        registry = tombstone_registry()
        rejoin = tx('new')
        state = self._attester_state(rejoin, registry, at, 0)
        self.assertTrue(rejoin._validate_extended(state))
        self.assertTrue(rejoin.apply(Mock(), state))
        self.assertEqual(['new'], [entry.key_id for entry in registry.entries])
        self.assertIn('old', list(registry.retired_key_ids))

        # The old key_id cannot be reused for the rejoin.
        same = tx('old')
        self.assertFalse(same._validate_extended(self._attester_state(
            same, tombstone_registry(), at, 0)))

    def test_floor_applies_only_to_active_registered_entries(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        address = address_from_pk(key.pk)
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = address
        entry.key_id = 'v0'
        container = SimpleNamespace(validator_registry=registry)
        # The bond floor is not enforced before its activation height.
        self.assertEqual(0, registered_stake_floor(
            container, address, pos.REGISTRY_FIX_ACTIVATION_HEIGHT - 1))
        self.assertEqual(pos.min_stake_at(HEIGHT),
                         registered_stake_floor(container, address, HEIGHT))
        entry.attester_only = True
        self.assertEqual(0, registered_stake_floor(container, address, HEIGHT))
        entry.deregistered_height = HEIGHT
        self.assertEqual(0, registered_stake_floor(container, address, HEIGHT))
        entry.deregistered_height = 0
        entry.slashed = True
        self.assertEqual(0, registered_stake_floor(container, address, HEIGHT))


class TestStakeFloorOnUnstake(TestCase):
    def _state(self, registry, block_number, staked):
        container = Mock()
        container.block_number = block_number
        container.current_dev_config.stake_activation_height = 0
        container.validator_registry = registry
        container.delegation_book = qsc_pb2.DelegationBook()
        address_state = SimpleNamespace(staked_balance=staked,
                                        unbonding_balance=0, balance=0)
        container.addresses_state = {None: address_state}
        return container, address_state

    def _unstake(self, key, amount):
        tx = UnstakeTransaction.create(key.pk, amount, 0)
        return tx

    def _registry_for(self, key, **flags):
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = address_from_pk(key.pk)
        entry.key_id = 'v0'
        for name, value in flags.items():
            setattr(entry, name, value)
        return registry

    def test_registered_validator_cannot_unstake_below_the_bond(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        bond = pos.min_stake_at(HEIGHT)
        tx = self._unstake(key, 11)
        container, address_state = self._state(
            self._registry_for(key), HEIGHT, bond + 10)
        container.addresses_state = {tx.addr_from: address_state}
        self.assertFalse(tx._validate_extended(container))
        self.assertTrue(self._unstake(key, 10)._validate_extended(container))

    def test_unregistered_key_can_unstake_any_amount(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = self._unstake(key, 100)
        container, address_state = self._state(
            qsc_pb2.ValidatorRegistry(), HEIGHT, pos.min_stake_at(HEIGHT) + 100)
        container.addresses_state = {tx.addr_from: address_state}
        self.assertTrue(tx._validate_extended(container))

    def test_registered_validator_can_unstake_below_bond_before_the_fork(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        height = pos.REGISTRY_FIX_ACTIVATION_HEIGHT - 1
        bond = pos.min_stake_at(height)
        tx = self._unstake(key, bond)
        container, address_state = self._state(
            self._registry_for(key), height, bond)
        container.addresses_state = {tx.addr_from: address_state}
        self.assertTrue(tx._validate_extended(container))

    def test_deregistered_validator_can_unstake_any_amount(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        bond = pos.min_stake_at(HEIGHT)
        tx = self._unstake(key, bond)
        container, address_state = self._state(
            self._registry_for(key, deregistered_height=HEIGHT + 5), HEIGHT, bond)
        container.addresses_state = {tx.addr_from: address_state}
        self.assertTrue(tx._validate_extended(container))

    def test_attester_entry_can_unstake_any_amount(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        staked = pos.min_stake_at(HEIGHT) + 10
        tx = self._unstake(key, staked)
        container, address_state = self._state(
            self._registry_for(key, attester_only=True), HEIGHT, staked)
        container.addresses_state = {tx.addr_from: address_state}
        self.assertTrue(tx._validate_extended(container))

    def test_registered_validator_can_undelegate_below_bond_before_the_fork(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        validator = b'\x55' * 32
        height = pos.REGISTRY_FIX_ACTIVATION_HEIGHT - 1
        bond = pos.min_stake_at(height)
        tx = UndelegateTransaction.create(key.pk, validator, bond, 0)
        container, address_state = self._state(
            self._registry_for(key), height, bond)
        container.addresses_state = {tx.addr_from: address_state}
        entry = container.delegation_book.entries.add()
        entry.delegator = tx.addr_from
        entry.validator = validator
        entry.amount = bond
        self.assertTrue(tx._validate_extended(container))

    def test_registered_validator_cannot_undelegate_below_the_bond(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        validator = b'\x55' * 32
        bond = pos.min_stake_at(HEIGHT)
        tx = UndelegateTransaction.create(key.pk, validator, 11, 0)
        container, address_state = self._state(
            self._registry_for(key), HEIGHT, bond + 10)
        container.addresses_state = {tx.addr_from: address_state}
        entry = container.delegation_book.entries.add()
        entry.delegator = tx.addr_from
        entry.validator = validator
        entry.amount = 100
        self.assertFalse(tx._validate_extended(container))
        allowed = UndelegateTransaction.create(key.pk, validator, 10, 0)
        self.assertTrue(allowed._validate_extended(container))
