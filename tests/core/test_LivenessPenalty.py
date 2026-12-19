# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import pos
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.validator_registry import (last_penalized_height, mark_penalized,
                                         registry_from_records)
from qsc.crypto import slhdsa


class TestLivenessPenaltyMath(TestCase):
    def test_penalty_is_one_percent_of_the_minimum_bond_per_miss(self):
        self.assertEqual(pos.MIN_STAKE // 10, pos.LIVENESS_PENALTY_PER_MISS)
        self.assertEqual(3 * pos.LIVENESS_PENALTY_PER_MISS,
                         pos.liveness_penalty(3, 10 ** 18))

    def test_penalty_is_capped_by_what_the_account_holds(self):
        self.assertEqual(500, pos.liveness_penalty(10, 500))
        self.assertEqual(0, pos.liveness_penalty(10, 0))
        self.assertEqual(0, pos.liveness_penalty(0, 10 ** 18))

    def test_one_window_of_downtime_can_cost_a_whole_bond(self):
        window_cost = pos.liveness_penalty(pos.LIVENESS_WINDOW_BLOCKS, 10 ** 18)
        self.assertGreaterEqual(window_cost, pos.MIN_STAKE)

    def test_registry_marker_round_trip(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        self.assertEqual(0, last_penalized_height(registry, key.address))
        self.assertTrue(mark_penalized(registry, key.address, 500))
        self.assertEqual(500, last_penalized_height(registry, key.address))


class TestPenalizeLivenessTransaction(TestCase):
    def _pair(self, key_id='v0'):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': key_id, 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        return key, registry

    def _container(self, missed, staked, unbonding=0, block_number=90_000,
                   previous=0):
        key, registry = self._pair()
        mark_penalized(registry, key.address, previous)
        address_state = Mock()
        address_state.staked_balance = staked
        address_state.unbonding_balance = unbonding
        container = Mock()
        container.block_number = block_number
        container.validator_registry = registry
        container.parent_headerhash = b'\x11' * 32
        container.liveness_lookup = lambda _address: missed
        container.addresses_state = {key.address: address_state}
        container.paginated_tx_hash = Mock()
        container.total_supply_delta = 0
        return key, container, address_state

    def _tx(self, reporter, offender, missed, staked, unbonding=0, previous=0,
            block_number=90_000):
        burned = pos.liveness_penalty(missed, staked + unbonding,
                                      height=block_number)
        return PenalizeLivenessTransaction.create(
            reporter.pk, offender, missed,
            min(staked, burned), burned - min(staked, burned), previous, 0)

    def test_custom_rejects_fee_and_empty_claims(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, _ = self._pair()
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        self.assertTrue(tx._validate_custom())

        tx._data.fee = 1
        self.assertFalse(tx._validate_custom())
        tx._data.fee = 0
        tx._data.penalize_liveness.missed = 0
        self.assertFalse(tx._validate_custom())
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        tx._data.penalize_liveness.burned_staked = 0
        tx._data.penalize_liveness.burned_unbonding = 0
        self.assertFalse(tx._validate_custom())

    def test_rejects_before_activation_and_for_unregistered_validators(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, _ = self._container(missed=2, staked=10 ** 15)
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        container.block_number = pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT - 1
        self.assertFalse(tx._validate_extended(container))

        container.block_number = 90_000
        self.assertTrue(tx._validate_extended(container))
        container.validator_registry = Mock(entries=[])
        self.assertFalse(tx._validate_extended(container))

    def test_rejects_a_slashed_or_exited_validator(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, _ = self._container(missed=2, staked=10 ** 15)
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        container.validator_registry.entries[0].slashed = True
        self.assertFalse(tx._validate_extended(container))
        container.validator_registry.entries[0].slashed = False
        container.validator_registry.entries[0].deregistered_height = 89_000
        self.assertFalse(tx._validate_extended(container))

    def test_rejects_a_claim_the_chain_does_not_support(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, _ = self._container(missed=1, staked=10 ** 15)
        tx = self._tx(reporter, key.address, 3, 10 ** 15)
        self.assertFalse(tx._validate_extended(container))

    def test_rejects_a_charge_that_does_not_match_the_rule(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, _ = self._container(missed=2, staked=10 ** 15)
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        tx._data.penalize_liveness.burned_staked -= 1
        self.assertFalse(tx._validate_extended(container))

    def test_rejects_a_stale_cooldown_marker(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, _ = self._container(missed=2, staked=10 ** 15, previous=0)
        tx = self._tx(reporter, key.address, 2, 10 ** 15, previous=1234)
        self.assertFalse(tx._validate_extended(container))

    def test_rejects_a_second_charge_inside_the_window(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        previous = 90_000 - int(pos.LIVENESS_PENALTY_INTERVAL_BLOCKS) + 1
        key, container, _ = self._container(missed=2, staked=10 ** 15,
                                            previous=previous)
        tx = self._tx(reporter, key.address, 2, 10 ** 15, previous=previous)
        self.assertFalse(tx._validate_extended(container))

        # One full window later the same validator may be charged again.
        allowed = 90_000 - 1 - int(pos.LIVENESS_PENALTY_INTERVAL_BLOCKS)
        key, container, _ = self._container(missed=2, staked=10 ** 15,
                                            previous=allowed)
        tx = self._tx(reporter, key.address, 2, 10 ** 15, previous=allowed,
                      block_number=90_000)
        self.assertTrue(tx._validate_extended(container))

    def test_charge_spills_into_a_pending_unbonding_balance(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        missed = 40
        cost = pos.liveness_penalty(missed, 10 ** 18, height=90_000)
        # Hold a quarter of what is owed, so the rest has to spill into
        # unbonding rather than being capped by the staked balance.
        staked = cost // 4
        key, container, _ = self._container(missed=missed, staked=staked,
                                            unbonding=10 ** 15)
        tx = self._tx(reporter, key.address, missed, staked, unbonding=10 ** 15,
                      block_number=90_000)
        self.assertEqual(staked, tx.burned_staked)
        self.assertEqual(cost - staked, tx.burned_unbonding)
        self.assertTrue(tx._validate_extended(container))

    def test_apply_and_revert(self):
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        key, container, address_state = self._container(missed=2, staked=10 ** 15)
        tx = self._tx(reporter, key.address, 2, 10 ** 15)
        tx._data.nonce = 0
        tx.sign(reporter)
        container.addresses_state[tx.addr_from] = Mock()

        burned = tx.burned
        self.assertTrue(tx.apply(Mock(), container))
        address_state.update_staked_balance.assert_called_with(tx.burned_staked,
                                                               subtract=True)
        self.assertEqual(container.block_number - 1,
                         last_penalized_height(container.validator_registry, key.address))
        self.assertEqual(-burned, container.total_supply_delta)

        self.assertTrue(tx.revert(Mock(), container))
        address_state.update_staked_balance.assert_called_with(tx.burned_staked)
        self.assertEqual(0, last_penalized_height(container.validator_registry, key.address))
        self.assertEqual(0, container.total_supply_delta)
