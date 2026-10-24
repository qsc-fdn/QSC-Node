# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from types import SimpleNamespace
from unittest import TestCase

from qsc.core import checkpoints as cp
from qsc.core import config

HASH_A = 'aa' * 32
HASH_B = 'bb' * 32


class TestCheckpoints(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    @staticmethod
    def block(number, headerhash):
        return SimpleNamespace(block_number=number, headerhash=bytes.fromhex(headerhash))

    def test_parse_valid_and_case_insensitive(self):
        parsed = cp.parse_checkpoints([{'height': 10, 'hash': HASH_A.upper()}])
        self.assertEqual({10: bytes.fromhex(HASH_A)}, parsed)

    def test_parse_rejects_bad_values(self):
        bad = [
            [{'height': -1, 'hash': HASH_A}],
            [{'height': '10', 'hash': HASH_A}],
            [{'height': True, 'hash': HASH_A}],
            [{'height': 10, 'hash': 'ab'}],
            [{'height': 10, 'hash': 'zz' * 32}],
            [{'height': 10, 'hash': HASH_A}, {'height': 10, 'hash': HASH_B}],
            ['not-an-object'],
            'not-a-list',
        ]
        for value in bad:
            with self.assertRaises(cp.CheckpointError):
                cp.parse_checkpoints(value)

    def test_configured_checkpoints_from_manifest(self):
        config.user.manifest_checkpoints = [{'height': 10, 'hash': HASH_A}]
        self.assertEqual({10: bytes.fromhex(HASH_A)}, cp.configured_checkpoints())

    def test_verify_block(self):
        checkpoints = {10: bytes.fromhex(HASH_A)}
        cp.verify_block(self.block(10, HASH_A), checkpoints)
        cp.verify_block(self.block(11, HASH_B), checkpoints)
        with self.assertRaises(cp.CheckpointError):
            cp.verify_block(self.block(10, HASH_B), checkpoints)

    def test_verify_block_uses_config_when_present(self):
        config.user.manifest_checkpoints = [{'height': 10, 'hash': HASH_A}]
        cp.verify_block(self.block(10, HASH_A))
        with self.assertRaises(cp.CheckpointError):
            cp.verify_block(self.block(10, HASH_B))
