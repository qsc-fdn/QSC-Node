# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
import os
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import chainid, config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.finality import (FinalityError, FinalityManager, build_certificate,
                               certificate_bytes, certificate_id, certificate_size,
                               load_finality_key, make_vote, verify_certificate)
from qsc.network_manifest import generate_signing_key
from tests.misc.helper import get_alice_key, set_qrl_dir


class TestFinalityVotes(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir_context = set_qrl_dir('no_data')
        self.qsc_dir_context.__enter__()
        self.state = State()
        self.chain_manager = ChainManager(self.state)
        self.genesis = GenesisBlock()
        self.assertTrue(self.chain_manager.load(self.genesis))
        self.alice = get_alice_key(4)
        self.block_one = Block.create(config.dev, 1, self.genesis.headerhash,
                                      self.genesis.timestamp, [], self.alice.address,
                                      None, None, base_fee=0)
        self.block_one.set_state_root(
            config.dev, self.chain_manager.compute_block_state_root(self.block_one))
        self.assertTrue(self.chain_manager.add_block(self.block_one, check_admission=False))
        self.block_two = Block.create(config.dev, 2, self.block_one.headerhash,
                                      self.block_one.timestamp, [], self.alice.address,
                                      None, None, base_fee=0)
        self.block_two.set_state_root(
            config.dev, self.chain_manager.compute_block_state_root(self.block_two))
        self.assertTrue(self.chain_manager.add_block(self.block_two, check_admission=False))
        self.keys = [generate_signing_key('ed25519') for _ in range(3)]
        self.keyring = {
            'v%d' % index: {'algorithm': 'ed25519',
                            'public_key': public.hex()}
            for index, (public, _) in enumerate(self.keys)
        }

    def tearDown(self):
        self.qsc_dir_context.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _vote(self, index, height=None, headerhash=None):
        height = self.block_one.block_number if height is None else height
        headerhash = self.block_one.headerhash if headerhash is None else headerhash
        public, secret = self.keys[index]
        return make_vote('v%d' % index, 'ed25519', secret, height, headerhash)




    def test_key_reinstated_checks_chain_registry(self):
        from types import SimpleNamespace
        manager = FinalityManager(self.chain_manager, self.keyring)
        entry = SimpleNamespace(key_id='v0', slashed=False)
        registry = SimpleNamespace(entries=[entry])
        with patch.object(self.chain_manager, 'get_validator_registry', return_value=registry):
            self.assertTrue(manager._key_reinstated('v0'))
            entry.slashed = True
            self.assertFalse(manager._key_reinstated('v0'))

    def test_malformed_vote_hash_is_rejected(self):
        manager = FinalityManager(self.chain_manager, self.keyring)
        vote = self._vote(0)
        vote.headerhash = b'\x11'
        self.assertFalse(manager.on_vote(vote))

    def test_votes_are_bound_to_the_chain(self):
        vote = self._vote(0)
        manager = FinalityManager(self.chain_manager, self.keyring)
        # Votes are signed over the chain ID derived from the genesis block.
        with patch.object(chainid, 'genesis_header_hash', return_value=b'\x99' * 32):
            self.assertFalse(manager.on_vote(vote))

    def test_finality_key_must_match_manifest_keyring(self):
        public, secret = self.keys[0]
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as key_file:
            json.dump({'key_id': 'v0', 'algorithm': 'ed25519',
                       'secret_key': secret.hex()}, key_file)
            path = key_file.name
        try:
            loaded = load_finality_key(path, self.keyring)
            self.assertEqual('v0', loaded['key_id'])
        finally:
            os.unlink(path)

        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as key_file:
            json.dump({'key_id': 'missing', 'algorithm': 'ed25519',
                       'secret_key': secret.hex()}, key_file)
            path = key_file.name
        try:
            with self.assertRaises(FinalityError):
                load_finality_key(path, self.keyring)
        finally:
            os.unlink(path)






    def _certificate(self):
        votes = [self._vote(index) for index in range(3)]
        return build_certificate(1, self.block_one.headerhash, votes, self.keyring)

    def test_certificate_is_canonical_and_verifies(self):
        cert = self._certificate()
        self.assertEqual(['v0', 'v1', 'v2'], [entry['key_id'] for entry in cert['signers']])
        self.assertTrue(verify_certificate(cert, self.keyring, threshold=2))
        self.assertEqual(len(certificate_bytes(cert)), certificate_size(cert))
        self.assertEqual(certificate_id(cert),
                         certificate_id(dict(cert, signers=list(reversed(cert['signers'])))))

    def test_tampered_signature_is_rejected(self):
        cert = self._certificate()
        signature = bytearray(cert['signers'][-1]['signature'])
        signature[0] ^= 0xFF
        cert['signers'][-1]['signature'] = bytes(signature)
        self.assertFalse(verify_certificate(cert, self.keyring, threshold=2, early_exit=False))

    def test_early_exit_stops_at_quorum(self):
        cert = self._certificate()
        signature = bytearray(cert['signers'][-1]['signature'])
        signature[0] ^= 0xFF
        cert['signers'][-1]['signature'] = bytes(signature)
        # The tampered entry sorts last, so a quorum of two is reached first.
        self.assertTrue(verify_certificate(cert, self.keyring, threshold=2, early_exit=True))
        self.assertFalse(verify_certificate(cert, self.keyring, threshold=3, early_exit=True))

    def test_certificate_ignores_votes_for_another_header(self):
        votes = [self._vote(0), self._vote(1, headerhash=b'\x77' * 32)]
        cert = build_certificate(1, self.block_one.headerhash, votes, self.keyring)
        self.assertEqual(['v0'], [entry['key_id'] for entry in cert['signers']])

    def test_attester_vote_is_listed_apart_and_cannot_certify(self):
        """A zero-weight signature is recorded and paid, but never quorum."""
        bonded = 1_000 * 10 ** 9
        weights = {'v0': bonded, 'v1': bonded}
        votes = [self._vote(0), self._vote(2)]
        cert = build_certificate(1, self.block_one.headerhash, votes, self.keyring,
                                 weights=weights)
        self.assertEqual(['v0'], [entry['key_id'] for entry in cert['signers']])
        self.assertEqual(['v2'], [entry['key_id'] for entry in cert['attesters']])
        # v0 holds half the bonded stake: the attester signature does not help.
        self.assertFalse(verify_certificate(cert, self.keyring, stake_weights=weights,
                                            eligible_attesters={'v2'}))
        # A bonded signer brings the certificate to quorum.
        cert = build_certificate(1, self.block_one.headerhash,
                                 [self._vote(0), self._vote(1), self._vote(2)],
                                 self.keyring, weights=weights)
        self.assertTrue(verify_certificate(cert, self.keyring, stake_weights=weights,
                                           eligible_attesters={'v2'}))
        # An attester entry is checked strictly, whatever the quorum.
        self.assertFalse(verify_certificate(cert, self.keyring, stake_weights=weights,
                                            eligible_attesters=set()))
        cert['attesters'][0]['signature'] = b'\x00' * 64
        self.assertFalse(verify_certificate(cert, self.keyring, stake_weights=weights,
                                            eligible_attesters={'v2'}))
        # A key cannot be in both lists.
        cert = build_certificate(1, self.block_one.headerhash,
                                 [self._vote(0), self._vote(1), self._vote(2)],
                                 self.keyring, weights=weights)
        cert['attesters'] = [dict(cert['attesters'][0], key_id='v0')]
        self.assertFalse(verify_certificate(cert, self.keyring, stake_weights=weights,
                                            eligible_attesters={'v0'}))

    def test_certificate_without_matching_votes_raises(self):
        with self.assertRaises(FinalityError):
            build_certificate(1, b'\x00' * 32, [self._vote(0)], self.keyring)

    def test_live_set_can_certify_only_with_the_safety_floor(self):
        # v0 holds half the bonded stake and is offline; v1 and v2 are the live
        # set. Their 2000 of 4000 stake is above one third, so the live rule
        # accepts the certificate, exactly as local finalisation does.
        unit = 10 ** 9
        weights = {'v0': 2000 * unit, 'v1': 1000 * unit, 'v2': 1000 * unit}
        live = {'v1': 1000 * unit, 'v2': 1000 * unit}
        votes = [self._vote(1), self._vote(2)]
        cert = build_certificate(1, self.block_one.headerhash, votes, self.keyring,
                                 weights=weights)
        self.assertFalse(verify_certificate(cert, self.keyring,
                                            stake_weights=weights))
        self.assertTrue(verify_certificate(cert, self.keyring,
                                           stake_weights=weights,
                                           live_weights=live))
        # A live set that signs with less than one third of the full bonded
        # stake cannot certify, however small the live denominator is.
        heavy = {'v0': 10000 * unit, 'v1': 1000 * unit, 'v2': 1000 * unit}
        self.assertFalse(verify_certificate(cert, self.keyring,
                                            stake_weights=heavy,
                                            live_weights=live))
        # Inside the live set the two-thirds rule still applies.
        one_vote = build_certificate(1, self.block_one.headerhash,
                                     [self._vote(1)], self.keyring,
                                     weights=weights)
        self.assertFalse(verify_certificate(one_vote, self.keyring,
                                            stake_weights=weights,
                                            live_weights=live))


    def test_same_height_tip_change_does_not_vote_again(self):
        _, secret = self.keys[0]
        key = {'key_id': 'v0', 'algorithm': 'ed25519', 'secret_key': secret}
        manager = FinalityManager(self.chain_manager, self.keyring, key)
        callback = Mock()
        manager.set_on_equivocation(callback)

        first = manager.vote_tip(self.block_one)
        self.assertIsNotNone(first)
        replacement = Mock()
        replacement.block_number = self.block_one.block_number
        replacement.headerhash = b'\x99' * 32
        self.assertIsNone(manager.vote_tip(replacement))
        callback.assert_not_called()

    def test_restart_reuses_same_vote_and_refuses_a_conflicting_one(self):
        _, secret = self.keys[0]
        key = {'key_id': 'v0', 'algorithm': 'ed25519', 'secret_key': secret}
        self.chain_manager.record_last_vote(self.block_one.block_number,
                                            self.block_one.headerhash)
        manager = FinalityManager(self.chain_manager, self.keyring, key)
        callback = Mock()
        manager.set_on_equivocation(callback)

        # A restart may re-sign the same block it already voted for.
        self.assertIsNotNone(manager.vote_tip(self.block_one))
        self.assertIsNone(manager.vote_tip(self.block_one))
        replacement = Mock()
        replacement.block_number = self.block_one.block_number
        replacement.headerhash = b'\x99' * 32
        self.assertIsNone(manager.vote_tip(replacement))
        self.assertFalse(self.chain_manager.get_equivocated_keys())
        callback.assert_not_called()

    def test_rebroadcastable_votes_include_held_peer_votes(self):
        _, secret = self.keys[0]
        key = {'key_id': 'v0', 'algorithm': 'ed25519', 'secret_key': secret}
        manager = FinalityManager(self.chain_manager, self.keyring, key)
        self.assertIsNotNone(manager.vote_tip(self.block_one))
        manager._first_vote_obj[(self.block_one.block_number, 'v1')] = self._vote(1)
        votes = manager.rebroadcastable_votes()
        self.assertIn('v0', {vote.key_id for vote in votes})
        self.assertIn('v1', {vote.key_id for vote in votes})

    def test_last_vote_is_written_to_finality_json(self):
        path = os.path.join(config.user.qsc_dir, 'finality.json')
        self.chain_manager.record_last_vote(2, self.block_two.headerhash)
        with open(path) as handle:
            data = json.load(handle)
        self.assertEqual(2, data['last_vote_height'])
        self.assertEqual(self.block_two.headerhash.hex(), data['last_vote_hash'])
        self.assertEqual((2, self.block_two.headerhash),
                         self.chain_manager.get_last_vote())


class _FakeHeader(object):
    def __init__(self, state_root=b'', proposer_public_key=b''):
        self.state_root = state_root
        self.proposer_public_key = proposer_public_key


class _FakeBlock(object):
    def __init__(self, number, headerhash, prev_headerhash=b'', state_root=b'',
                 proposer_public_key=b''):
        self.block_number = number
        self.headerhash = headerhash
        self.prev_headerhash = prev_headerhash
        self.blockheader = _FakeHeader(state_root, proposer_public_key)


class _FakeChain(object):
    """Just enough of ChainManager for FinalityManager._try_finalize."""

    def __init__(self, registry, stakes, blocks, height):
        self.height = height
        self._registry = registry
        self._stakes = stakes
        self._blocks = blocks
        self.finalized = (0, b'')

    def get_validator_registry(self):
        return self._registry

    def get_validator_registry_at(self, height):
        return self._registry

    def get_validator_registry_at_hash(self, headerhash):
        return self._registry

    def get_staked_balance_at(self, height, address):
        return self._stakes.get(bytes(address), 0)

    def get_block_by_number(self, number):
        return self._blocks.get(int(number))

    def finalized_height(self):
        return self.finalized[0]

    def set_finalized(self, height, headerhash):
        self.finalized = (int(height), bytes(headerhash))
        return True


class TestLiveSetSafetyFloor(TestCase):
    """The live set may relax the denominator, never the >1/3-of-total floor."""

    STAKE = 10_000 * 10 ** 9
    VALIDATORS = 6

    def _fixture(self, live_key_ids, signer_key_ids):
        from qsc.core import pos
        from qsc.crypto.misc import address_from_pk as pk_to_address
        from qsc.generated import qsc_pb2

        registry = qsc_pb2.ValidatorRegistry()
        keys = {}
        stakes = {}
        for index in range(self.VALIDATORS):
            key_id = 'v%d' % index
            # 64 bytes is the SLH-DSA public-key size, which is what
            # address_from_pk accepts for a stateless PQ key.
            public_key = bytes([index + 1]) * 64
            keys[key_id] = public_key
            entry = registry.entries.add()
            entry.address = pk_to_address(public_key)
            entry.public_key = public_key
            entry.algorithm = 'ed25519'
            entry.key_id = key_id
            stakes[bytes(entry.address)] = self.STAKE

        height = pos.LIVE_SET_ACTIVATION_HEIGHT + pos.LIVE_WINDOW_BLOCKS
        target_hash = b'\xaa' * 32
        blocks = {}
        for number in range(height - pos.LIVE_WINDOW_BLOCKS, height):
            proposer = keys[live_key_ids[(number - height) % len(live_key_ids)]]
            blocks[number] = _FakeBlock(number, b'\x01' * 32,
                                        proposer_public_key=proposer)
        blocks[height] = _FakeBlock(height, target_hash, b'\x02' * 32,
                                    b'\x03' * 32,
                                    proposer_public_key=keys[live_key_ids[0]])

        chain = _FakeChain(registry, stakes, blocks, height)
        manager = FinalityManager(chain, {})
        # Votes arrive through on_vote in production; the quorum arithmetic is
        # what this test exercises, so seed the tallies directly.
        manager._votes[(height, target_hash)] = set(signer_key_ids)
        return manager, chain, height, target_hash

    def test_minority_of_bonded_stake_cannot_finalize_on_the_live_set(self):
        # Two of six bonded validators are live and vote: 20k of 60k stake.
        manager, chain, height, target_hash = self._fixture(['v0', 'v1'], ['v0', 'v1'])
        self.assertFalse(manager._try_finalize(height, target_hash))
        self.assertEqual((0, b''), chain.finalized)

    def test_quorum_above_one_third_of_bonded_stake_still_finalizes(self):
        # A third validator that is not in the live set also signs: 30k of 60k.
        manager, chain, height, target_hash = self._fixture(['v0', 'v1'],
                                                           ['v0', 'v1', 'v2'])
        self.assertTrue(manager._try_finalize(height, target_hash))
        self.assertEqual((height, target_hash), chain.finalized)

    def test_full_bonded_quorum_finalizes_without_the_live_set(self):
        manager, chain, height, target_hash = self._fixture(
            ['v0', 'v1'], ['v0', 'v1', 'v2', 'v3'])
        self.assertTrue(manager._try_finalize(height, target_hash))
        self.assertEqual((height, target_hash), chain.finalized)
