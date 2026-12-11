# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import pos
from qsc.core.txs.DeregisterValidatorTransaction import DeregisterValidatorTransaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.validator_registry import (add_entry, count_free_attesters,
                                         deregistered_height, find_by_address,
                                         registry_from_records, registry_from_value,
                                         registry_value, to_validators)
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
        cm.get_delegation_book_at.return_value = qsc_pb2.DelegationBook()

        # Stake-weighted selection is deterministic for a given parent.
        first = pos.proposer_for(cm, 1)
        second = pos.proposer_for(cm, 1)
        self.assertEqual(first.key_id, second.key_id)
        self.assertIn(first.key_id, {'v0', 'v1', 'v2'})

    @patch.object(pos, 'HARDENING_ACTIVATION_HEIGHT', 3_600)
    def test_proposer_ignores_unbonded_validators(self):
        """Only bonded validators are eligible, at any height.

        The boundary is pinned above these heights so the committed epoch seed
        stays out of the way: this test is about bond weight, not the seed.
        """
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
        cm.get_delegation_book_at.return_value = qsc_pb2.DelegationBook()
        cm.get_delegation_book_at_hash.return_value = qsc_pb2.DelegationBook()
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

    def _registration_state(self, tx, block_number=10):
        """State a registration is validated against, with a zero-balance sender."""
        state_container = Mock()
        state_container.block_number = block_number
        state_container.current_dev_config.stake_activation_height = 0
        state_container.policy_record = None
        state_container.validator_registry = qsc_pb2.ValidatorRegistry()
        address_state = Mock(balance=0, staked_balance=0)
        state_container.addresses_state = {tx.addr_from: address_state}
        state_container.paginated_tx_hash = Mock()
        return state_container, address_state

    def _attester_state(self, tx, voucher, registry=None, stake=None, balance=0):
        """Registration state with a bonded voucher and the sender's balance."""
        if registry is None:
            registry = qsc_pb2.ValidatorRegistry()
            add_entry(registry, address_from_pk(voucher.pk), voucher.pk,
                      'ml_dsa_44', 'v0')
        if stake is None:
            stake = int(pos.MIN_STAKE)
        state_container, address_state = self._registration_state(tx)
        state_container.validator_registry = registry
        state_container.addresses_state[address_from_pk(voucher.pk)] = Mock(staked_balance=stake)
        address_state.balance = balance
        return state_container, address_state

    def _attester_tx(self, key, key_id='att', voucher='v0'):
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', key_id, 0,
                                                attester_only=True,
                                                voucher_key_id=voucher)
        tx._data.nonce = 0
        tx.sign(key)
        return tx

    def test_attester_registers_with_zero_balance(self):
        """The first attester of a voucher joins with no coin and posts nothing."""
        voucher = self._key('v0')
        key = self._key('att')
        tx = self._attester_tx(key)
        self.assertTrue(tx.attester_only)
        self.assertEqual('v0', tx.voucher_key_id)
        self.assertTrue(tx._validate_custom())

        state_container, address_state = self._attester_state(tx, voucher)
        self.assertTrue(tx._validate_extended(state_container))

        state = Mock()
        self.assertTrue(tx.apply(state, state_container))
        entry = find_by_address(state_container.validator_registry, tx.addr_from)
        self.assertEqual(tx.addr_from, bytes(entry.address))
        self.assertTrue(entry.attester_only)
        self.assertEqual('v0', entry.voucher_key_id)
        # No bond was posted, the coin was never moved, and no deposit is held.
        self.assertEqual(0, int(entry.deposit))
        address_state.update_balance.assert_not_called()
        address_state.update_staked_balance.assert_not_called()

    def test_attester_needs_a_voucher(self):
        key = self._key('att')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'att', 0,
                                                attester_only=True)
        tx._data.nonce = 0
        tx.sign(key)
        state_container, _ = self._registration_state(tx)
        self.assertFalse(tx._validate_extended(state_container))

    def test_voucher_must_be_registered_and_bonded(self):
        voucher = self._key('v0')
        tx = self._attester_tx(self._key('att'))

        # Unknown key_id.
        state_container, _ = self._attester_state(tx, voucher, registry=qsc_pb2.ValidatorRegistry())
        self.assertFalse(tx._validate_extended(state_container))

        # Registered but below the bond.
        state_container, _ = self._attester_state(tx, voucher,
                                                  stake=int(pos.MIN_STAKE) - 1)
        self.assertFalse(tx._validate_extended(state_container))

        # A voucher that has left cannot back anyone.
        registry = qsc_pb2.ValidatorRegistry()
        add_entry(registry, address_from_pk(voucher.pk), voucher.pk, 'ml_dsa_44', 'v0')
        registry.entries[0].deregistered_height = 5
        state_container, _ = self._attester_state(tx, voucher, registry=registry)
        self.assertFalse(tx._validate_extended(state_container))

        # Bonded and active: accepted.
        state_container, _ = self._attester_state(tx, voucher)
        self.assertTrue(tx._validate_extended(state_container))

    def test_a_voucher_backs_at_most_two_attesters(self):
        voucher = self._key('v0')
        registry = qsc_pb2.ValidatorRegistry()
        add_entry(registry, address_from_pk(voucher.pk), voucher.pk, 'ml_dsa_44', 'v0')
        for index in range(pos.MAX_ATTESTERS_PER_VOUCHER):
            key = self._key('a%d' % index)
            add_entry(registry, address_from_pk(key.pk), key.pk, 'ml_dsa_44',
                      'a%d' % index, True, b'', 'v0', 0)

        late = self._attester_tx(self._key('late'), 'late')
        state_container, _ = self._attester_state(tx=late, voucher=voucher,
                                                  registry=registry,
                                                  balance=int(pos.ATTESTER_DEPOSIT))
        self.assertFalse(late._validate_extended(state_container))

        # One exit frees the slot: the voucher can back the next key.
        registry.entries[1].deregistered_height = 9
        self.assertTrue(late._validate_extended(state_container))

    def test_the_second_attester_of_a_voucher_pays_a_deposit(self):
        voucher = self._key('v0')
        first = self._key('a0')
        registry = qsc_pb2.ValidatorRegistry()
        add_entry(registry, address_from_pk(voucher.pk), voucher.pk, 'ml_dsa_44', 'v0')
        add_entry(registry, address_from_pk(first.pk), first.pk, 'ml_dsa_44',
                  'a0', True, b'', 'v0', 0)

        key = self._key('att')
        tx = self._attester_tx(key)
        state_container, address_state = self._attester_state(
            tx=tx, voucher=voucher, registry=registry, balance=0)
        self.assertEqual(int(pos.ATTESTER_DEPOSIT), pos.attester_deposit(1))
        self.assertFalse(tx._validate_extended(state_container))

        address_state.balance = int(pos.ATTESTER_DEPOSIT)
        self.assertTrue(tx._validate_extended(state_container))
        self.assertTrue(tx.apply(Mock(), state_container))
        entry = find_by_address(state_container.validator_registry, tx.addr_from)
        self.assertEqual(int(pos.ATTESTER_DEPOSIT), int(entry.deposit))
        address_state.update_balance.assert_called_with(
            state_container, int(pos.ATTESTER_DEPOSIT), subtract=True)

    def test_an_exit_returns_the_attester_deposit(self):
        key = self._key('att')
        registry = qsc_pb2.ValidatorRegistry()
        add_entry(registry, address_from_pk(key.pk), key.pk, 'ml_dsa_44', 'att',
                  True, b'\x01\x02\x03\x04', 'v0', int(pos.ATTESTER_DEPOSIT))
        tx = DeregisterValidatorTransaction.create(key.pk, 0)
        tx._data.nonce = 0
        tx.sign(key)
        state_container = Mock()
        state_container.block_number = 10
        state_container.validator_registry = registry
        address_state = Mock()
        state_container.addresses_state = {tx.addr_from: address_state}
        state_container.paginated_tx_hash = Mock()

        self.assertTrue(tx.apply(Mock(), state_container))
        address_state.update_balance.assert_called_with(
            state_container, int(pos.ATTESTER_DEPOSIT))
        entry = find_by_address(registry, tx.addr_from)
        self.assertTrue(entry.deposit_refunded)

        self.assertTrue(tx.revert(Mock(), state_container))
        address_state.update_balance.assert_called_with(
            state_container, int(pos.ATTESTER_DEPOSIT), subtract=True)
        self.assertFalse(entry.deposit_refunded)

    def test_zero_balance_cannot_register_without_the_attester_flag(self):
        key = self._key('v0')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'v0', 0)
        tx._data.nonce = 0
        tx.sign(key)
        state_container, _ = self._registration_state(tx)
        self.assertFalse(tx._validate_extended(state_container))

    def test_attester_tier_is_capped(self):
        registry = qsc_pb2.ValidatorRegistry()
        for index in range(pos.MAX_FREE_ATTESTERS):
            add_entry(registry, bytes([index]) * 32, b'\x02', 'ml_dsa_44',
                      'free%d' % index, attester_only=True)
        key = self._key('late')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'late', 0,
                                                attester_only=True)
        tx._data.nonce = 0
        tx.sign(key)
        state_container, _ = self._registration_state(tx)
        state_container.validator_registry = registry
        self.assertFalse(tx._validate_extended(state_container))

    def test_attester_flag_is_signed(self):
        key = self._key('att')
        plain = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'att', 0)
        attester = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'att', 0,
                                                      attester_only=True)
        self.assertNotEqual(plain.get_data_bytes(), attester.get_data_bytes())

    def _ip_registry(self, key, key_id='v0', ip=b'\x22\x29\x07\x1d',
                     attester_only=False):
        registry = qsc_pb2.ValidatorRegistry()
        self.assertTrue(add_entry(registry, address_from_pk(key.pk), key.pk,
                                  'ml_dsa_44', key_id, attester_only, ip))
        return registry

    def _ip_tx(self, key, key_id='v1', ip=b'\x22\x29\x07\x1d', attester_only=False):
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', key_id, 0,
                                                attester_only=attester_only, ip=ip)
        tx._data.nonce = 0
        tx.sign(key)
        return tx

    def test_registration_records_its_ip(self):
        key = self._key('v0')
        tx = self._ip_tx(key, 'v0')
        state_container, _ = self._registration_state(tx)
        state_container.addresses_state[tx.addr_from] = Mock()
        self.assertTrue(tx.apply(Mock(), state_container))
        self.assertEqual(b'\x22\x29\x07\x1d',
                         bytes(state_container.validator_registry.entries[0].ip))

    def test_one_ip_backs_one_node(self):
        """A second key on the same IP is rejected, at either tier."""
        registry = self._ip_registry(self._key('v0'), 'v0')
        tx = self._ip_tx(self._key('v1'))
        state_container, _ = self._registration_state(tx)
        # Funded, so the only reason left to reject is the address.
        state_container.addresses_state[tx.addr_from] = Mock(balance=int(pos.REGISTRATION_BOND))
        state_container.validator_registry = registry
        self.assertFalse(tx._validate_extended(state_container))

        # The attester tier shares the same address space: a host that already
        # runs a validator cannot add free attester keys beside it.
        attester = self._ip_tx(self._key('att'), 'att', attester_only=True)
        state_container, _ = self._registration_state(attester)
        state_container.validator_registry = registry
        self.assertFalse(attester._validate_extended(state_container))

        # And a registered attester blocks a second node on its host.
        attester_registry = self._ip_registry(self._key('att'), 'att',
                                              attester_only=True)
        bonded = self._ip_tx(self._key('v2'), 'v2')
        state_container, _ = self._registration_state(bonded)
        state_container.addresses_state[bonded.addr_from] = Mock(balance=int(pos.REGISTRATION_BOND))
        state_container.validator_registry = attester_registry
        self.assertFalse(bonded._validate_extended(state_container))

    def test_a_free_ip_still_registers(self):
        registry = self._ip_registry(self._key('v0'), 'v0')
        tx = self._ip_tx(self._key('v1'), ip=b'\x22\x29\x07\x1e')
        state_container, _ = self._registration_state(tx)
        state_container.addresses_state[tx.addr_from] = Mock(balance=int(pos.REGISTRATION_BOND))
        state_container.validator_registry = registry
        self.assertTrue(tx._validate_extended(state_container))

    def test_a_voluntary_exit_returns_the_ip(self):
        registry = self._ip_registry(self._key('v0'), 'v0')
        registry.entries[0].deregistered_height = 5
        tx = self._ip_tx(self._key('v1'))
        state_container, _ = self._registration_state(tx)
        state_container.addresses_state[tx.addr_from] = Mock(balance=int(pos.REGISTRATION_BOND))
        state_container.validator_registry = registry
        self.assertTrue(tx._validate_extended(state_container))

    def test_an_empty_ip_claims_nothing(self):
        registry = self._ip_registry(self._key('v0'), 'v0')
        tx = self._ip_tx(self._key('v1'), ip=b'')
        state_container, _ = self._registration_state(tx)
        state_container.addresses_state[tx.addr_from] = Mock(balance=int(pos.REGISTRATION_BOND))
        state_container.validator_registry = registry
        self.assertTrue(tx._validate_extended(state_container))
        self.assertEqual(b'', tx.ip)

    def test_ip_length_is_checked(self):
        tx = self._ip_tx(self._key('v0'), 'v0')
        tx._data.register_validator.ip = b'\x01\x02'
        self.assertFalse(tx._validate_custom())
        tx._data.register_validator.ip = b'\x01' * 16
        self.assertTrue(tx._validate_custom())

    def test_ip_is_signed(self):
        key = self._key('v0')
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'v0', 0,
                                                ip=b'\x01\x02\x03\x04')
        tx._data.nonce = 0
        tx.sign(key)
        signed = tx.get_data_bytes()
        tx._data.register_validator.ip = b'\x01\x02\x03\x05'
        self.assertNotEqual(signed, tx.get_data_bytes())
        self.assertFalse(tx.validate(verify_signature=True))

    def test_attester_slice_is_split_equally(self):
        bonded, attester_slice = pos.attester_only_split(10_000)
        self.assertEqual(10_000 - 10_000 * pos.ATTESTER_ONLY_SHARE_BPS // 10000, bonded)
        self.assertEqual(10_000 * pos.ATTESTER_ONLY_SHARE_BPS // 10000, attester_slice)
        addresses = [bytes([3]) * 32, bytes([1]) * 32, bytes([2]) * 32]
        shares = pos.attester_only_distribution(addresses, 10)
        self.assertEqual([bytes([1]) * 32, bytes([2]) * 32, bytes([3]) * 32],
                         [entry[0] for entry in shares])
        # Equal shares, none spendable yet: the pay accrues in the pending pool.
        self.assertEqual({(3, 0, 0)}, {(entry[1], entry[2], entry[3]) for entry in shares})
        # A duplicate address is paid once, and an address already paid by the
        # bonded split is skipped.
        self.assertEqual(1, len(pos.attester_only_distribution(
            [bytes([1]) * 32, bytes([1]) * 32], 10)))
        self.assertEqual([], pos.attester_only_distribution(
            [bytes([1]) * 32], 10, seen=[bytes([1]) * 32]))

    def test_attester_share_auto_stakes_at_the_bond(self):
        address = bytes([1]) * 32
        # Below the bond the pool keeps growing and nothing is paid or staked.
        below = pos.attester_only_distribution(
            [address], 10, pending_lookup=lambda _address: pos.MIN_STAKE - 11)
        self.assertEqual([(address, 10, 0, 0)], below)
        # The block whose share reaches the bond stakes the whole pool, so the
        # key's stake meets the bond and it becomes a proposer.
        promote = pos.attester_only_distribution(
            [address], 10, pending_lookup=lambda _address: pos.MIN_STAKE - 10)
        self.assertEqual([(address, 10, 0, pos.MIN_STAKE)], promote)

    def test_an_attester_joins_the_proposer_set_at_the_bond(self):
        key = self._key('att')
        reg = qsc_pb2.ValidatorRegistry()
        add_entry(reg, address_from_pk(key.pk), key.pk, 'ml_dsa_44', 'att',
                  attester_only=True)
        cm = Mock()
        # Below the bond the key is an attester only: no proposal slot.
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE - 1
        self.assertEqual([], [v.key_id for v in
                              to_validators(reg, cm, 10, min_stake=pos.MIN_STAKE)])
        # The auto-stake brings the stake to the bond, so the role follows it.
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE
        self.assertEqual(['att'], [v.key_id for v in
                                   to_validators(reg, cm, 10, min_stake=pos.MIN_STAKE)])

    def test_a_promoted_attester_frees_its_free_slot(self):
        registry = qsc_pb2.ValidatorRegistry()
        first, second = bytes([1]) * 32, bytes([2]) * 32
        add_entry(registry, first, b'pk1', 'ml_dsa_44', 'a1', attester_only=True)
        add_entry(registry, second, b'pk2', 'ml_dsa_44', 'a2', attester_only=True)
        stakes = {first: pos.MIN_STAKE, second: 0}
        lookup = lambda address: stakes.get(bytes(address), 0)  # noqa: E731
        # Without a lookup every flagged entry counts; with one, the promoted
        # key no longer holds a free slot.
        self.assertEqual(2, count_free_attesters(registry))
        self.assertEqual(1, count_free_attesters(registry, staked_lookup=lookup,
                                                min_stake=pos.MIN_STAKE))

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

    def _registered(self, key, key_id='v0'):
        registry = registry_from_records([{'key_id': key_id, 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        return registry

    def _exit_tx(self, key, block_number):
        tx = DeregisterValidatorTransaction.create(key.pk, 0)
        tx._data.nonce = 0
        tx.sign(key)
        state_container = Mock()
        state_container.block_number = block_number
        state_container.validator_registry = self._registered(key)
        state_container.addresses_state = {tx.addr_from: Mock()}
        state_container.paginated_tx_hash = Mock()
        return tx, state_container

    def test_deregister_validator_create_and_custom_validate(self):
        key = self._key('v0')
        tx = DeregisterValidatorTransaction.create(key.pk, 0)
        self.assertEqual('deregister_validator', tx.type)
        self.assertTrue(tx._validate_custom())

    def test_deregister_rejects_fee_and_foreign_key(self):
        key = self._key('v0')
        other = self._key('v1')
        tx = DeregisterValidatorTransaction.create(key.pk, 0)
        tx._data.fee = 1
        self.assertFalse(tx._validate_custom())
        tx._data.fee = 0
        tx._data.master_addr = address_from_pk(other.pk)
        self.assertFalse(tx._validate_custom())

    def test_deregister_apply_sets_tombstone_and_revert_clears_it(self):
        key = self._key('v0')
        tx, state_container = self._exit_tx(key, block_number=25_000)

        self.assertTrue(tx._validate_extended(state_container))
        self.assertTrue(tx.apply(Mock(), state_container))
        self.assertEqual(25_000 + pos.EXIT_DELAY_BLOCKS,
                         deregistered_height(state_container.validator_registry,
                                             tx.addr_from))
        # The entry stays committed: the key must not be registrable again.
        self.assertIsNotNone(find_by_address(state_container.validator_registry,
                                             tx.addr_from))

        self.assertTrue(tx.revert(Mock(), state_container))
        self.assertEqual(0, deregistered_height(state_container.validator_registry,
                                                tx.addr_from))

    def test_deregister_requires_a_registered_validator(self):
        key = self._key('v0')
        # The exit rule applies from genesis now, so the rejection that remains
        # is an unregistered key, at any height.
        tx, state_container = self._exit_tx(key, block_number=10)
        state_container.validator_registry = qsc_pb2.ValidatorRegistry()
        self.assertFalse(tx._validate_extended(state_container))

        tx, state_container = self._exit_tx(key, block_number=10)
        self.assertTrue(tx._validate_extended(state_container))

    def test_deregister_rejects_a_second_exit(self):
        key = self._key('v0')
        tx, state_container = self._exit_tx(key, block_number=25_000)
        self.assertTrue(tx.apply(Mock(), state_container))
        self.assertFalse(tx._validate_extended(state_container))

    def test_to_validators_drops_exited_validator_from_effective_height(self):
        key = self._key('v0')
        reg = self._registered(key)
        cm = Mock()
        cm.get_staked_balance_at.return_value = pos.MIN_STAKE

        self.assertEqual(['v0'], [v.key_id for v in
                                  to_validators(reg, cm, 29_999)])
        entry = find_by_address(reg, address_from_pk(key.pk))
        entry.deregistered_height = 30_000
        # The validator keeps proposing until the delay expires, then leaves
        # the set without its entry being removed.
        self.assertEqual(['v0'], [v.key_id for v in
                                  to_validators(reg, cm, 29_999)])
        self.assertEqual([], [v.key_id for v in to_validators(reg, cm, 30_000)])
        self.assertEqual([], [v.key_id for v in to_validators(reg, cm, 40_000)])
