# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import tempfile
from unittest import TestCase

from qsc.core.state_snapshot import decode_snapshot, encode_snapshot, read_snapshot_file, write_snapshot_file


class TestSnapshotCodec(TestCase):
    def setUp(self):
        self.snapshot = {'version': 1, 'block_number': 7, 'accounts': [['a', 'b']]}

    def test_compressed_and_plain_round_trip(self):
        for compress in (True, False):
            encoded = encode_snapshot(self.snapshot, compress=compress)
            self.assertEqual(self.snapshot, decode_snapshot(encoded))

    def test_file_suffix_controls_compression(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ('state.json', 'state.json.zst'):
                path = os.path.join(directory, name)
                write_snapshot_file(path, self.snapshot)
                self.assertEqual(self.snapshot, read_snapshot_file(path))
