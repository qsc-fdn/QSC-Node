# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import types
from unittest import TestCase

from qsc.core import pos
from qsc.core.pos import (Validator, active_validators, has_stake_quorum,
                          live_stake_weights, select_proposer, signed_stake,
                          threshold_stake)


class TestPosPrimitives(TestCase):
    def setUp(self):
        self.stakes = {'a': 100, 'b': 200, 'c': 300, 'dust': 10}
        self.addresses = {key: bytes([index + 1]) * 32
                          for index, key in enumerate(self.stakes)}
        self.validators = active_validators(self.stakes, self.addresses, min_stake=50)

    def test_active_set_filters_and_sorts(self):
        self.assertEqual(['a', 'b', 'c'], [v.key_id for v in self.validators])
        self.assertEqual([100, 200, 300], [v.stake for v in self.validators])

    def test_proposer_is_deterministic_and_stake_weighted(self):
        parent = bytes([7]) * 32
        first = select_proposer(self.validators, 10, parent, b'epoch')
        second = select_proposer(self.validators, 10, parent, b'epoch')
        self.assertEqual(first, second)

        counts = {'a': 0, 'b': 0, 'c': 0}
        for height in range(6000):
            proposer = select_proposer(self.validators, height, parent, b'epoch')
            counts[proposer.key_id] += 1
        self.assertGreater(counts['c'], counts['b'])
        self.assertGreater(counts['b'], counts['a'])
        self.assertAlmostEqual(counts['a'] / 6000, 100 / 600, delta=0.04)
        self.assertAlmostEqual(counts['b'] / 6000, 200 / 600, delta=0.04)
        self.assertAlmostEqual(counts['c'] / 6000, 300 / 600, delta=0.04)

    def test_empty_set_rejected(self):
        with self.assertRaises(ValueError):
            select_proposer([], 1, bytes(32))

    def test_stake_quorum(self):
        self.assertEqual(400, threshold_stake(self.validators))
        self.assertEqual(400, signed_stake(self.validators, ['a', 'c']))
        self.assertTrue(has_stake_quorum(self.validators, ['a', 'c']))
        self.assertFalse(has_stake_quorum(self.validators, ['a', 'b']))


class _FakeChain(object):
    """Just enough of ChainManager to read a validator registry and proposers."""

    def __init__(self, keys, proposers):
        self.keys = keys            # key_id -> public_key bytes
        self.proposers = proposers  # height -> public_key bytes

    def get_validator_registry_at(self, height):
        entries = [types.SimpleNamespace(key_id=key_id, public_key=public_key.hex())
                   for key_id, public_key in sorted(self.keys.items())]
        return types.SimpleNamespace(entries=entries)

    def get_block_by_number(self, height):
        public_key = self.proposers.get(height)
        if public_key is None:
            return None
        header = types.SimpleNamespace(proposer_public_key=public_key)
        return types.SimpleNamespace(blockheader=header)


def _window_chain(registry, silent=(), start=None, window=pos.LIVE_WINDOW_BLOCKS):
    """Chain around the activation height where ``silent`` keys never propose."""
    start = pos.LIVE_SET_ACTIVATION_HEIGHT if start is None else start
    keys = {key_id: bytes([index + 1]) * 4 for index, key_id in enumerate(registry)}
    active = [key_id for key_id in registry if key_id not in silent]
    proposers = {height: keys[active[height % len(active)]]
                 for height in range(start, start + window)}
    return _FakeChain(keys, proposers), keys


class TestLiveStakeWeights(TestCase):
    def test_full_set_before_activation(self):
        chain, _ = _window_chain(['a', 'b', 'c', 'd'],
                                 start=pos.LIVE_SET_ACTIVATION_HEIGHT - pos.LIVE_WINDOW_BLOCKS)
        weights = {'a': 1, 'b': 1, 'c': 1, 'd': 1}
        self.assertIsNone(live_stake_weights(chain, pos.LIVE_SET_ACTIVATION_HEIGHT - 1, weights))

    def test_offline_validators_drop_out_of_the_denominator(self):
        chain, _ = _window_chain(['a', 'b', 'c', 'd'], silent=('a', 'b'))
        weights = {'a': 10_000, 'b': 10_000, 'c': 10_000, 'd': 10_000}
        live = live_stake_weights(chain, pos.LIVE_SET_ACTIVATION_HEIGHT + pos.LIVE_WINDOW_BLOCKS, weights)
        self.assertEqual({'c': 10_000, 'd': 10_000}, live)
        # Two of four validators is enough to finalize a two-validator live set.
        self.assertGreaterEqual(sum(live.values()), (2 * sum(live.values()) + 2) // 3)

    def test_all_bonded_validators_live_keeps_the_full_set(self):
        chain, _ = _window_chain(['a', 'b', 'c', 'd'])
        weights = {'a': 10_000, 'b': 10_000, 'c': 10_000, 'd': 10_000}
        live = live_stake_weights(chain, pos.LIVE_SET_ACTIVATION_HEIGHT + pos.LIVE_WINDOW_BLOCKS, weights)
        self.assertEqual(weights, live)

    def test_single_live_validator_keeps_the_full_set(self):
        chain, _ = _window_chain(['a', 'b', 'c', 'd'], silent=('a', 'b', 'c'))
        weights = {'a': 10_000, 'b': 10_000, 'c': 10_000, 'd': 10_000}
        self.assertIsNone(
            live_stake_weights(chain, pos.LIVE_SET_ACTIVATION_HEIGHT + pos.LIVE_WINDOW_BLOCKS, weights))

    def test_short_window_keeps_the_full_set(self):
        chain, _ = _window_chain(['a', 'b', 'c', 'd'], silent=('a', 'b'))
        weights = {'a': 10_000, 'b': 10_000, 'c': 10_000, 'd': 10_000}
        # Height just after activation: the window reaches below activation, but
        # the chain may still be missing blocks, so nothing is filtered yet.
        self.assertIsNone(live_stake_weights(chain, pos.LIVE_SET_ACTIVATION_HEIGHT + 1, weights))

    def test_branch_tip_walks_that_branch(self):
        # Two branches share the registry. On the side branch only a and b
        # propose; reading the canonical chain by number would pick c and d.
        keys = {'a': b'a' * 4, 'b': b'b' * 4, 'c': b'c' * 4, 'd': b'd' * 4}

        class BranchChain(object):
            def __init__(self):
                self.blocks = {}
                self.by_number = {}
                for height in range(0, 900):
                    canonical = types.SimpleNamespace(
                        block_number=height,
                        headerhash=('c%d' % height).encode(),
                        prev_headerhash=('c%d' % (height - 1)).encode(),
                        blockheader=types.SimpleNamespace(
                            proposer_public_key=keys['c' if height % 2 else 'd']))
                    self.blocks[canonical.headerhash] = canonical
                    self.by_number[height] = canonical
                previous = self.by_number[599].headerhash
                for height in range(600, 900):
                    side = types.SimpleNamespace(
                        block_number=height,
                        headerhash=('s%d' % height).encode(),
                        prev_headerhash=previous,
                        blockheader=types.SimpleNamespace(
                            proposer_public_key=keys['a' if height % 2 else 'b']))
                    self.blocks[side.headerhash] = side
                    previous = side.headerhash

            def get_validator_registry_at_hash(self, headerhash):
                entries = [types.SimpleNamespace(key_id=key_id,
                                                 public_key=public_key.hex())
                           for key_id, public_key in keys.items()]
                return types.SimpleNamespace(entries=entries)

            def get_validator_registry_at(self, height):
                return self.get_validator_registry_at_hash(b'')

            def get_block(self, headerhash):
                return self.blocks.get(bytes(headerhash))

            def get_block_by_number(self, height):
                return self.by_number.get(int(height))

        chain = BranchChain()
        weights = {key_id: 10_000 for key_id in keys}
        height = 900
        tip = chain.get_block(('s%d' % (height - 1)).encode())
        live = live_stake_weights(chain, height, weights, tip_hash=tip.headerhash)
        self.assertEqual({'a': 10_000, 'b': 10_000}, live)
        # Canonical chain without a branch tip still reads c and d.
        self.assertEqual({'c': 10_000, 'd': 10_000},
                         live_stake_weights(chain, height, weights))


class TestProposalRounds(TestCase):
    """Fallback proposer rounds: one offline validator must not stop the chain."""

    def setUp(self):
        self.stakes = {'a': 100, 'b': 100, 'c': 100, 'd': 100}
        self.addresses = {key: bytes([index + 1]) * 32
                          for index, key in enumerate(self.stakes)}
        self.validators = active_validators(self.stakes, self.addresses, min_stake=1)
        self.parent = bytes([9]) * 32

    def test_round_zero_is_unchanged(self):
        # Every block produced before the rule existed is round 0; its proposer
        # must still be the same validator, or history stops validating.
        for height in (1, 100, 5999, 6000, 20000):
            self.assertEqual(select_proposer(self.validators, height, self.parent, b'e'),
                             select_proposer(self.validators, height, self.parent, b'e',
                                             round_number=0))

    def test_each_round_selects_deterministically(self):
        for height in (6000, 6001, 6010):
            for round_number in range(0, pos.MAX_PROPOSAL_ROUND + 1):
                first = select_proposer(self.validators, height, self.parent, b'e',
                                        round_number=round_number)
                second = select_proposer(self.validators, height, self.parent, b'e',
                                         round_number=round_number)
                self.assertEqual(first, second)

    def test_fallback_reaches_a_different_validator(self):
        # The whole point: when the round-0 signer is silent, later rounds give
        # the height to someone else instead of nobody.
        fallbacks = 0
        heights = range(6000, 6060)
        for height in heights:
            scheduled = select_proposer(self.validators, height, self.parent, b'e')
            substitues = {select_proposer(self.validators, height, self.parent, b'e',
                                          round_number=round_number).key_id
                          for round_number in range(1, pos.MAX_PROPOSAL_ROUND + 1)}
            if substitues - {scheduled.key_id}:
                fallbacks += 1
        self.assertGreaterEqual(fallbacks, len(heights) - 2)

    def test_round_is_ignored_before_activation(self):
        header = types.SimpleNamespace(block_number=pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT - 1,
                                       round=3)
        self.assertEqual(pos.proposal_round(header), 0)

    def test_round_read_from_header(self):
        header = types.SimpleNamespace(block_number=pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT,
                                       round=2)
        self.assertEqual(pos.proposal_round(header), 2)
        header.round = 0
        self.assertEqual(pos.proposal_round(header), 0)

    def test_out_of_range_round_is_rejected(self):
        header = types.SimpleNamespace(block_number=pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT + 1,
                                       round=pos.MAX_PROPOSAL_ROUND + 1)
        self.assertEqual(pos.proposal_round(header), -1)
        header.round = 'not-a-number'
        self.assertEqual(pos.proposal_round(header), -1)


class TestProposerSignature(TestCase):
    def test_sign_and_verify_and_tamper(self):
        from qsc.core import pos
        from qsc.crypto.slhdsa import KeyPair
        key = KeyPair.generate('ml_dsa_44')
        key_record = {'algorithm': key.hash_function, 'public_key': key.pk,
                      'secret_key': key.sk}
        chain_id = b'chain'
        header_hash = bytes([9]) * 32
        signature = pos.sign_header(key_record, header_hash, chain_id)
        self.assertTrue(pos.verify_header(key.pk, key.hash_function, header_hash,
                                          signature, chain_id))
        self.assertFalse(pos.verify_header(key.pk, key.hash_function, bytes([8]) * 32,
                                           signature, chain_id))


class TestValidatorRegistry(TestCase):
    def test_active_set_uses_chain_stake(self):
        from qsc.core import pos
        from qsc.crypto.slhdsa import KeyPair
        key = KeyPair.generate('ml_dsa_44')
        address = key.address
        class Chain:
            def get_staked_balance_at(self, height, addr):
                return 500 if addr == address else 0
        records = [
            {'key_id': 'a', 'address': key.qaddress},
            {'key_id': 'dust', 'address': KeyPair.generate('ml_dsa_44').qaddress},
        ]
        validators = pos.validators_from_chain(Chain(), records, 10, min_stake=100)
        self.assertEqual(['a'], [v.key_id for v in validators])
        self.assertEqual(500, validators[0].stake)


class TestAttestationsAndForkChoice(TestCase):
    def _validators(self):
        return {
            'a': Validator('a', bytes([1]) * 32, 100),
            'b': Validator('b', bytes([2]) * 32, 200),
            'c': Validator('c', bytes([3]) * 32, 400),
        }

    def test_attestation_sign_verify_and_tamper(self):
        from qsc.core import pos
        from qsc.crypto.slhdsa import KeyPair
        key = KeyPair.generate('ml_dsa_44')
        record = {'algorithm': key.hash_function, 'public_key': key.pk,
                  'secret_key': key.sk}
        chain_id = b'chain'
        sig = pos.sign_attestation(record, 7, bytes([1]) * 32, chain_id)
        self.assertTrue(pos.verify_attestation(key.pk, key.hash_function, 7,
                                               bytes([1]) * 32, sig, chain_id))
        self.assertFalse(pos.verify_attestation(key.pk, key.hash_function, 8,
                                                bytes([1]) * 32, sig, chain_id))

    def test_lmd_ghost_chooses_heaviest_branch(self):
        from qsc.core import pos
        state = pos.PoSState()
        validators = self._validators()
        state.latest_votes = {'a': (2, b'A'), 'b': (2, b'A'), 'c': (2, b'B')}
        blocks = {
            b'G': b'', b'A': b'G', b'B': b'G',
            b'A1': b'A', b'B1': b'B',
        }
        self.assertEqual(b'B1', state.head(validators, blocks))


class TestPoSStateJustification(TestCase):
    def test_two_thirds_justifies_and_finalizes(self):
        from qsc.core import pos
        from qsc.crypto.slhdsa import KeyPair
        state = pos.PoSState()
        validators = {
            'a': pos.Validator('a', bytes([1]) * 32, 100),
            'b': pos.Validator('b', bytes([2]) * 32, 300),
            'c': pos.Validator('c', bytes([3]) * 32, 200),
        }
        chain_id = b'chain'
        keys = {}
        for name, validator in validators.items():
            key = KeyPair.generate('ml_dsa_44')
            keys[name] = key
            record = {'algorithm': key.hash_function, 'public_key': key.pk,
                      'secret_key': key.sk}
            for height in (3, 4):
                signature = pos.sign_attestation(record, height, bytes([height]) * 32, chain_id)
                state.add_attestation(validator, height, bytes([height]) * 32,
                                      signature, key.pk, key.hash_function, chain_id)
        state.attempt_justify(validators, chain_id)
        self.assertEqual(4, state.justified[0])
        self.assertEqual(3, state.finalized[0])


class TestRewardsAndSlashing(TestCase):
    def test_reward_split_and_distribution(self):
        from qsc.core import pos
        proposer, attesters = pos.split_reward(1000, 2000)
        self.assertEqual(800, proposer)
        self.assertEqual(200, attesters)
        validators = {
            'a': pos.Validator('a', bytes([1]) * 32, 100),
            'b': pos.Validator('b', bytes([2]) * 32, 300),
        }
        rewards = pos.distribute_attester_rewards(attesters, validators, ['a', 'b'])
        self.assertEqual(50, rewards['a'])
        self.assertEqual(150, rewards['b'])

    def test_slash_reduces_stake(self):
        from qsc.core import pos
        validators = {'a': pos.Validator('a', bytes([1]) * 32, 1000)}
        slashed = pos.apply_slash(validators, 'a', 1000)
        self.assertEqual(900, slashed['a'].stake)

    def test_reward_allocation_mode1_instant(self):
        from qsc.core import pos
        self.assertEqual((7, 0), pos.reward_allocation(100, 0, 7, 50))

    def test_reward_allocation_mode2_accumulates(self):
        from qsc.core import pos
        self.assertEqual((0, 0), pos.reward_allocation(0, 0, 7, 50))
        self.assertEqual((0, 0), pos.reward_allocation(10, 30, 7, 50))

    def test_reward_allocation_mode2_auto_stakes(self):
        from qsc.core import pos
        self.assertEqual((0, 50), pos.reward_allocation(0, 43, 7, 50))
        self.assertEqual((0, 57), pos.reward_allocation(10, 50, 7, 50))

