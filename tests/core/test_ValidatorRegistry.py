# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import pos
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.validator_registry import (add_entry, registry_from_records,
                                         registry_from_value, registry_value,
                                         to_validators)
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2


class TestValidatorRegistry(TestCase):
    def _key(self, key_id):
        return slhdsa.KeyPair.generate('ml_dsa_44')

    def test_registry_value_round_trip(self):
        reg = qsc_pb2.ValidatorRegistry()
        e = reg.entries.add(address=b'\x01' * 32, public_key=b'\x02',
                            algorithm='ml_dsa_44', key_id='v0')
        decoded = registry_from_value(registry_value(reg))
        self.assertEqual(1, len(decoded.entries))
        self.assertEqual(b'\x01' * 32, bytes(decoded.entries[0].address))
        self.assertEqual('v0', decoded.entries[0].key_id)

    def test_add_entry_deduplicates(self):
        reg = qsc_pb2.ValidatorRegistry()
        self.assertTrue(add_entry(reg, b'\x01' * 32, b'\x02', 'ml_dsa_44', 'v0'))
        self.assertFalse(add_entry(reg, b'\x01' * 32, b'\x02', 'ml_dsa_44', 'v0'))
        self.assertEqual(1, len(reg.entries))

    def test_registry_from_records_derives_address(self):
        key = self._key('v0')
        reg = registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                      'public_key': key.pk.hex()}])
        self.assertEqual(1, len(reg.entries))
        self.assertEqual(address_from_pk(key.pk), bytes(reg.entries[0].address))
        self.assertEqual(key.pk, bytes(reg.entries[0].public_key))

    def test_to_validators_sorts_by_address(self):
        a = self._key('a')
        b = self._key('b')
        reg = registry_from_records([
            {'key_id': 'b', 'algorithm': 'ml_dsa_44', 'public_key': b.pk.hex()},
            {'key_id': 'a', 'algorithm': 'ml_dsa_44', 'public_key': a.pk.hex()},
        ])
        cm = Mock()
        cm.get_staked_balance_at.return_value = 0
        validators = to_validators(reg, cm, 0)
        self.assertEqual(sorted(v.address for v in validators),
                         [v.address for v in validators])

    def test_proposer_for_uses_registry(self):
        keys = [self._key('v%d' % i) for i in range(3)]
        reg = registry_from_records([
            {'key_id': 'v%d' % i, 'algorithm': 'ml_dsa_44',
             'public_key': k.pk.hex()} for i, k in enumerate(keys)
        ])
        cm = Mock()
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE
        cm.get_validator_registry_at.return_value = reg

        # Stake-weighted selection is deterministic for a given parent.
        first = pos.proposer_for(cm, 1)
        second = pos.proposer_for(cm, 1)
        self.assertEqual(first.key_id, second.key_id)
        self.assertIn(first.key_id, {'v0', 'v1', 'v2'})

    def test_proposer_ignores_unbonded_validators(self):
        bonded = self._key('bonded')
        free = self._key('free')
        reg = registry_from_records([
            {'key_id': 'bonded', 'algorithm': 'ml_dsa_44',
             'public_key': bonded.pk.hex()},
            {'key_id': 'free', 'algorithm': 'ml_dsa_44',
             'public_key': free.pk.hex()},
        ])
        cm = Mock()
        # ``proposer_for`` reads the parent's committed state when a parent hash
        # is supplied, so the fork-aware lookups must be configured too.
        cm.get_block.return_value = None
        cm.get_validator_registry_at.return_value = reg
        cm.get_validator_registry_at_hash.return_value = reg
        cm.get_staked_balance_at.side_effect = (
            lambda height, address: 10 ** 13 if address == bonded.address else 0)
        cm.get_staked_balance_at_hash.side_effect = (
            lambda headerhash, address: 10 ** 13 if address == bonded.address else 0)

        selected = {pos.proposer_for(cm, height, b'\x01' * 32).key_id
                    for height in range(1, 64)}
        # Only the bonded validator is eligible for consensus.
        self.assertEqual({'bonded'}, selected)

    def test_register_validator_create_and_custom_validate(self):
        key = self._key('v0')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'v0', 0)
        self.assertEqual('v0', tx.key_id)
        self.assertEqual('ml_dsa_44', tx.algorithm)
        self.assertTrue(tx._validate_custom())

    def test_register_validator_apply_revert(self):
        key = self._key('v0')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'v0', 0)
        tx._data.nonce = 0
        tx.sign(key)

        registry = qsc_pb2.ValidatorRegistry()
        state_container = Mock()
        state_container.validator_registry = registry
        address_state = Mock()
        state_container.addresses_state = {tx.addr_from: address_state}
        paginated = Mock()
        state_container.paginated_tx_hash = paginated

        state = Mock()
        self.assertTrue(tx.apply(state, state_container))
        self.assertEqual(1, len(registry.entries))
        self.assertEqual(tx.addr_from, bytes(registry.entries[0].address))

        self.assertTrue(tx.revert(state, state_container))
        self.assertEqual(0, len(registry.entries))
