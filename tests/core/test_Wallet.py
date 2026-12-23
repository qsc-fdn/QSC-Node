# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

import os
import tempfile


from qsc.core.Wallet import Wallet
from qsc.core.misc import logger
from qsc.core.misc.fileutils import atomic_write
from tests.misc.helper import set_qsc_dir

logger.initialize_default()


class TestWalletVer0(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestWalletVer0, self).__init__(*args, **kwargs)

    def test_init(self):
        with set_qsc_dir("wallet_ver0"):
            wallet = Wallet()
            self.assertIsNotNone(wallet)







class TestWallet(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestWallet, self).__init__(*args, **kwargs)













class TestAtomicWalletWrite(TestCase):
    def test_atomic_write_replaces_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'wallet.json')
            with open(target, 'wb') as outfile:
                outfile.write(b'old-content')

            atomic_write(target, b'new-content')

            with open(target, 'rb') as infile:
                self.assertEqual(b'new-content', infile.read())
            # no temporary files left behind
            self.assertEqual(['wallet.json'], sorted(os.listdir(tmp)))

    def test_atomic_write_preserves_existing_mode(self):
        if os.name != 'posix':
            self.skipTest('Windows has no POSIX file modes')
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'wallet.json')
            with open(target, 'wb') as outfile:
                outfile.write(b'old-content')
            os.chmod(target, 0o640)

            atomic_write(target, b'new-content')

            self.assertEqual(0o640, os.stat(target).st_mode & 0o777)

    def test_atomic_write_creates_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'nested', 'wallet.json')
            atomic_write(target, b'created')
            with open(target, 'rb') as infile:
                self.assertEqual(b'created', infile.read())

