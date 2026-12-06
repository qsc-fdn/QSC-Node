# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Explicit signature-scheme naming in the transaction envelope.

Below pos.SCHEME_TAG_ACTIVATION_HEIGHT the scheme is inferred from the public
key length and a transaction carries no tag, so the encoding, the signed bytes
and the transaction hash are exactly what they were. From that height a
transaction names its scheme, the id is bound into both hashes, and the verifier
believes the id rather than measuring the key.
"""
from unittest import TestCase
from unittest.mock import patch

from qsc.core import chainid, config, pos
from qsc.core.txs.Transaction import (CODEMAP, TX_SIGNING_DOMAIN,
                                      scheme_tag_activation_height)
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa

CHAIN = bytes(range(32))
GATE = pos.SCHEME_TAG_ACTIVATION_HEIGHT
BELOW_GATE = GATE - 1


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

    def test_an_unnamed_transaction_falls_back_to_the_key_length(self):
        slh_pk = _pair('slh_dsa_sha2_256s').pk
        self.assertEqual('slh_dsa_sha2_256s', slhdsa.resolve_scheme(slh_pk, 0))


class TestBeforeActivation(TestCase):
    """Every byte a pre-activation node builds stays what it was."""

    def test_signing_names_no_scheme(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        self.assertEqual(0, tx.signature_scheme)
        self.assertTrue(tx.validate_or_raise(height=BELOW_GATE))

    def test_the_signed_payload_has_the_historical_shape(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        # Unnamed: domain, chain id, type, nonce, payload hash -- and nothing else.
        expected = (TX_SIGNING_DOMAIN + CHAIN + bytes([CODEMAP[tx.type]]) +
                    bytes(8) + tx._payload_hash(CHAIN))
        self.assertEqual(expected, tx.get_signable_bytes(CHAIN))

    def test_a_tag_is_rejected_before_the_gate(self):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = slhdsa.scheme_id('ml_dsa_44')
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=BELOW_GATE)
        self.assertIn('before activation', str(caught.exception))

    def test_the_hash_does_not_change_when_the_scheme_table_grows(self):
        # The nameless form hashes payload, signature, key and nonce only; the
        # table gaining an entry cannot move it.
        pair = _pair('slh_dsa_sha2_256s')
        tx = _tx(pair)
        tx.sign(pair)
        before = tx.generate_txhash(CHAIN)
        tx._txhash_key = None
        with patch.dict(slhdsa.SIGNATURE_TYPES, {'ml_dsa_65': 4}):
            self.assertEqual(before, tx.generate_txhash(CHAIN))


@patch('qsc.core.txs.Transaction.scheme_tag_activation_height', return_value=0)
class TestAfterActivation(TestCase):
    """From the gate the id is required, and it is signed."""

    def test_signing_names_the_scheme_of_the_key(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        self.assertEqual(slhdsa.scheme_id('ml_dsa_44'), tx.signature_scheme)
        self.assertTrue(tx.validate_or_raise(height=GATE))

    def test_every_supported_scheme_signs_and_verifies(self, _gate):
        for scheme in slhdsa.SCHEMES:
            pair = _pair(scheme)
            tx = _tx(pair)
            tx.sign(pair)
            self.assertEqual(slhdsa.scheme_id(scheme), tx.signature_scheme)
            self.assertTrue(tx.validate_or_raise(height=GATE), scheme)

    def test_an_unnamed_transaction_is_rejected(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = 0
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=GATE)
        self.assertIn('must name a signature scheme', str(caught.exception))

    def test_an_unknown_id_is_rejected(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = max(slhdsa.SIGNATURE_TYPES.values()) + 1
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=GATE)
        self.assertIn('Unknown signature scheme', str(caught.exception))

    def test_a_scheme_the_key_does_not_belong_to_is_rejected(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tx.signature_scheme = slhdsa.scheme_id('slh_dsa_sha2_256s')
        tx.update_txhash()
        with self.assertRaises(ValueError) as caught:
            tx.validate_or_raise(height=GATE)
        self.assertIn('does not match public key', str(caught.exception))

    def test_the_tag_is_part_of_the_signed_bytes(self, _gate):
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

    def test_the_tag_moves_the_transaction_hash(self, _gate):
        pair = _pair('ml_dsa_44')
        tx = _tx(pair)
        tx.sign(pair)
        tagged = tx.generate_txhash(CHAIN)
        tx.signature_scheme = 0
        self.assertNotEqual(tagged, tx.generate_txhash(CHAIN))

    def test_signing_uses_the_key_scheme_not_the_key_length(self, _gate):
        # Both keys are named by their id; the id in the envelope is what a
        # verifier reads, so the two transactions are distinct at every level.
        ml = _pair('ml_dsa_44')
        slh = _pair('slh_dsa_sha2_256s')
        ml_tx, slh_tx = _tx(ml), _tx(slh)
        ml_tx.sign(ml)
        slh_tx.sign(slh)
        self.assertEqual(slhdsa.scheme_id('ml_dsa_44'), ml_tx.signature_scheme)
        self.assertEqual(slhdsa.scheme_id('slh_dsa_sha2_256s'), slh_tx.signature_scheme)
        self.assertNotEqual(ml_tx.get_signable_hash(CHAIN), slh_tx.get_signable_hash(CHAIN))


class TestActivationConstant(TestCase):
    def test_the_gate_is_a_protocol_constant_far_ahead(self):
        # Not a local setting: two nodes disagreeing about it would disagree
        # about which transactions are valid. It must stay well above the height
        # the fleet reaches before every wallet in use is upgraded.
        self.assertEqual(GATE, scheme_tag_activation_height())
        self.assertGreater(GATE, pos.CERTIFICATE_ACTIVATION_HEIGHT)
        self.assertGreater(GATE, 1_000_000)

    def test_the_gate_is_not_read_from_user_config(self):
        # A node must derive validity from the block, not from its own file.
        self.assertFalse(hasattr(config.user, 'scheme_tag_activation_height'))
        with patch.object(pos, 'SCHEME_TAG_ACTIVATION_HEIGHT', 42):
            self.assertEqual(42, scheme_tag_activation_height())
