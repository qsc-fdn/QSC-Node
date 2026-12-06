# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.p2p.block_download import BlockDownloadWindow


class TestBlockDownloadWindow(TestCase):
    def test_requests_are_capped_by_window(self):
        window = BlockDownloadWindow(1, 100, 4)
        self.assertEqual([1, 2, 3, 4], window.requests())
        self.assertEqual(set(), window.outstanding - {1, 2, 3, 4})

    def test_out_of_order_blocks_apply_contiguously(self):
        window = BlockDownloadWindow(1, 5, 10)
        window.requests()
        self.assertTrue(window.receive(3, 'b3'))
        self.assertTrue(window.receive(2, 'b2'))
        self.assertTrue(window.receive(1, 'b1'))
        self.assertEqual(['b1', 'b2', 'b3'], window.ready())
        self.assertEqual(4, window.next_apply)
        self.assertFalse(window.finished)

        self.assertTrue(window.receive(5, 'b5'))
        self.assertTrue(window.receive(4, 'b4'))
        self.assertEqual(['b4', 'b5'], window.ready())
        self.assertTrue(window.finished)

    def test_skip_existing_blocks(self):
        window = BlockDownloadWindow(1, 4, 10)
        window.requests()
        window.skip(1)
        window.skip(2)
        self.assertEqual([], window.ready())
        self.assertFalse(window.finished)
        window.skip(3)
        window.skip(4)
        self.assertEqual([], window.ready())
        self.assertTrue(window.finished)

    def test_rejects_duplicate_and_out_of_range(self):
        window = BlockDownloadWindow(2, 3, 10)
        self.assertFalse(window.receive(1, 'b1'))
        self.assertFalse(window.receive(4, 'b4'))
        self.assertTrue(window.receive(2, 'b2'))
        self.assertFalse(window.receive(2, 'duplicate'))
