# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config, key_rotation


def _bitfield(used: int, size: int = 32) -> list:
    """Bitfield with the lowest ``used`` bits set."""
    fields = []
    for _ in range(size):
        take = min(8, used)
        fields.append(bytes([(1 << take) - 1]))
        used -= take
    return fields


class FakeKey(object):
    def __init__(self, scheme, number_signatures, address=b'\x11' * 32, ots_index=0):
        self.scheme = scheme
        self.number_signatures = number_signatures
        self.address = address
        self.ots_index = ots_index


class TestKeyProfile(TestCase):
    def test_stateless_key_has_no_budget(self):
        profile = key_rotation.profile_from_keypair(FakeKey('ml_dsa_44', None, b'\x22' * 64))
        self.assertFalse(profile.bounded)
        status = key_rotation.ots_status(profile)
        self.assertEqual(key_rotation.UNBOUNDED, status['status'])
        self.assertIsNone(status['remaining'])
        self.assertFalse(key_rotation.rotation_plan(status)['recommended'])

    def test_profile_from_public_key_uses_the_key_not_the_address(self):
        # 64-byte SLH-DSA public key: stateless profile, unbounded.
        profile = key_rotation.profile_from_public_key(b'\x01' * 64)
        self.assertEqual('slh_dsa_sha2_256s', profile.scheme)
        self.assertFalse(profile.bounded)

    def test_unknown_public_key_is_rejected(self):
        with self.assertRaises(ValueError):
            key_rotation.profile_from_public_key(b'\x00' * 7)

    def test_budget_comes_from_the_key_capacity(self):
        profile = key_rotation.KeyProfile('xmss', 256, b'\x33' * 39)
        self.assertEqual(256 - config.RESERVED_OTS_KEYS, key_rotation.usable_keys(profile))

    def test_reserved_keys_can_be_overridden(self):
        profile = key_rotation.KeyProfile('xmss', 256)
        self.assertEqual(252, key_rotation.usable_keys(profile, reserved=4))


class TestOtsStatus(TestCase):
    def setUp(self):
        self.profile = key_rotation.KeyProfile('xmss', 256, b'\x44' * 39)

    def status(self, used, **kwargs):
        return key_rotation.ots_status(self.profile, _bitfield(used), reserved=4, **kwargs)

    def test_healthy_key(self):
        status = self.status(8)
        self.assertEqual(8, status['used'])
        self.assertEqual(252 - 8, status['remaining'])
        self.assertEqual(key_rotation.OK, status['status'])

    def test_near_exhaustion_recommends_rotation(self):
        status = self.status(240)
        self.assertEqual(key_rotation.ROTATE, status['status'])
        plan = key_rotation.rotation_plan(status)
        self.assertTrue(plan['recommended'])
        self.assertIn('tx_transfer_all', ' '.join(plan['steps']))

    def test_reserved_band(self):
        status = self.status(252)
        self.assertEqual(0, status['remaining'])
        self.assertEqual(key_rotation.RESERVE_ONLY, status['status'])
        self.assertTrue(key_rotation.rotation_plan(status)['recommended'])

    def test_fully_spent(self):
        status = self.status(256)
        self.assertEqual(key_rotation.EXHAUSTED, status['status'])
        self.assertTrue(key_rotation.rotation_plan(status)['urgent'])
        self.assertTrue(key_rotation.recovery_plan(status)['blocked'])

    def test_counter_is_used_without_a_bitfield(self):
        status = key_rotation.ots_status(self.profile, [], ots_counter=9, reserved=4)
        self.assertEqual(10, status['used'])

    def test_used_count_is_capped_at_budget(self):
        self.assertEqual(256, key_rotation.count_used_keys(_bitfield(300), 256))


class TestRecovery(TestCase):
    def test_exhausted_with_slave_is_not_blocked(self):
        profile = key_rotation.KeyProfile('xmss', 8)
        status = key_rotation.ots_status(profile, _bitfield(8, 1), reserved=0)
        self.assertEqual(key_rotation.EXHAUSTED, status['status'])
        self.assertFalse(key_rotation.recovery_plan(status, has_slave=True)['blocked'])
        self.assertFalse(key_rotation.recovery_plan(status, sweep_signed=True)['blocked'])

    def test_early_state_needs_no_recovery(self):
        profile = key_rotation.KeyProfile('xmss', 64)
        status = key_rotation.ots_status(profile, _bitfield(2, 8), reserved=4)
        self.assertFalse(key_rotation.recovery_plan(status)['blocked'])
