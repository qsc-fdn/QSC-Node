# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config
from qsc.core.fast_sync import checkpoint_for_height, fast_sync_server


class TestFastSync(TestCase):
    def _set_checkpoints(self, entries):
        config.user.manifest_checkpoints = entries

    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')

    def _record(self, height, with_metadata=True):
        entry = {'height': height, 'hash': '11' * 32, 'total_coin_supply': 0}
        if with_metadata:
            entry['block_difficulty'] = '22' * 32
            entry['cumulative_difficulty'] = '33' * 32
        return entry



    def test_checkpoint_for_height_none(self):
        self._set_checkpoints([])
        self.assertIsNone(checkpoint_for_height(2000))

    def test_checkpoint_for_height_pos_requires_no_metadata(self):
        previous = config.user.pos_enabled
        config.user.pos_enabled = True
        self.addCleanup(setattr, config.user, 'pos_enabled', previous)
        self._set_checkpoints([self._record(100, with_metadata=False)])
        result = checkpoint_for_height(2000)
        self.assertIsNotNone(result)
        self.assertEqual(100, result[0])

    def test_checkpoint_without_supply_is_not_used_for_fast_sync(self):
        self._set_checkpoints([{'height': 100, 'hash': '11' * 32}])
        self.assertIsNone(checkpoint_for_height(2000))

    def test_fast_sync_server(self):
        previous = config.user.fast_sync_peer_api_port
        try:
            config.user.fast_sync_peer_api_port = 19009
            self.assertEqual('127.0.0.1:19009', fast_sync_server('127.0.0.1'))
        finally:
            config.user.fast_sync_peer_api_port = previous
