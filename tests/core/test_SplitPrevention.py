# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Tests for strict vote locking, equivocation slashing and fork choice."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, pos
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.generated import qsc_pb2
from qsc.network_manifest import generate_signing_key
from tests.misc.helper import get_alice_key, set_qsc_dir


def _fake_block(height, round_number, raw_hash):
    return SimpleNamespace(
        block_number=height,
        headerhash=raw_hash,
        prev_headerhash=b'',
        blockheader=SimpleNamespace(block_number=height, round=round_number))


class FakeChain(object):
    def __init__(self, blocks):
        self.blocks = {bytes(b.headerhash): b for b in blocks}

    def get_block(self, headerhash):
        return self.blocks.get(bytes(headerhash))


class TestStrictVoteLock(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.ctx = set_qsc_dir('no_data')
        self.ctx.__enter__()
        self.chain = ChainManager(State())
        self.genesis = GenesisBlock()
        self.assertTrue(self.chain.load(self.genesis))
        self.alice = get_alice_key(4)
        self.block_one = self._child(self.genesis, 1, 0)
        self.assertTrue(self.chain.add_block(self.block_one, check_admission=False))
        self.public, self.secret = generate_signing_key('ed25519')
        self.keyring = {'v0': {'algorithm': 'ed25519',
                              'public_key': self.public.hex()}}
        self.key = {'key_id': 'v0', 'algorithm': 'ed25519',
                    'secret_key': self.secret}
        from qsc.core.finality import FinalityManager
        self.manager = FinalityManager(self.chain, self.keyring, self.key)
        self.manager._pos_enabled = True
        self.manager._stake_weights = Mock(return_value={'v0': 1000})

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _child(self, parent, height, delta):
        block = Block.create(config.dev, height, parent.headerhash,
                             parent.timestamp + delta, [], self.alice.address,
                             None, None, base_fee=0)
        block.set_state_root(config.dev,
                             self.chain.compute_block_state_root(block))
        return block

    def _use_fake(self, fake):
        orig = self.chain.get_block

        def getter(h):
            return fake if bytes(h) == fake.headerhash else orig(h)
        self.chain.get_block = getter

    def _use_fakes(self, *fakes):
        orig = self.chain.get_block
        mapping = {bytes(fake.headerhash): fake for fake in fakes}

        def getter(h):
            return mapping.get(bytes(h), orig(h))
        self.chain.get_block = getter

    def test_vote_tip_refuses_conflicting_vote_at_same_height(self):
        callback = Mock()
        self.manager.set_on_equivocation(callback)
        self.assertIsNotNone(self.manager.vote_tip(self.block_one))
        fake = _fake_block(1, 1, b'\xff' * 32)
        self._use_fake(fake)
        self.assertIsNone(self.manager.vote_tip(fake))
        self.assertEqual((1, self.block_one.headerhash),
                         self.chain.get_last_vote())
        callback.assert_not_called()

    def test_conflicting_vote_is_equivocation_both_known_and_unknown(self):
        from qsc.core.finality import make_vote
        first_hash = b'\x11' * 32
        with patch('qsc.core.finality.verify_vote', return_value=True):
            for second_hash in (b'\xaa' * 32, b'\xee' * 32):
                callback = Mock()
                manager = self.manager.__class__(self.chain, self.keyring, self.key)
                manager._stake_weights = Mock(return_value={'v0': 1000})
                manager.set_on_equivocation(callback)
                first = make_vote('v0', 'ed25519', self.secret, 2, first_hash)
                second = make_vote('v0', 'ed25519', self.secret, 2, second_hash)
                self.assertTrue(manager.on_vote(first))
                self.assertFalse(manager.on_vote(second))
                self.assertIn('v0', manager._equivocated)
                callback.assert_called_once()
                self.assertEqual(first_hash,
                                 manager._first_vote[(2, 'v0')])
                self.chain.clear_equivocation('v0')

    def test_conflicting_vote_with_known_block_is_equivocation_and_purges_state(self):
        from qsc.core.finality import make_vote
        block_two = self._child(self.block_one, 2, 1)
        self.assertTrue(self.chain.add_block(block_two, check_admission=False))
        known_hash = bytes(block_two.headerhash)
        unknown_hash = b'\xab' * 32
        from qsc.crypto import slhdsa
        vote_key = slhdsa.KeyPair.generate('ml_dsa_44')
        keyring = {'v0': {'algorithm': 'ml_dsa_44', 'public_key': vote_key.pk.hex()}}
        secret = {'key_id': 'v0', 'algorithm': 'ml_dsa_44', 'secret_key': vote_key.sk}
        callback = Mock()
        manager = self.manager.__class__(self.chain, keyring, secret)
        manager._pos_enabled = True
        manager._stake_weights = Mock(return_value={'v0': 1000, 'v1': 2000})
        manager.set_on_equivocation(callback)
        first = make_vote('v0', 'ml_dsa_44', vote_key.sk, 2, known_hash)
        second = make_vote('v0', 'ml_dsa_44', vote_key.sk, 2, unknown_hash)
        with patch('qsc.core.finality.verify_vote', return_value=True), \
                patch.object(manager, '_keyring_at', return_value=keyring):
            self.assertTrue(manager.on_vote(first))
            self.assertIn('v0', manager.pos_state.latest_votes)
            self.assertTrue(any('v0' in signers for signers in
                                manager.pos_state.attestations.values()))
            self.assertFalse(manager.on_vote(second))
        self.assertIn('v0', manager._equivocated)
        callback.assert_called_once()
        self.assertNotIn('v0', manager.pos_state.latest_votes)
        self.assertFalse(any('v0' in signers for signers in
                             manager.pos_state.attestations.values()))
        self.assertNotIn((2, known_hash), manager.pos_state._pending_keys)

    def test_pos_state_purge_removes_vote_before_justify(self):
        state = pos.PoSState()
        block_hash = b'\x10' * 32
        validator = pos.Validator('v0', b'\x03' * 32, 1000)
        peer = pos.Validator('v1', b'\x04' * 32, 1000)
        self.assertTrue(state.add_attestation(validator, 1, block_hash, b's',
                                              b'k', 'ed25519', b'c',
                                              skip_verify=True))
        state.remove_attestations('v0')
        self.assertNotIn('v0', state.latest_votes)
        self.assertNotIn((1, block_hash), state.attestations)
        state.attempt_justify({'v0': validator, 'v1': peer})
        self.assertEqual((0, b''), state.justified)

    def test_conflicting_vote_marks_equivocation_in_both_arrival_orders(self):
        from qsc.core.finality import make_vote
        first_hash = b'\x11' * 32
        other = b'\xcc' * 32
        first = make_vote('v0', 'ed25519', self.secret, 2, first_hash)
        second = make_vote('v0', 'ed25519', self.secret, 2, other)
        reverse = self.manager.__class__(self.chain, self.keyring, self.key)
        reverse._stake_weights = Mock(return_value={'v0': 1000})
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(first))
            self.assertFalse(self.manager.on_vote(second))
            self.assertTrue(reverse.on_vote(second))
            self.assertFalse(reverse.on_vote(first))
        self.assertIn('v0', self.manager._equivocated)
        self.assertIn('v0', reverse._equivocated)
        self.assertEqual(first_hash, self.manager._first_vote[(2, 'v0')])
        self.assertEqual(other, reverse._first_vote[(2, 'v0')])

    def test_conflicting_vote_at_justified_height_keeps_justified_hash(self):
        from qsc.core.finality import make_vote
        first_hash = b'\x11' * 32
        with patch('qsc.core.finality.verify_vote', return_value=True):
            self.assertTrue(self.manager.on_vote(
                make_vote('v0', 'ed25519', self.secret, 2, first_hash)))
            self.manager.pos_state.justified_heights[2] = first_hash
            self.manager.pos_state.justified = (2, first_hash)
            other = b'\xdd' * 32
            self.assertFalse(self.manager.on_vote(
                make_vote('v0', 'ed25519', self.secret, 2, other)))
        self.assertEqual(first_hash,
                         self.manager.pos_state.justified_heights[2])
        self.assertEqual((2, first_hash), self.manager.pos_state.justified)
        self.assertEqual(first_hash, self.manager._first_vote[(2, 'v0')])

    def test_pos_state_rejects_second_hash_and_keeps_first_vote(self):
        state = pos.PoSState()
        old_hash = b'\x01' * 32
        new_hash = b'\x02' * 32
        validator = pos.Validator('v0', b'\x03' * 32, 1000)
        self.assertTrue(state.add_attestation(validator, 1, old_hash, b's',
                                              b'k', 'ed25519', b'c',
                                              skip_verify=True))
        self.assertFalse(state.add_attestation(validator, 1, new_hash, b's',
                                               b'k', 'ed25519', b'c',
                                               skip_verify=True))
        self.assertEqual((1, old_hash), state.latest_votes['v0'])
        self.assertEqual({old_hash}, {hash_ for (_, hash_), signers in
                                      state.attestations.items()
                                      if 'v0' in signers})

    def test_post_activation_vote_equivocation_is_still_slashable(self):
        from qsc.core.finality import make_vote
        from qsc.crypto import slhdsa
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        height = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        hash_a = b'\xaa' * 64
        hash_b = b'\xbb' * 64
        vote_a = make_vote('v0', 'ml_dsa_44', key.sk, height, hash_a)
        vote_b = make_vote('v0', 'ml_dsa_44', key.sk, height, hash_b)
        tx = SlashTransaction()
        slash = tx._data.slash
        slash.public_key = key.pk
        tx._data.public_key = key.pk
        slash.algorithm = 'ml_dsa_44'
        slash.height = height
        slash.hash_a = hash_a
        slash.signature_a = vote_a.signature
        tx._data.signature = vote_a.signature
        slash.hash_b = hash_b
        slash.signature_b = vote_b.signature
        slash.staked_amount = 1
        slash.unbonding_amount = 0
        slash.unbonding_height = 0
        tx._data.fee = 0
        tx._data.version = 2
        tx.update_txhash()
        tx.validate_or_raise(verify_signature=False)
        self.assertTrue(tx.verify_evidence())
        self.assertTrue(tx.validate_or_raise(True, height))
        container = Mock()
        container.block_number = height
        container.current_dev_config = Mock(stake_activation_height=0)
        container.addresses_state = {
            key.address: Mock(staked_balance=1, unbonding_balance=0,
                              unbonding_height=0)}
        container.validator_registry = qsc_pb2.ValidatorRegistry()
        container.delegation_book = qsc_pb2.DelegationBook()
        container.chain_manager = Mock()
        container.chain_manager.get_block.side_effect = AssertionError(
            'slash validation must not read the block store')
        self.assertTrue(tx.validate_all(container))

    def test_record_last_vote_refuses_a_different_same_height_hash(self):
        other = b'\x99' * 32
        self.chain.record_last_vote(1, self.block_one.headerhash)
        self.chain.record_last_vote(1, other)
        self.assertEqual((1, self.block_one.headerhash),
                         self.chain.get_last_vote())

    def test_fork_choice_uses_committed_votes_with_validators(self):
        a = self._child(self.block_one, 2, 1)
        b = self._child(self.block_one, 2, 2)
        low, high = (a, b) if bytes(a.headerhash) < bytes(b.headerhash) else (b, a)
        self.assertTrue(self.chain.add_block(high, check_admission=False))
        self.chain._pos_state = pos.PoSState()
        self.chain.get_last_vote = Mock(
            side_effect=AssertionError('read local vote'))
        validators = [pos.Validator('v0', b'\x05' * 64, 1000)]
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators), \
                patch.object(pos, 'ghost_head',
                             return_value=low.headerhash) as ghost:
            self.chain._committed_votes = Mock(
                return_value={'v0': (2, low.headerhash)})
            self._use_fake(low)
            self.assertTrue(self.chain._pos_branch_should_win(low))
            ghost.assert_called_once()
            self.chain.get_last_vote.assert_not_called()
            self.chain._committed_votes.assert_called_once()

    def test_fork_choice_equal_height_fallback_prefers_higher_hash(self):
        a = self._child(self.block_one, 2, 1)
        b = self._child(self.block_one, 2, 2)
        low, high = (a, b) if bytes(a.headerhash) < bytes(b.headerhash) else (b, a)
        self.assertTrue(self.chain.add_block(low, check_admission=False))
        self.chain._pos_state = pos.PoSState()
        validators = [pos.Validator('v0', b'\x05' * 64, 1000)]
        self._use_fake(high)
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators):
            self.chain._committed_votes = Mock(return_value={})
            self.assertTrue(self.chain._pos_branch_should_win(high))
            self.assertFalse(self.chain._branch_preferred_by_height(low))

    def test_fork_choice_prefers_sibling_with_precommit_support(self):
        low, high = self._sibling_pair()
        self.chain.set_precommit_support(
            lambda height, headerhash: 2000 if headerhash == low.headerhash else 0)
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=[pos.Validator('v0', b'\x05' * 64, 1000)]):
            self.assertTrue(self.chain._pos_branch_should_win(low))
            self.chain.set_precommit_support(
                lambda height, headerhash: 0)
            self.assertFalse(self.chain._pos_branch_should_win(low))
        self.assertEqual(high.headerhash, self.chain.last_block.headerhash)

    def test_reconsider_side_block_switches_to_precommitted_sibling(self):
        low, high = self._sibling_pair()
        self.assertEqual(high.headerhash, self.chain.last_block.headerhash)
        self.chain.set_precommit_support(
            lambda height, headerhash: 2000 if headerhash == low.headerhash else 0)
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=[pos.Validator('v0', b'\x05' * 64, 1000)]):
            self.assertTrue(self.chain.reconsider_side_block(low.headerhash))
        self.assertEqual(low.headerhash, self.chain.last_block.headerhash)
        self.assertEqual(2, self.chain.height)

    def _sibling_pair(self):
        a = self._child(self.block_one, 2, 1)
        b = self._child(self.block_one, 2, 2)
        low, high = (a, b) if bytes(a.headerhash) < bytes(b.headerhash) else (b, a)
        self.chain._pos_state = pos.PoSState()
        with patch.object(config.user, 'pos_enabled', True):
            self.assertTrue(self.chain.add_block(high, check_admission=False))
        from qsc.core.Block import Block
        Block.put_block(self.chain._state, low, None)
        self.assertEqual(high.headerhash, self.chain.last_block.headerhash)
        return low, high

    def test_fork_choice_min_stake_uses_ancestor_height(self):
        self.chain._pos_state = pos.PoSState()
        side = SimpleNamespace(block_number=4800,
                               headerhash=b'\x77' * 32,
                               prev_headerhash=self.block_one.headerhash)
        self._use_fake(side)
        with patch.object(pos, 'validators_from_registry',
                          return_value=[]) as lookup:
            self.chain._pos_branch_should_win(side)
        self.assertEqual(self.block_one.block_number,
                         lookup.call_args.args[1])
        self.assertEqual(pos.eligibility_min_stake_at(
            self.block_one.block_number), lookup.call_args.kwargs['min_stake'])

    def test_precommit_support_is_gated_by_activation_height(self):
        low, high = self._sibling_pair()
        self.chain.set_precommit_support(
            lambda height, headerhash: 2000 if headerhash == low.headerhash else 0)
        validators = [pos.Validator('v0', b'\x05' * 64, 1000)]
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 5), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators):
            self.assertFalse(self.chain._pos_branch_should_win(low))
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators):
            self.assertTrue(self.chain._pos_branch_should_win(low))

    def test_reconsider_side_block_rejects_no_preference_and_tip(self):
        low, high = self._sibling_pair()
        self.chain.set_precommit_support(lambda height, headerhash: 0)
        validators = [pos.Validator('v0', b'\x05' * 64, 1000)]
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators):
            self.assertFalse(self.chain.reconsider_side_block(low.headerhash))
            self.assertEqual(high.headerhash, self.chain.last_block.headerhash)
            self.assertFalse(self.chain.reconsider_side_block(high.headerhash))
            self.assertFalse(self.chain.reconsider_side_block(b'\x00' * 32))
        self.chain.set_precommit_support(
            lambda height, headerhash: 2000 if headerhash == low.headerhash else 0)
        with patch.object(pos, 'AUDIT_FIX_ACTIVATION_HEIGHT', 0), \
                patch.object(pos, 'VOTE_ROUNDS_ACTIVATION_HEIGHT', 5), \
                patch.object(pos, 'validators_from_registry',
                             return_value=validators):
            self.assertFalse(self.chain.reconsider_side_block(low.headerhash))
            self.assertEqual(high.headerhash, self.chain.last_block.headerhash)
