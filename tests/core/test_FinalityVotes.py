# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
import os
import tempfile
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.finality import (FinalityError, FinalityManager, load_finality_key,
                               make_vote, quorum_threshold)
from qsc.network_manifest import generate_signing_key
from tests.misc.helper import get_alice_xmss, set_qrl_dir


class TestFinalityVotes(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir_context = set_qrl_dir('no_data')
        self.qsc_dir_context.__enter__()
        self.state = State()
        self.chain_manager = ChainManager(self.state)
        self.genesis = GenesisBlock()
        self.assertTrue(self.chain_manager.load(self.genesis))
        self.alice = get_alice_xmss(4)
        self.block_one = Block.create(config.dev, 1, self.genesis.headerhash,
                                      self.genesis.timestamp, [], self.alice.address,
                                      None, None, base_fee=0)
        self.block_one.set_state_root(
            config.dev, self.chain_manager.compute_block_state_root(self.block_one))
        self.assertTrue(self.chain_manager.add_block(self.block_one))
        self.block_two = Block.create(config.dev, 2, self.block_one.headerhash,
                                      self.block_one.timestamp, [], self.alice.address,
                                      None, None, base_fee=0)
        self.block_two.set_state_root(
            config.dev, self.chain_manager.compute_block_state_root(self.block_two))
        self.assertTrue(self.chain_manager.add_block(self.block_two))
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

    def test_two_of_three_votes_finalize_and_persist(self):
        self.assertEqual(2, quorum_threshold(self.keyring))
        manager = FinalityManager(self.chain_manager, self.keyring)
        self.assertFalse(manager.on_vote(self._vote(0)))
        self.assertEqual(0, self.chain_manager.finalized_height())
        self.assertTrue(manager.on_vote(self._vote(1)))
        self.assertEqual(1, self.chain_manager.finalized_height())
        self.assertTrue(self.chain_manager.is_finalized(1))

        path = os.path.join(config.user.qsc_dir, 'finality.json')
        self.assertTrue(os.path.isfile(path))
        with open(path) as finality_file:
            self.assertEqual({'height': 1, 'hash': self.block_one.headerhash.hex()},
                             json.load(finality_file))

        reloaded = ChainManager(self.state)
        reloaded._load_finality()
        self.assertEqual(1, reloaded.finalized_height())

    def test_wrong_hash_and_forged_votes_are_ignored(self):
        manager = FinalityManager(self.chain_manager, self.keyring)
        self.assertFalse(manager.on_vote(self._vote(0, headerhash=self.block_two.headerhash)))
        self.assertFalse(manager.on_vote(self._vote(1, height=1, headerhash=b'\x11' * 32)))

        outsider_public, outsider_secret = generate_signing_key('ed25519')
        forged = make_vote('v0', 'ed25519', outsider_secret, 1, self.block_one.headerhash)
        self.assertFalse(manager.on_vote(forged))
        self.assertEqual(0, self.chain_manager.finalized_height())

    def test_duplicate_vote_is_not_reverified(self):
        manager = FinalityManager(self.chain_manager, self.keyring)
        self.assertFalse(manager.on_vote(self._vote(0)))
        self.assertFalse(manager.on_vote(self._vote(0)))
        self.assertEqual(1, len(manager._seen_votes))

    def test_malformed_vote_hash_is_rejected(self):
        manager = FinalityManager(self.chain_manager, self.keyring)
        vote = self._vote(0)
        vote.headerhash = b'\x11'
        self.assertFalse(manager.on_vote(vote))

    def test_votes_are_bound_to_the_chain(self):
        vote = self._vote(0)
        manager = FinalityManager(self.chain_manager, self.keyring)
        old_genesis = config.genesis_header_hash
        try:
            config.genesis_header_hash = b'\x99' * 32
            self.assertFalse(manager.on_vote(vote))
        finally:
            config.genesis_header_hash = old_genesis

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


    def test_voting_tip_broadcasts_and_needs_quorum(self):
        _, secret = self.keys[0]
        key = {'key_id': 'v0', 'algorithm': 'ed25519', 'secret_key': secret}
        manager = FinalityManager(self.chain_manager, self.keyring, key)
        broadcast = Mock()
        manager.set_broadcast(broadcast)

        vote = manager.vote_tip(self.block_two)
        self.assertIsNotNone(vote)
        broadcast.assert_called_once_with(vote)
        self.assertEqual(0, self.chain_manager.finalized_height())

        self.assertTrue(manager.on_vote(self._vote(1, height=2,
                                                  headerhash=self.block_two.headerhash)))
        self.assertEqual(2, self.chain_manager.finalized_height())


    def test_equivocating_validator_is_excluded(self):
        manager = FinalityManager(self.chain_manager, self.keyring)
        callback = Mock()
        manager.set_on_equivocation(callback)
        self.assertFalse(manager.on_vote(self._vote(0)))
        self.assertFalse(manager.on_vote(self._vote(0, headerhash=self.block_two.headerhash)))
        callback.assert_called_once()
        self.assertFalse(manager.on_vote(self._vote(1)))
        self.assertEqual(0, self.chain_manager.finalized_height())

        reloaded = ChainManager(self.state)
        reloaded._load_finality()
        self.assertIn('v0', reloaded.get_equivocated_keys())
        self.assertEqual(1, len(reloaded.get_slash_evidence()))
        self.assertFalse(FinalityManager(reloaded, self.keyring).on_vote(self._vote(0)))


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
