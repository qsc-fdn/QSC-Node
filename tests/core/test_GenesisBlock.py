# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import shutil
import tempfile
from unittest import TestCase

import yaml

from qsc.core import config
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.misc import logger

logger.initialize_default()


class TestGenesisBlock(TestCase):
    def setUp(self):
        self.prev_dir = config.user.qsc_dir
        self.prev_network = config.user.network_type
        self.prev_custom = GenesisBlock.custom_genesis_allowed()
        self.tmp = tempfile.mkdtemp()
        config.user.qsc_dir = self.tmp
        config.user.network_type = 'mainnet'
        GenesisBlock.instance = None
        GenesisBlock.allow_custom_genesis(False)

    def tearDown(self):
        GenesisBlock.instance = None
        GenesisBlock.allow_custom_genesis(self.prev_custom)
        config.user.network_type = self.prev_network
        config.user.qsc_dir = self.prev_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_modified_genesis_is_rejected(self):
        with open(os.path.join(self.tmp, 'genesis.yml'), 'w') as f:
            yaml.safe_dump({'header': {'block_number': 1}}, f)

        with self.assertRaises(ValueError):
            GenesisBlock()

    def test_custom_genesis_requires_explicit_opt_in(self):
        src = os.path.join(os.path.dirname(__file__), '..', 'data', 'core', 'genesis.yml')
        shutil.copy(src, os.path.join(self.tmp, 'genesis.yml'))

        with self.assertRaises(ValueError):
            GenesisBlock()

        GenesisBlock.instance = None
        GenesisBlock.allow_custom_genesis(True)
        genesis = GenesisBlock()
        self.assertTrue(genesis.headerhash)
