# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from unittest import TestCase

from qsc.core import config


class TestStateSnapshotAPI(TestCase):
    def tearDown(self):
        if hasattr(config.user, 'manifest_checkpoints'):
            delattr(config.user, 'manifest_checkpoints')



