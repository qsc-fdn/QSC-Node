# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Interval snapshot archiving for regular fast-sync checkpoint publishing."""
import os
import tempfile
from unittest import TestCase
from unittest.mock import patch

from qsc.core import config
from qsc.core.ChainManager import ChainManager


class _Block:
    def __init__(self, height, headerhash=b'\x11' * 32):
        self.block_number = height
        self.headerhash = headerhash


class TestCheckpointArchiveInterval(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._saved = {}
        for name in ('qsc_dir', 'checkpoint_archive_interval_blocks',
                     'checkpoint_archive_keep', 'manifest_checkpoints'):
            self._saved[name] = getattr(config.user, name, None)
        config.user.qsc_dir = self.tmp.name
        config.user.checkpoint_archive_interval_blocks = 1000
        config.user.checkpoint_archive_keep = 3
        config.user.manifest_checkpoints = [
            {'height': 2315, 'hash': '22' * 32, 'total_coin_supply': 0}]
        self.manager = ChainManager.__new__(ChainManager)
        self.manager._state = object()

    def tearDown(self):
        for name, value in self._saved.items():
            if value is None:
                if hasattr(config.user, name):
                    delattr(config.user, name)
            else:
                setattr(config.user, name, value)

    def _archive(self, height, headerhash=b'\x11' * 32):
        with patch('qsc.core.state_snapshot.export_snapshot',
                   return_value={'block_number': height}), \
                patch('qsc.core.state_snapshot.write_snapshot_file') as write:
            self.manager._archive_checkpoint_snapshot(
                _Block(height, headerhash))
        return write

    def test_interval_height_archives(self):
        self.assertTrue(self._archive(21000).called)

    def test_non_interval_height_does_not_archive(self):
        self.assertFalse(self._archive(21001).called)

    def test_interval_disabled(self):
        config.user.checkpoint_archive_interval_blocks = 0
        self.assertFalse(self._archive(21000).called)

    def test_configured_checkpoint_requires_pinned_hash(self):
        self.assertFalse(self._archive(2315, b'\x33' * 32).called)
        self.assertTrue(self._archive(2315, bytes.fromhex('22' * 32)).called)

    def test_prune_keeps_newest_and_configured(self):
        directory = os.path.join(self.tmp.name, 'state_snapshots')
        os.makedirs(directory)
        for height in (2315, 18000, 19000, 20000, 21000, 22000):
            with open(os.path.join(directory, '%d.json.zst' % height), 'w'):
                pass
        self.manager._prune_interval_snapshots(directory, {2315: b''})
        self.assertEqual(
            sorted(os.listdir(directory)),
            ['20000.json.zst', '21000.json.zst', '22000.json.zst',
             '2315.json.zst'])
