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

    def test_certificate_without_matching_votes_raises(self):
        with self.assertRaises(FinalityError):
            build_certificate(1, b'\x00' * 32, [self._vote(0)], self.keyring)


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
