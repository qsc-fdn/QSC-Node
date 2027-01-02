# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Interval snapshot archiving for regular fast-sync checkpoint publishing."""
import os
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch

from qsc.core import config
from qsc.core.ChainManager import ChainManager


class _Block:
    def __init__(self, height, headerhash=b'\x11' * 32,
                 state_root=b'\x22' * 32):
        self.block_number = height
        self.headerhash = headerhash
        self.blockheader = type('Header', (), {'state_root': state_root})()


class _LevelSnapshot:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _FakeInnerDB:
    def __init__(self):
        self.snapshots = []

    def snapshot(self):
        snap = _LevelSnapshot()
        self.snapshots.append(snap)
        return snap


class _FakeDB:
    def __init__(self):
        self.db = _FakeInnerDB()


class _FakeState:
    def __init__(self):
        self._db = _FakeDB()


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
        self.manager._state = _FakeState()

    def tearDown(self):
        self.manager._wait_snapshot_archives(5.0)
        for name, value in self._saved.items():
            if value is None:
                if hasattr(config.user, name):
                    delattr(config.user, name)
            else:
                setattr(config.user, name, value)

    def _archive(self, height, headerhash=b'\x11' * 32, export_hook=None):
        def fake_export(db_snapshot, frozen, path):
            if export_hook is not None:
                export_hook(db_snapshot, frozen, path)

        with patch('qsc.core.state_snapshot.export_snapshot_from_db_snapshot_to_file',
                   side_effect=fake_export) as m_export:
            self.manager._archive_checkpoint_snapshot(
                _Block(height, headerhash))
            self.assertTrue(self.manager._wait_snapshot_archives(5.0))
        return m_export, m_export

    def test_interval_height_archives(self):
        call, _ = self._archive(21000)
        self.assertTrue(call.called)
        filename = call.call_args[0][2]
        self.assertTrue(filename.endswith('21000.snapshot'))

    def test_non_interval_height_does_not_archive(self):
        call, _ = self._archive(21001)
        self.assertFalse(call.called)

    def test_interval_disabled(self):
        config.user.checkpoint_archive_interval_blocks = 0
        call, _ = self._archive(21000)
        self.assertFalse(call.called)

    def test_configured_checkpoint_requires_pinned_hash(self):
        call, _ = self._archive(2315, b'\x33' * 32)
        self.assertFalse(call.called)
        call, _ = self._archive(2315, bytes.fromhex('22' * 32))
        self.assertTrue(call.called)

    def test_archive_runs_off_the_caller_thread(self):
        release = threading.Event()
        calls = []

        def hook(db_snapshot, frozen, path):
            thread_name = threading.current_thread().name
            release.wait(5.0)
            calls.append((thread_name, db_snapshot, frozen, path))

        with patch('qsc.core.state_snapshot.export_snapshot_from_db_snapshot_to_file',
                   side_effect=hook):
            self.manager._archive_checkpoint_snapshot(_Block(21000))
            # The call returned before the worker could finish the export.
            self.assertEqual(calls, [])
            release.set()
            self.assertTrue(self.manager._wait_snapshot_archives(5.0))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 'qsc-snapshot-archive')
        self.assertEqual(calls[0][2].block_number, 21000)
        self.assertEqual(calls[0][2].headerhash, b'\x11' * 32)
        self.assertTrue(calls[0][3].endswith('21000.snapshot'))

    def test_failed_archive_job_is_retried(self):
        calls = []

        def hook(db_snapshot, frozen, path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError('disk busy')

        with patch('qsc.core.state_snapshot.export_snapshot_from_db_snapshot_to_file',
                   side_effect=hook):
            self.manager._archive_checkpoint_snapshot(_Block(21000))
            self.assertTrue(self.manager._wait_snapshot_archives(5.0))
        self.assertEqual(len(calls), 2)

    def test_prune_keeps_newest_and_configured(self):
        directory = os.path.join(self.tmp.name, 'state_snapshots')
        os.makedirs(directory)
        tracked = [18000, 19000, 20000, 21000, 22000]
        for height in [2315] + tracked:
            with open(os.path.join(directory, '%d.snapshot' % height), 'w'):
                pass
        self.manager._write_interval_snapshot_heights(directory, tracked)
        self.manager._prune_interval_snapshots(directory, {2315: b''})
        self.assertEqual(
            sorted(os.listdir(directory)),
            ['20000.snapshot', '21000.snapshot', '22000.snapshot',
             '2315.snapshot', 'interval_snapshots.json'])

    def test_prune_bounds_untracked_snapshots(self):
        directory = os.path.join(self.tmp.name, 'state_snapshots')
        os.makedirs(directory)
        tracked = [18000, 19000, 20000, 21000]
        for height in tracked + [15000, 17000]:
            with open(os.path.join(directory, '%d.snapshot' % height), 'w'):
                pass
        self.manager._write_interval_snapshot_heights(directory, tracked)
        self.manager._prune_interval_snapshots(directory, {})
        names = sorted(os.listdir(directory))
        self.assertNotIn('15000.snapshot', names)
        self.assertNotIn('17000.snapshot', names)
        self.assertNotIn('18000.snapshot', names)
        self.assertIn('19000.snapshot', names)
        self.assertIn('20000.snapshot', names)
        self.assertIn('21000.snapshot', names)

    def test_prune_keeps_at_least_two_when_keep_is_one(self):
        directory = os.path.join(self.tmp.name, 'state_snapshots')
        os.makedirs(directory)
        for height in (19000, 20000):
            with open(os.path.join(directory, '%d.snapshot' % height), 'w'):
                pass
        config.user.checkpoint_archive_keep = 1
        self.manager._write_interval_snapshot_heights(directory, [19000, 20000])
        self.manager._prune_interval_snapshots(directory, {})
        names = sorted(os.listdir(directory))
        self.assertIn('19000.snapshot', names)
        self.assertIn('20000.snapshot', names)
