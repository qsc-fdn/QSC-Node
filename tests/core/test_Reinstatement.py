# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import pos
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.validator_registry import (find_by_address, mark_reinstated,
                                         mark_slashed, registry_from_records)
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2


class TestReinstatement(TestCase):
    def _key(self):
        return slhdsa.KeyPair.generate('ml_dsa_44')

    def _registry(self, key):
        return registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                       'public_key': key.pk.hex()}])

    def _state(self, key, block_number, slashed_height=0, slashed=True):
        registry = self._registry(key)
        entry = find_by_address(registry, address_from_pk(key.pk))
        entry.slashed = slashed
        entry.slashed_height = slashed_height
        container = Mock()
        container.block_number = block_number
        container.validator_registry = registry
        container.addresses_state = {address_from_pk(key.pk): Mock()}
        container.paginated_tx_hash = Mock()
        return container

    def _tx(self, key, prior=0):
        tx = ReinstateValidatorTransaction.create(key.pk, prior_slashed_height=prior)
        tx._data.nonce = 0
        tx.sign(key)
        return tx

    def test_legacy_slash_may_rejoin_from_the_activation_height(self):
        key = self._key()
        tx = self._tx(key)
        self.assertEqual('reinstate_validator', tx.type)
        self.assertTrue(tx._validate_custom())

        state = self._state(key, pos.REINSTATEMENT_ACTIVATION_HEIGHT - 1)
        self.assertFalse(tx._validate_extended(state))
        state = self._state(key, pos.REINSTATEMENT_ACTIVATION_HEIGHT)
        self.assertTrue(tx._validate_extended(state))

    def test_new_slash_waits_for_the_cooldown(self):
        key = self._key()
        slash_height = pos.REINSTATEMENT_ACTIVATION_HEIGHT + 10
        tx = self._tx(key, prior=slash_height)
        earliest = slash_height + pos.SLASH_REINSTATEMENT_DELAY_BLOCKS
        self.assertFalse(tx._validate_extended(self._state(key, earliest - 1,
                                                           slashed_height=slash_height)))
        self.assertTrue(tx._validate_extended(self._state(key, earliest,
                                                           slashed_height=slash_height)))

    def test_reinstate_apply_and_revert_keep_the_entry(self):
        key = self._key()
        slash_height = pos.REINSTATEMENT_ACTIVATION_HEIGHT + 10
        block_number = slash_height + pos.SLASH_REINSTATEMENT_DELAY_BLOCKS
        tx = self._tx(key, prior=slash_height)
        state = self._state(key, block_number, slashed_height=slash_height)

        self.assertTrue(tx.apply(Mock(), state))
        entry = find_by_address(state.validator_registry, tx.addr_from)
        self.assertFalse(entry.slashed)
        self.assertEqual(block_number, entry.slashed_height)

        self.assertTrue(tx.revert(Mock(), state))
        self.assertTrue(entry.slashed)
        self.assertEqual(slash_height, entry.slashed_height)

    def test_stale_prior_height_and_foreign_key_are_rejected(self):
        key = self._key()
        other = self._key()
        slash_height = pos.REINSTATEMENT_ACTIVATION_HEIGHT + 10
        state = self._state(key, slash_height + pos.SLASH_REINSTATEMENT_DELAY_BLOCKS,
                            slashed_height=slash_height)
        self.assertFalse(self._tx(key, prior=slash_height + 1)._validate_extended(state))

        foreign = ReinstateValidatorTransaction.create(other.pk, prior_slashed_height=slash_height)
        foreign._data.master_addr = address_from_pk(key.pk)
        self.assertFalse(foreign._validate_custom())

    def test_old_slash_evidence_is_rejected_after_reinstatement(self):
        key = self._key()
        staked = pos.MIN_STAKE
        reinstate_height = pos.REINSTATEMENT_ACTIVATION_HEIGHT + 50
        state = self._state(key, pos.REINSTATEMENT_ACTIVATION_HEIGHT + 100,
                            slashed_height=reinstate_height, slashed=False)
        state.current_dev_config = Mock(stake_activation_height=0)
        state.delegation_book = qsc_pb2.DelegationBook()
        account = Mock(staked_balance=staked, unbonding_balance=0, unbonding_height=0)
        state.addresses_state = {address_from_pk(key.pk): account}

        old = SlashTransaction.create(key.pk, 'ml_dsa_44', reinstate_height - 5,
                                      b'\x11' * 32, b'sig1', b'\x22' * 32, b'sig2',
                                      staked, 0, 0, 0)
        self.assertFalse(old._validate_extended(state))

        new = SlashTransaction.create(key.pk, 'ml_dsa_44', reinstate_height + 10,
                                      b'\x11' * 32, b'sig1', b'\x22' * 32, b'sig2',
                                      staked, 0, 0, 0)
        self.assertTrue(new._validate_extended(state))

    def test_mark_slashed_stores_height_only_when_given(self):
        key = self._key()
        registry = self._registry(key)
        address = address_from_pk(key.pk)
        self.assertTrue(mark_slashed(registry, address))
        self.assertEqual(0, find_by_address(registry, address).slashed_height)
        registry = self._registry(key)
        self.assertTrue(mark_slashed(registry, address, 1234))
        entry = find_by_address(registry, address)
        self.assertEqual(1234, entry.slashed_height)
        self.assertTrue(mark_reinstated(registry, address, 1300))
        self.assertFalse(entry.slashed)
        self.assertEqual(1300, entry.slashed_height)
