# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core.mining_resources import resolve_mining_thread_count


class TestMiningResources(TestCase):
    def test_explicit_thread_count_is_preserved(self):
        self.assertEqual(6, resolve_mining_thread_count(6, cores=64))

    def test_auto_reserves_half_the_cores(self):
        self.assertEqual(1, resolve_mining_thread_count(0, cores=1))
        self.assertEqual(2, resolve_mining_thread_count(0, cores=4))
        self.assertEqual(4, resolve_mining_thread_count(0, cores=8))

    def test_auto_is_capped(self):
        self.assertEqual(4, resolve_mining_thread_count(0, cores=64))
