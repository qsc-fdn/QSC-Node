# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Explicit signature-scheme naming in the transaction envelope.

This chain starts with the rule: from genesis a transaction names the scheme it
was signed with, and the id is bound into both the signed bytes and the
transaction hash. There is no legacy transaction to be compatible with, so an
unnamed transaction is rejected at every height.

``SCHEME_TAG_ACTIVATION_HEIGHT`` is still a height-gated constant, so the other
half of the branch -- what happens below the gate -- is tested here by moving the
constant, which is what would happen again if the rule were ever re-scheduled.
"""
from unittest import TestCase
from unittest.mock import patch

from qsc.core import chainid, config, pos
from qsc.core.txs.Transaction import (CODEMAP, TX_SIGNING_DOMAIN, TX_VERSION,
                                      scheme_tag_activation_height)
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa

CHAIN = bytes(range(32))
GATE = pos.SCHEME_TAG_ACTIVATION_HEIGHT
FUTURE_GATE = 10_000_000


def _pair(scheme='ml_dsa_44'):
    return slhdsa.KeyPair.generate(scheme)


def _tx(pair, amount=1):
    tx = TransferTransaction.create([bytes(64)], [amount], None, 0, pair.pk)
    tx._data.nonce = 0
    return tx


class TestSchemeIds(TestCase):
    def test_every_registered_scheme_has_one_id(self):
        self.assertEqual(set(slhdsa.SCHEMES), set(slhdsa.SIGNATURE_TYPES))
        for name in slhdsa.SCHEMES:
            self.assertEqual(name, slhdsa.scheme_from_id(slhdsa.scheme_id(name)))

    def test_ids_are_distinct_and_never_zero(self):
        ids = list(slhdsa.SIGNATURE_TYPES.values())
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(0, ids)

    def test_unnamed_and_unknown_ids_are_not_a_scheme(self):
        self.assertIsNone(slhdsa.scheme_from_id(0))
        unknown = max(slhdsa.SIGNATURE_TYPES.values()) + 1
        self.assertIsNone(slhdsa.scheme_from_id(unknown))
        self.assertIsNone(slhdsa.scheme_from_id(None))

    def test_an_id_must_agree_with_the_public_key(self):
        ml_dsa = _pair('ml_dsa_44').pk
        self.assertEqual('ml_dsa_44', slhdsa.resolve_scheme(ml_dsa, slhdsa.scheme_id('ml_dsa_44')))
        # The key is ML-DSA-44, the tag says SLH-DSA: the tag is a commitment,
        # not a hint, so there is no scheme this pair can be verified under.
        self.assertIsNone(slhdsa.resolve_scheme(ml_dsa, slhdsa.scheme_id('slh_dsa_sha2_256s')))

    def test_an_unnamed_signature_falls_back_to_the_key_length(self):
        slh_pk = _pair('slh_dsa_sha2_256s').pk
        self.assertEqual('slh_dsa_sha2_256s', slhdsa.resolve_scheme(slh_pk, 0))


class TestFromGenesis(TestCase):
    """The rule every transaction on this chain is built under."""

    def test_signing_names_the_scheme_of_the_key(self):
        for scheme in slhdsa.SCHEMES:
            pair = _pair(scheme)
            tx = _tx(pair)
            tx.sign(pair)
            self.assertEqual(slhdsa.scheme_id(scheme), tx.signature_scheme)
            self.assertTrue(tx.validate_or_raise(height=GATE), scheme)

    def test_an_unnamed_transaction_is_rejected_at_every_height(self):
        pair = _pair('ml_dsa_44')
        for height in (0, 1, 3_600, 1_000_000):
            tx = _tx(pair)
            tx.sign(pair, height=height)
            tx.signature_scheme = 0
            with self.assertRaises(ValueError) as caught:
                tx.validate_or_raise(height=height)
            self.assertIn('must name a signature scheme', str(caught.exception))

    def test_an_unknown_id_is_rejected(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = max(slhdsa.SIGNATURE_TYPES.values()) + 1
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=GATE)
        self.assertIn('Unknown signature scheme', str(caught.exception))

    def test_a_scheme_the_key_does_not_belong_to_is_rejected(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = slhdsa.scheme_id('slh_dsa_sha2_256s')
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=GATE)
        self.assertIn('does not match public key', str(caught.exception))

    def test_the_tag_is_part_of_the_signed_bytes(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        signature = tx.signature
        signed_for_44 = tx.get_signable_hash(CHAIN)
        tx.signature_scheme = slhdsa.scheme_id('ml_dsa_65')
        self.assertNotEqual(signed_for_44, tx.get_signable_hash(CHAIN))
        # The signature was made over the first digest, so it cannot be read as
        # a signature for the relabelled transaction.
        self.assertFalse(slhdsa.validate_signature(tx.get_signable_hash(CHAIN),
                                                    signature, pair.pk))

    def test_the_tag_moves_the_transaction_hash(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tagged = tx.generate_txhash(CHAIN)
        tx.signature_scheme = 0
        self.assertNotEqual(tagged, tx.generate_txhash(CHAIN))

    def test_changing_the_nonce_after_signing_invalidates_the_transaction(self):
        # The nonce is committed by the tag, so the miner must not rewrite it
        # after validating (Miner.create_block keeps the two in step).
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.pbdata.nonce = 7
        with self.assertRaises(ValueError):
            tx.validate_or_raise(height=GATE)

    def test_signing_uses_the_key_scheme_not_the_key_length(self):
        ml = _pair('ml_dsa_44')
        slh = _pair('slh_dsa_sha2_256s')
        ml_tx, slh_tx = _tx(ml), _tx(slh)
        ml_tx.sign(ml)
        slh_tx.sign(slh)
        self.assertEqual(slhdsa.scheme_id('ml_dsa_44'), ml_tx.signature_scheme)
        self.assertEqual(slhdsa.scheme_id('slh_dsa_sha2_256s'), slh_tx.signature_scheme)
        self.assertNotEqual(ml_tx.get_signable_hash(CHAIN), slh_tx.get_signable_hash(CHAIN))


@patch('qsc.core.txs.Transaction.scheme_tag_activation_height', return_value=FUTURE_GATE)
class TestBelowTheGate(TestCase):
    """If the rule were ever re-scheduled, this is what a chain without it does."""

    def test_signing_names_no_scheme(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair, height=FUTURE_GATE - 1)
        self.assertEqual(0, tx.signature_scheme)
        self.assertTrue(tx.validate_or_raise(height=FUTURE_GATE - 1))

    def test_the_signed_payload_has_the_envelope_shape(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        # Unnamed: domain, chain id, type, version, nonce, payload hash -- and no
        # scheme id. The version is always present, so an unlucky local switch
        # cannot remove it from the signed bytes.
        expected = (TX_SIGNING_DOMAIN + CHAIN + bytes([CODEMAP[tx.type]]) +
                    TX_VERSION.to_bytes(4, 'big') + bytes(8) + tx._payload_hash(CHAIN))
        self.assertEqual(expected, tx.get_signable_bytes(CHAIN))

    def test_a_tag_is_rejected_before_the_gate(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair, height=FUTURE_GATE - 1)
        tx.signature_scheme = slhdsa.scheme_id('ml_dsa_44')
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=FUTURE_GATE - 1)
        self.assertIn('before activation', str(caught.exception))

    def test_the_hash_does_not_change_when_the_scheme_table_grows(self, _gate):
        # The nameless form hashes payload, signature, key and nonce only; the
        # table gaining an entry cannot move it.
        pair = _pair('slh_dsa_sha2_256s')
        tx = _tx(pair)
        tx.sign(pair)
        before = tx.generate_txhash(CHAIN)
        tx._txhash_key = None
        with patch.dict(slhdsa.SIGNATURE_TYPES, {'ml_dsa_65': 4}):
            self.assertEqual(before, tx.generate_txhash(CHAIN))


class TestActivationConstant(TestCase):
    def test_the_rule_starts_with_the_chain(self):
        # A chain generated from height 0 has no legacy transaction and no
        # wallet running the old client, so there is nothing to gate against.
        self.assertEqual(0, GATE)
        self.assertEqual(GATE, scheme_tag_activation_height())
        self.assertLess(GATE, chainid.next_block_height())

    def test_the_gate_is_not_read_from_user_config(self):
        # A node must derive validity from the block, not from its own file.
        self.assertFalse(hasattr(config.user, 'scheme_tag_activation_height'))
        with patch.object(pos, 'SCHEME_TAG_ACTIVATION_HEIGHT', 42):
            self.assertEqual(42, scheme_tag_activation_height())
