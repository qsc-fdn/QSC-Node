# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Chain ID derivation and its activation-height rollout."""
from unittest import TestCase
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from qsc.core import chainid, config, pos
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.finality import make_vote, verify_vote_signature, vote_message
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.crypto import slhdsa
from qsc.network_manifest import generate_signing_key
from tests.misc.helper import set_qrl_dir

HEADER = b'\x01' * 32


class TestChainId(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()
        self._activation = config.user.chain_id_activation_height

    def tearDown(self):
        config.user.chain_id_activation_height = self._activation
        chainid.set_height_getter(None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def test_derived_chain_id_comes_from_the_loaded_genesis_block(self):
        genesis = GenesisBlock()
        expected = bytes(config.user.genesis_prev_headerhash) + bytes(genesis.headerhash)
        self.assertEqual(expected, chainid.derived_chain_id())
        self.assertEqual(bytes(config.genesis_header_hash),
                         chainid.legacy_genesis_header_hash())

    def test_activation_height_selects_the_signing_chain_id(self):
        config.user.chain_id_activation_height = 10
        self.assertEqual(chainid.legacy_chain_id(), chainid.signing_chain_id(9))
        self.assertEqual(chainid.derived_chain_id(), chainid.signing_chain_id(10))

    def test_verification_accepts_the_legacy_id_only_before_the_fork(self):
        config.user.chain_id_activation_height = 10
        before = chainid.verification_chain_ids(9)
        self.assertIn(chainid.derived_chain_id(), before)
        self.assertIn(chainid.legacy_chain_id(), before)
        self.assertEqual((chainid.derived_chain_id(),), chainid.verification_chain_ids(10))

    def test_proposer_signature_is_bound_to_the_derived_chain_id(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        key_dict = {'algorithm': 'ml_dsa_44', 'public_key': key.pk, 'secret_key': key.sk}
        config.user.chain_id_activation_height = 0
        signature = pos.sign_header(key_dict, HEADER, chainid.signing_chain_id(5))
        self.assertTrue(pos.verify_header(key.pk, 'ml_dsa_44', HEADER, signature,
                                          chainid.derived_chain_id()))
        # A different chain (legacy constant) cannot verify this signature.
        with patch.object(chainid, 'legacy_genesis_header_hash', return_value=b'\x99' * 32):
            self.assertFalse(pos.verify_header(key.pk, 'ml_dsa_44', HEADER, signature,
                                               chainid.legacy_chain_id()))

    def test_stake_transaction_signs_with_the_chain_id_active_at_inclusion(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        config.user.chain_id_activation_height = 10
        with patch.object(chainid, 'legacy_genesis_header_hash', return_value=b'\x99' * 32):
            tx = StakeTransaction.create(key.pk, 1000, 0)
            tx._data.nonce = 1
            tx.sign(key)  # signed for the next block, which is still pre-fork here
            self.assertTrue(tx.validate(True, 9))
            # At and after the fork height only the derived chain ID verifies.
            self.assertFalse(tx.validate(True, 10))

    def test_stake_transaction_verifies_with_the_derived_id_after_the_fork(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        config.user.chain_id_activation_height = 0
        tx = StakeTransaction.create(key.pk, 1000, 0)
        tx._data.nonce = 1
        tx.sign(key)
        self.assertTrue(tx.validate(True, 5))
        self.assertEqual(tx.txhash, tx.generate_txhash(chainid.derived_chain_id()))

    def test_finality_vote_uses_the_chain_id_of_its_height(self):
        public, secret = generate_signing_key('ed25519')
        config.user.chain_id_activation_height = 10
        # Pre-fork votes are still signed (and accepted) with the legacy ID.
        legacy_vote = make_vote('v0', 'ed25519', secret, 3, HEADER)
        self.assertTrue(verify_vote_signature(public, 'ed25519', 3, HEADER,
                                              legacy_vote.signature))
        config.user.chain_id_activation_height = 0
        vote = make_vote('v0', 'ed25519', secret, 3, HEADER)
        self.assertTrue(verify_vote_signature(public, 'ed25519', 3, HEADER, vote.signature))
        with patch.object(chainid, 'legacy_genesis_header_hash', return_value=b'\x99' * 32):
            legacy_signature = Ed25519PrivateKey.from_private_bytes(secret).sign(
                vote_message(chainid.legacy_chain_id(), 3, HEADER))
            self.assertFalse(verify_vote_signature(public, 'ed25519', 3, HEADER,
                                                   legacy_signature))
