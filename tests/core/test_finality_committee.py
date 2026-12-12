# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (Encoding,
                                                          PublicFormat)

from qsc.core import finality, pos
from qsc.core.ChainManager import ChainManager

HEIGHT = pos.CERTIFICATE_ACTIVATION_HEIGHT + 400
HEADERHASH = bytes(range(32))
BOND = int(pos.MIN_STAKE)


def make_keyring(count, offset=0):
    """A keyring of ``count`` ed25519 validators, cheap to sign with."""
    keyring = {}
    secrets = {}
    for index in range(offset, offset + count):
        key_id = 'validator-%04d' % index
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        keyring[key_id] = {'algorithm': 'ed25519', 'public_key': public.hex()}
        secrets[key_id] = private.private_bytes_raw()
    return keyring, secrets


def equal_weights(keyring, bond=BOND):
    return {key_id: bond for key_id in keyring}


def votes_for(keyring, secrets, key_ids=None, height=HEIGHT, headerhash=HEADERHASH):
    return [finality.make_vote(key_id, 'ed25519', secrets[key_id], height, headerhash)
            for key_id in (key_ids if key_ids is not None else sorted(keyring))]


def quorum_members(committee):
    """Cheapest set of committee members that reaches the slot quorum."""
    need = finality.committee_threshold(committee)
    chosen = []
    covered = 0
    for key_id in sorted(committee, key=lambda key: (-committee[key], key)):
        if covered >= need:
            break
        chosen.append(key_id)
        covered += committee[key_id]
    return chosen


class TestCommitteeSelection(TestCase):
    def test_below_threshold_there_is_no_committee(self):
        keyring, _ = make_keyring(pos.CERTIFICATE_COMMITTEE_THRESHOLD)
        self.assertFalse(finality.committee_applies(keyring, HEIGHT))
        self.assertIsNone(finality.committee_draws(keyring, equal_weights(keyring),
                                                   HEIGHT, HEADERHASH))

    def test_before_activation_there_is_no_committee(self):
        keyring, _ = make_keyring(300)
        early = pos.CERTIFICATE_ACTIVATION_HEIGHT - 1
        self.assertFalse(finality.committee_applies(keyring, early))
        self.assertIsNone(finality.committee_draws(keyring, equal_weights(keyring),
                                                   early, HEADERHASH))

    def test_above_threshold_the_sample_is_bounded(self):
        keyring, _ = make_keyring(300)
        committee = finality.committee_draws(keyring, equal_weights(keyring),
                                             HEIGHT, HEADERHASH)
        self.assertEqual(pos.CERTIFICATE_COMMITTEE_SIZE, sum(committee.values()))
        self.assertLessEqual(len(committee), pos.CERTIFICATE_COMMITTEE_SIZE)
        self.assertTrue(set(committee).issubset(keyring))

    def test_selection_is_deterministic_and_order_independent(self):
        keyring, _ = make_keyring(200)
        weights = equal_weights(keyring)
        shuffled = {key: keyring[key] for key in reversed(sorted(keyring))}
        self.assertEqual(finality.committee_draws(keyring, weights, HEIGHT, HEADERHASH),
                         finality.committee_draws(shuffled, weights, HEIGHT, HEADERHASH))

    def test_a_different_block_gets_a_different_committee(self):
        keyring, _ = make_keyring(200)
        weights = equal_weights(keyring)
        here = finality.committee_draws(keyring, weights, HEIGHT, HEADERHASH)
        there = finality.committee_draws(keyring, weights, HEIGHT, bytes([7]) * 32)
        self.assertNotEqual(set(here), set(there))

    def test_draws_follow_stake_not_key_count(self):
        keyring, _ = make_keyring(300)
        weights = equal_weights(keyring)
        # One whale holds half the bonded stake in a single key; the other 299
        # keys share the rest. A count-based sample would hand the 299 keys
        # almost every slot.
        weights['validator-0000'] = 300 * BOND
        committee = finality.committee_draws(keyring, weights, HEIGHT, HEADERHASH)
        slots = sum(committee.values())
        # The whale holds 300/599 of the stake, so about half the slots, and the
        # draw is binomial with a standard deviation of sqrt(slots)/2. Allow a
        # four-sigma band: a fair draw must not fail because the seed changed.
        # A count-based sample would give the whale almost no slots at all.
        spread = 4 * int((slots ** 0.5) / 2)
        self.assertGreater(committee.get('validator-0000', 0), slots // 2 - spread)
        self.assertLess(committee.get('validator-0000', 0), slots // 2 + spread)

    def test_unbonded_and_unknown_keys_get_no_slots(self):
        keyring, _ = make_keyring(150)
        weights = equal_weights(keyring)
        weights['stranger'] = 10 * BOND
        weights['validator-0001'] = 0
        committee = finality.committee_draws(keyring, weights, HEIGHT, HEADERHASH)
        self.assertNotIn('stranger', committee)
        self.assertNotIn('validator-0001', committee)


class TestCommitteeSeed(TestCase):
    def setUp(self):
        self.keyring, _ = make_keyring(150)
        self.weights = equal_weights(self.keyring)
        manager = ChainManager.__new__(ChainManager)
        manager._certificate_signers = lambda state_hash, height=None: (self.keyring,
                                                                       self.weights)
        self.manager = manager
        self.state = bytes([9]) * 32

    def test_the_certified_hashes_do_not_change_the_committee(self):
        """The draw is seeded by the ancestor, not by the block it certifies.

        A proposer picks its own hash, so a hash-based seed let it retry until
        the committee favoured it. Both forks at one height must draw the same
        committee, and it must equal the draw on the ancestor hash.
        """
        first = self.manager.finality_committee(self.state, HEIGHT, bytes([1]) * 32)
        second = self.manager.finality_committee(self.state, HEIGHT, bytes([2]) * 32)
        self.assertEqual(first, second)
        self.assertEqual(first, finality.committee_draws(self.keyring, self.weights,
                                                         HEIGHT, self.state))


class TestCommitteeCertificate(TestCase):
    def setUp(self):
        self.count = 150
        self.keyring, self.secrets = make_keyring(self.count)
        self.weights = equal_weights(self.keyring)
        self.committee = finality.committee_draws(self.keyring, self.weights,
                                                  HEIGHT, HEADERHASH)
        self.threshold = finality.committee_threshold(self.committee)

    def cert_from(self, key_ids):
        return finality.build_certificate(HEIGHT, HEADERHASH,
                                          votes_for(self.keyring, self.secrets, key_ids),
                                          self.keyring, committee=self.committee)

    def test_a_slot_quorum_verifies(self):
        cert = self.cert_from(quorum_members(self.committee))
        self.assertTrue(finality.verify_certificate(cert, self.keyring,
                                                    stake_weights=self.weights,
                                                    committee=self.committee))

    def test_slots_short_of_the_quorum_fail(self):
        members = quorum_members(self.committee)
        cert = self.cert_from(members[:-1])
        self.assertLess(finality.committee_signed(self.committee, members[:-1]),
                        self.threshold)
        self.assertFalse(finality.verify_certificate(cert, self.keyring,
                                                     stake_weights=self.weights,
                                                     committee=self.committee))

    def test_votes_from_outside_the_committee_are_left_out(self):
        outside = [key_id for key_id in sorted(self.keyring) if key_id not in self.committee]
        self.assertTrue(outside)
        members = quorum_members(self.committee)
        cert = self.cert_from(members + outside[:10])
        self.assertEqual(sorted(members), sorted(entry['key_id'] for entry in cert['signers']))

    def test_a_certificate_for_the_whole_set_is_not_valid_in_committee_mode(self):
        everything = finality.build_certificate(
            HEIGHT, HEADERHASH, votes_for(self.keyring, self.secrets), self.keyring)
        self.assertFalse(finality.verify_certificate(everything, self.keyring,
                                                     stake_weights=self.weights,
                                                     committee=self.committee))

    def test_the_certificate_stops_growing_with_the_validator_set(self):
        small, small_secrets = make_keyring(60)
        small_cert = finality.build_certificate(
            HEIGHT, HEADERHASH, votes_for(small, small_secrets), small)
        big_cert = self.cert_from(quorum_members(self.committee))
        self.assertLess(finality.certificate_size(big_cert),
                        finality.certificate_size(small_cert) * 3)
