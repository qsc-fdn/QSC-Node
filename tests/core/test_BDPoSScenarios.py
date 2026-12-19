# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Bonded Draw Proof-of-Stake: one situation per test.

Each test is a state a real network can be in: a tier of free keys beside one
bond, a delegator behind a validator, a key that misses its slot, a key that is
slashed, a key that leaves, and the coin that comes out of each block. The rules
are pure functions of committed state, so these tests read them directly and
recompute the same answer a validating node would.
"""
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import delegation, pos
from qsc.core.pos import (active_validators, apply_slash, attester_committee,
                          attester_epoch_start, attester_only_distribution,
                          attester_only_split, attester_distribution,
                          has_stake_quorum, select_proposer, signed_stake,
                          split_reward, threshold_stake)
from qsc.core.validator_registry import (count_free_attesters, entry_is_active,
                                         find_by_address, find_by_ip,
                                         mark_deregistered, mark_slashed,
                                         registry_from_records, to_validators)
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2

BOND = pos.MIN_STAKE


def _address(name: str) -> bytes:
    """Stable 32-byte address per name, so a test reads as a table."""
    out = bytearray(32)
    raw = name.encode()
    out[:len(raw)] = raw[:32]
    return bytes(out)


def _set(stakes: dict):
    return active_validators(stakes, {key: _address(key) for key in stakes},
                             min_stake=BOND)


def _turns(validators, heights, seed=b'\x11' * 32, parent=b'\x07' * 32):
    counts = {}
    for height in heights:
        proposer = select_proposer(validators, height, parent, epoch_seed=seed)
        counts[proposer.key_id] = counts.get(proposer.key_id, 0) + 1
    return counts


class TestDrawScenarios(TestCase):
    def test_a_free_tier_never_proposes(self):
        stakes = {'bonded': BOND}
        stakes.update({'free-%03d' % index: 0 for index in range(200)})
        validators = _set(stakes)
        self.assertEqual(['bonded'], [validator.key_id for validator in validators])
        for height in (1, pos.EPOCH_LENGTH, 5000):
            proposer = select_proposer(validators, height, b'\x05' * 32,
                                       epoch_seed=b'\x01' * 32)
            self.assertEqual('bonded', proposer.key_id)

    def test_a_key_just_below_the_bond_is_out_of_the_draw(self):
        validators = _set({'short': BOND - 1, 'bonded': BOND})
        counts = _turns(validators, range(1, 200))
        self.assertEqual({'bonded': 199}, counts)
        self.assertEqual([BOND], [validator.stake for validator in validators])

    def test_the_draw_ignores_the_parent_hash_once_a_seed_exists(self):
        validators = _set({'a': BOND, 'b': 2 * BOND, 'c': 3 * BOND})
        seed = b'\x09' * 32
        for height in range(1, 60):
            first = select_proposer(validators, height, b'\x01' * 32, epoch_seed=seed)
            second = select_proposer(validators, height, b'\x02' * 32, epoch_seed=seed)
            self.assertEqual(first.key_id, second.key_id)

    def test_without_a_seed_the_parent_hash_decides(self):
        validators = _set({'a': BOND, 'b': 2 * BOND, 'c': 3 * BOND})
        differ = 0
        for height in range(1, 60):
            left = select_proposer(validators, height, b'\x01' * 32)
            right = select_proposer(validators, height, b'\x02' * 32)
            differ += left.key_id != right.key_id
        self.assertGreater(differ, 0)

    def test_a_new_epoch_seed_gives_a_new_order(self):
        validators = _set({'a': BOND, 'b': 2 * BOND, 'c': 3 * BOND})
        first = _turns(validators, range(1, pos.EPOCH_LENGTH), seed=b'\x01' * 32)
        second = _turns(validators, range(1, pos.EPOCH_LENGTH), seed=b'\x02' * 32)
        self.assertEqual(pos.EPOCH_LENGTH - 1, sum(first.values()))
        self.assertEqual(sum(first.values()), sum(second.values()))
        self.assertNotEqual(first, second)

    def test_every_round_has_a_signer(self):
        validators = _set({'a': BOND, 'b': BOND, 'c': BOND})
        for height in (10, 11, 288, 1000):
            signers = {select_proposer(validators, height, b'\x04' * 32,
                                       epoch_seed=b'\x01' * 32,
                                       round_number=round_number).key_id
                       for round_number in range(pos.MAX_PROPOSAL_ROUND)}
            self.assertEqual(3, len(signers))


class TestDelegationScenarios(TestCase):
    def test_delegated_stake_shifts_the_turns(self):
        bare = _set({'a': BOND, 'b': BOND})
        backed = _set({'a': 5 * BOND, 'b': BOND})
        before = _turns(bare, range(1, 1000))
        after = _turns(backed, range(1, 1000))
        self.assertLess(abs(before['a'] - before['b']), 100)
        self.assertGreater(after['a'], 3 * after['b'])

    def test_delegated_stake_counts_toward_the_quorum(self):
        bare = _set({'a': BOND, 'b': BOND, 'c': 2 * BOND})
        backed = _set({'a': 4 * BOND, 'b': BOND, 'c': 2 * BOND})
        self.assertFalse(has_stake_quorum(bare, ['a', 'b']))
        self.assertTrue(has_stake_quorum(backed, ['a', 'b']))
        self.assertEqual(5 * BOND, signed_stake(backed, ['a', 'b']))
        self.assertEqual(2 * BOND, signed_stake(bare, ['a', 'b']))

    def test_a_delegator_is_paid_by_one_validator_only(self):
        book = qsc_pb2.DelegationBook()
        delegation.add(book, _address('delegator'), _address('a'), 1000)
        validators = [pos.Validator(key_id='a', address=_address('a'), stake=BOND),
                      pos.Validator(key_id='b', address=_address('b'), stake=BOND)]
        rules = dict(delegators_lookup=lambda address: delegation.delegators_of(book, address),
                     commission_bps=pos.DELEGATION_COMMISSION_BPS)
        distribution = attester_distribution(validators, 10 * BOND,
                                             lambda _address: 0, height=0, **rules)
        payees = [address for address, _amount, _payout, _stake in distribution]
        self.assertEqual(sorted([_address('a'), _address('b'), _address('delegator')]),
                         sorted(payees))
        by_address = {address: amount for address, amount, _p, _s in distribution}
        share = 5 * BOND
        remainder = share * (10000 - pos.DELEGATION_COMMISSION_BPS) // 10000
        self.assertEqual(share, by_address[_address('b')])
        self.assertEqual(remainder, by_address[_address('delegator')])
        self.assertEqual(share - remainder, by_address[_address('a')])
        self.assertEqual(10 * BOND, sum(entry[1] for entry in distribution))


class TestRewardScenarios(TestCase):
    def test_the_block_reward_is_conserved(self):
        block_reward = 10 ** 8
        proposer, pool = split_reward(block_reward, pos.ATTESTER_FRACTION_BPS)
        bonded_pool, slice_ = attester_only_split(pool)
        self.assertEqual(block_reward, proposer + bonded_pool + slice_)
        self.assertEqual(block_reward * 20 // 100, pool)
        self.assertEqual(pool * 25 // 100, slice_)

        validators = [pos.Validator(key_id='a', address=_address('a'), stake=BOND),
                      pos.Validator(key_id='b', address=_address('b'), stake=BOND)]
        bonded = attester_distribution(validators, bonded_pool, lambda _address: 0,
                                       height=0)
        attesters = attester_only_distribution([_address('t1'), _address('t2')], slice_,
                                               height=0)
        paid = sum(entry[1] for entry in bonded) + sum(entry[1] for entry in attesters)
        self.assertEqual(block_reward, proposer + paid)

    def test_a_bonded_key_is_paid_at_once(self):
        distribution = attester_distribution(
            [pos.Validator(key_id='a', address=_address('a'), stake=BOND)],
            100, lambda _address: 0, height=0)
        self.assertEqual([(_address('a'), 100, 100, 0)], distribution)

    def test_an_attester_stakes_when_its_pending_pool_reaches_the_bond(self):
        address = _address('t1')
        amount = BOND // 2
        below = attester_only_distribution([address], amount,
                                           pending_lookup=lambda _address: amount - 1,
                                           height=0)
        self.assertEqual([(address, amount, 0, 0)], below)
        reach = attester_only_distribution([address], amount,
                                           pending_lookup=lambda _address: BOND - amount,
                                           height=0)
        self.assertEqual([(address, amount, 0, BOND)], reach)

    def test_equal_shares_leave_the_dust_with_the_proposer(self):
        entries = attester_only_distribution(
            [_address('t1'), _address('t2'), _address('t3')], 100, height=0)
        self.assertEqual([33, 33, 33], [entry[1] for entry in entries])
        self.assertEqual(1, 100 - sum(entry[1] for entry in entries))

    def test_one_address_is_paid_once(self):
        address = _address('t1')
        entries = attester_only_distribution([address, address], 100, height=0)
        self.assertEqual(1, len(entries))
        self.assertEqual([], attester_only_distribution([address], 100,
                                                        seen=[address], height=0))


class TestSlashAndLivenessScenarios(TestCase):
    def test_a_slashed_key_leaves_the_draw_and_the_quorum(self):
        validators = {validator.key_id: validator
                      for validator in _set({'a': BOND, 'b': BOND, 'c': BOND})}
        self.assertTrue(has_stake_quorum(list(validators.values()), ['a', 'b', 'c']))
        survivors = apply_slash(validators, 'c', 10000)
        drawn = _set({'a': BOND, 'b': BOND, 'c': survivors['c'].stake})
        self.assertEqual(['a', 'b'], [validator.key_id for validator in drawn])
        self.assertTrue(has_stake_quorum(drawn, ['a', 'b']))
        self.assertFalse(has_stake_quorum(drawn, ['a']))
        self.assertLess(threshold_stake(drawn), threshold_stake(list(validators.values())))

    def test_a_burn_below_the_bond_drops_the_key(self):
        validators = {'a': pos.Validator(key_id='a', address=_address('a'), stake=BOND)}
        burned = apply_slash(validators, 'a', 2500)
        self.assertEqual(BOND - BOND * 2500 // 10000, burned['a'].stake)
        self.assertEqual([], _set({'a': burned['a'].stake}))

    def test_ten_misses_cost_exactly_one_bond(self):
        self.assertEqual(BOND, pos.liveness_penalty(10, BOND))
        self.assertEqual(9 * BOND // 10, pos.liveness_penalty(9, BOND))

    def test_a_charge_never_takes_more_than_the_account_holds(self):
        self.assertEqual(250, pos.liveness_penalty(10, 250))
        self.assertEqual(0, pos.liveness_penalty(10, 0))
        self.assertEqual(0, pos.liveness_penalty(0, BOND))


class TestKeyLifecycleScenarios(TestCase):
    def _registry(self, staked):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0',
                                           'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        registry.entries[0].ip = b'10.0.0.1'
        chain = Mock()
        chain.get_staked_balance_at.return_value = staked
        return key, registry, chain, registry.entries[0].address

    def test_a_bond_becomes_a_proposer(self):
        _key, registry, chain, address = self._registry(BOND)
        drawn = to_validators(registry, chain, 10, min_stake=BOND)
        self.assertEqual(['v0'], [validator.key_id for validator in drawn])
        self.assertEqual(address, drawn[0].address)
        self.assertIsNotNone(select_proposer(drawn, 10, b'\x01' * 32,
                                             epoch_seed=b'\x02' * 32))

    def test_an_unbonded_key_never_proposes(self):
        _key, registry, chain, _address = self._registry(BOND - 1)
        self.assertEqual([], to_validators(registry, chain, 10, min_stake=BOND))

    def test_a_slash_ends_the_key_and_keeps_what_it_claimed(self):
        _key, registry, chain, address = self._registry(BOND)
        self.assertTrue(mark_slashed(registry, address))
        entry = registry.entries[0]
        self.assertFalse(entry_is_active(entry, 10))
        self.assertFalse(entry_is_active(entry, 10 ** 6))
        self.assertEqual([], to_validators(registry, chain, 10, min_stake=BOND))
        # A slashed key keeps its IP: a caught key must not free its address.
        self.assertEqual(entry, find_by_ip(registry, b'10.0.0.1'))

    def test_an_exit_frees_the_ip_and_leaves_a_tombstone(self):
        _key, registry, chain, address = self._registry(BOND)
        self.assertTrue(mark_deregistered(registry, address, 500))
        self.assertTrue(entry_is_active(registry.entries[0], 499))
        self.assertFalse(entry_is_active(registry.entries[0], 500))
        self.assertIsNone(find_by_ip(registry, b'10.0.0.1'))
        self.assertIsNotNone(find_by_address(registry, address))


class TestAttesterTierScenarios(TestCase):
    def _tier(self, count):
        return ['key-%03d' % index for index in range(count)]

    def test_the_epoch_draw_fills_the_committee(self):
        draw = attester_committee(self._tier(300), b'\x01' * 32)
        self.assertEqual(pos.ATTESTER_COMMITTEE_SIZE, len(draw))
        self.assertEqual(draw, attester_committee(self._tier(300), b'\x01' * 32))
        self.assertNotEqual(draw, attester_committee(self._tier(300), b'\x02' * 32))

    def test_the_draw_is_fixed_for_the_whole_epoch(self):
        start = attester_epoch_start(1000)
        self.assertEqual(start, attester_epoch_start(start))
        self.assertEqual(start, attester_epoch_start(start + pos.EPOCH_LENGTH - 1))
        self.assertEqual(start + pos.EPOCH_LENGTH,
                         attester_epoch_start(start + pos.EPOCH_LENGTH))

    def test_a_small_tier_gives_every_key_a_place(self):
        tier = self._tier(10)
        self.assertEqual(set(tier), attester_committee(tier, b'\x03' * 32))

    def test_an_exited_key_frees_the_tier_slot(self):
        registry = registry_from_records([
            {'key_id': 't0', 'algorithm': 'ml_dsa_44',
             'public_key': slhdsa.KeyPair.generate('ml_dsa_44').pk.hex()},
            {'key_id': 't1', 'algorithm': 'ml_dsa_44',
             'public_key': slhdsa.KeyPair.generate('ml_dsa_44').pk.hex()},
        ])
        for entry, address in zip(registry.entries, (_address('t0'), _address('t1'))):
            entry.attester_only = True
            entry.address = address
            entry.ip = address
        height = 1000
        self.assertEqual(2, count_free_attesters(registry, height=height))

        registry.entries[0].deregistered_height = height
        self.assertEqual(1, count_free_attesters(registry, height=height))
        self.assertFalse(entry_is_active(registry.entries[0], height))
        self.assertIsNone(find_by_ip(registry, _address('t0')))
        self.assertIsNotNone(find_by_ip(registry, _address('t1')))
        # The entry stays as a tombstone, so the key cannot register again.
        self.assertEqual(2, len(registry.entries))
