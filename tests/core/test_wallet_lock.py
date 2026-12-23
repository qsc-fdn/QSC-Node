# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import tempfile
from unittest import TestCase

from qsc.core.Wallet import Wallet


class TestWalletLock(TestCase):
    def test_save_uses_a_cross_process_lock_file(self):
        if os.name != 'posix':
            self.skipTest('filelock removes the lock file on Windows')
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'wallet.json')
            wallet = Wallet(path)
            wallet.save_wallet(path)
            self.assertTrue(os.path.exists(path + '.lock'))
