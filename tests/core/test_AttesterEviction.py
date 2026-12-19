# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import pos
from qsc.core.ChainManager import ChainManager
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.validator_registry import (entry_is_active, record_attester_slot,
                                         registry_from_records)
from qsc.crypto import slhdsa


class TestAttesterEvictionRule(TestCase):
    def test_window_is_35_epochs(self):
        self.assertEqual(35, pos.ATTESTER_EVICTION_WINDOW_BLOCKS // pos.EPOCH_LENGTH)
        self.assertEqual(0, pos.attester_eviction_window(
            pos.ATTESTER_EVICTION_WINDOW_BLOCKS - 1))
        self.assertEqual(1, pos.attester_eviction_window(
            pos.ATTESTER_EVICTION_WINDOW_BLOCKS))

    def test_short_outage_is_safe(self):
        self.assertFalse(pos.attester_is_evictable(0, 0))
        self.assertFalse(pos.attester_is_evictable(0, 9))
        self.assertFalse(pos.attester_is_evictable(500, 50))
        self.assertFalse(pos.attester_is_evictable(10_000, 10))

    def test_key_that_misses_nearly_every_slot_is_evictable(self):
        self.assertTrue(pos.attester_is_evictable(0, 10))
        self.assertTrue(pos.attester_is_evictable(9, 91))
        self.assertTrue(pos.attester_is_evictable(0, 10_080))
        self.assertFalse(pos.attester_is_evictable(11, 89))


class TestRecordAttesterSlot(TestCase):
    def _entry(self, key_id='a1'):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': key_id,
                                           'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        entry = registry.entries[0]
        entry.attester_only = True
        return entry

    def test_signed_and_missed_are_counted_in_a_window(self):
        entry = self._entry()
        height = pos.EVICTION_ACTIVATION_HEIGHT
        self.assertFalse(record_attester_slot(entry, True, height))
        self.assertFalse(record_attester_slot(entry, False, height + 1))
        self.assertEqual(1, entry.attester_signed)
        self.assertEqual(1, entry.attester_missed)
        self.assertEqual(0, entry.deregistered_height)

    def test_a_bad_window_evicts_at_the_rollover(self):
        entry = self._entry()
        last = pos.ATTESTER_EVICTION_WINDOW_BLOCKS - 1
        for _ in range(pos.ATTESTER_EVICTION_MIN_SLOTS):
            record_attester_slot(entry, False, last)
        self.assertEqual(pos.ATTESTER_EVICTION_MIN_SLOTS, entry.attester_missed)
        # Judged only when the window closes, so the key is still active now.
        self.assertTrue(entry_is_active(entry, last))
        boundary = pos.ATTESTER_EVICTION_WINDOW_BLOCKS
        self.assertTrue(record_attester_slot(entry, False, boundary))
        self.assertEqual(boundary, entry.deregistered_height)
        self.assertFalse(entry_is_active(entry, boundary))

    def test_a_good_window_starts_a_new_one_clean(self):
        entry = self._entry()
        last = pos.ATTESTER_EVICTION_WINDOW_BLOCKS - 1
        for _ in range(20):
            record_attester_slot(entry, True, last)
        boundary = pos.ATTESTER_EVICTION_WINDOW_BLOCKS
        self.assertFalse(record_attester_slot(entry, True, boundary))
        self.assertEqual(0, entry.deregistered_height)
        self.assertEqual(1, entry.attester_signed)
        self.assertEqual(0, entry.attester_missed)


class _Account(object):
    def __init__(self, staked, unbonding=0):
        self.staked_balance = staked
        self.unbonding_balance = unbonding

    def update_staked_balance(self, value, subtract=False):
        self.staked_balance += -value if subtract else value

    def update_unbonding_balance(self, value, subtract=False):
        self.unbonding_balance += -value if subtract else value


class TestBondEviction(TestCase):
    def _charge(self, height, staked, burned_staked):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0',
                                           'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        account = _Account(staked)
        container = Mock()
        container.block_number = height
        container.validator_registry = registry
        container.addresses_state = {key.address: account}
        container.paginated_tx_hash = Mock()
        container.total_supply_delta = 0
        tx = PenalizeLivenessTransaction.create(key.pk, key.address, 1,
                                               burned_staked, 0, 0, 0)
        return tx, container, registry.entries[0]

    def _apply(self, tx, container):
        with patch.object(PenalizeLivenessTransaction,
                          '_apply_state_changes_for_PK', return_value=True):
            return tx.apply(None, container)

    def test_charge_that_burns_the_bond_deregisters_the_key(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT
        tx, container, entry = self._charge(height, pos.MIN_STAKE, pos.MIN_STAKE)
        self.assertTrue(self._apply(tx, container))
        self.assertEqual(height, entry.deregistered_height)
        self.assertFalse(entry_is_active(entry, height))

    def test_charge_that_leaves_the_bond_keeps_the_key(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT
        tx, container, entry = self._charge(height,
                                            pos.MIN_STAKE + pos.LIVENESS_PENALTY_PER_MISS,
                                            pos.LIVENESS_PENALTY_PER_MISS)
        self.assertTrue(self._apply(tx, container))
        self.assertEqual(0, entry.deregistered_height)

    def test_eviction_needs_the_activation_height(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT - 1
        tx, container, entry = self._charge(height, pos.MIN_STAKE, pos.MIN_STAKE)
        self.assertTrue(self._apply(tx, container))
        self.assertEqual(0, entry.deregistered_height)

    def test_a_voluntary_unstake_is_not_an_eviction(self):
        """A validator already below the eviction floor is not re-evicted."""
        height = pos.EVICTION_ACTIVATION_HEIGHT
        eviction_floor = pos.min_stake_at(height) // 2
        staked = eviction_floor - pos.LIVENESS_PENALTY_PER_MISS
        tx, container, entry = self._charge(height, staked,
                                            pos.LIVENESS_PENALTY_PER_MISS)
        self.assertTrue(self._apply(tx, container))
        self.assertEqual(0, entry.deregistered_height)

    def test_gradual_burn_at_the_new_floor_evicts_below_half(self):
        height = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        floor = pos.min_stake_at(height)
        cost = pos.liveness_penalty(1, floor, height=height)
        self.assertEqual(floor // 10, cost)
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0',
                                           'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        account = _Account(floor)
        container = Mock()
        container.block_number = height
        container.validator_registry = registry
        container.addresses_state = {key.address: account}
        container.paginated_tx_hash = Mock()
        container.total_supply_delta = 0
        entry = registry.entries[0]
        for _ in range(5):
            tx = PenalizeLivenessTransaction.create(key.pk, key.address, 1,
                                                   cost, 0, 0, 0)
            self.assertTrue(self._apply(tx, container))
        self.assertEqual(floor // 2, account.staked_balance)
        self.assertEqual(0, entry.deregistered_height)
        tx = PenalizeLivenessTransaction.create(key.pk, key.address, 1,
                                               cost, 0, 0, 0)
        self.assertTrue(self._apply(tx, container))
        self.assertLess(account.staked_balance, floor // 2)
        self.assertEqual(height, entry.deregistered_height)

    def test_revert_clears_the_eviction(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT
        tx, container, entry = self._charge(height, pos.MIN_STAKE, pos.MIN_STAKE)
        self.assertTrue(self._apply(tx, container))
        self.assertEqual(height, entry.deregistered_height)
        with patch.object(PenalizeLivenessTransaction,
                          '_revert_state_changes_for_PK', return_value=True):
            self.assertTrue(tx.revert(None, container))
        self.assertEqual(0, entry.deregistered_height)


class TestCountAttesterLiveness(TestCase):
    def _fixture(self, height):
        key_a = slhdsa.KeyPair.generate('ml_dsa_44')
        key_b = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([
            {'key_id': 'a1', 'algorithm': 'ml_dsa_44', 'public_key': key_a.pk.hex()},
            {'key_id': 'a2', 'algorithm': 'ml_dsa_44', 'public_key': key_b.pk.hex()},
        ])
        for entry in registry.entries:
            entry.attester_only = True
        block = Mock()
        block.block_number = height
        block.prev_headerhash = b'\x11' * 32
        block.pos_certificate = b'cert'
        parent = Mock()
        parent.block_number = height - 1
        parent.prev_headerhash = b'\x22' * 32
        chain = Mock()
        chain.get_block = lambda headerhash: parent
        chain.attester_committee = lambda *args: {'a1', 'a2'}
        container = Mock()
        container.validator_registry = registry
        return chain, block, container, registry

    def test_a_drawn_key_that_signed_and_one_that_did_not(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT
        chain, block, container, registry = self._fixture(height)
        with patch('qsc.core.finality.decode_certificate',
                   return_value={'attesters': [{'key_id': 'a1'}]}):
            evicted = ChainManager.count_attester_liveness(chain, block, container)
        self.assertEqual([], evicted)
        by_key = {entry.key_id: entry for entry in registry.entries}
        self.assertEqual(1, by_key['a1'].attester_signed)
        self.assertEqual(1, by_key['a2'].attester_missed)

    def test_a_key_that_missed_a_whole_window_is_evicted(self):
        height = pos.ATTESTER_EVICTION_WINDOW_BLOCKS
        chain, block, container, registry = self._fixture(height)
        for entry in registry.entries:
            entry.attester_missed = pos.ATTESTER_EVICTION_MIN_SLOTS
        with patch('qsc.core.finality.decode_certificate',
                   return_value={'attesters': []}):
            evicted = ChainManager.count_attester_liveness(chain, block, container)
        self.assertEqual(['a1', 'a2'], sorted(evicted))
        self.assertEqual(height, registry.entries[0].deregistered_height)

    def test_nothing_happens_before_the_activation_height(self):
        height = pos.EVICTION_ACTIVATION_HEIGHT - 1
        chain, block, container, registry = self._fixture(height)
        container.validator_registry.entries[0].attester_missed = 10_000
        with patch('qsc.core.finality.decode_certificate',
                   return_value={'attesters': []}):
            evicted = ChainManager.count_attester_liveness(chain, block, container)
        self.assertEqual([], evicted)
        self.assertEqual(0, registry.entries[0].deregistered_height)
