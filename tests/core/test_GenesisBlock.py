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

    def _copy_local_genesis(self):
        """Genesis is no longer packaged; seed the data dir like an operator would."""
        src = os.path.join(os.path.dirname(__file__), '..', 'data', 'core', 'genesis.yml')
        shutil.copy(src, os.path.join(self.tmp, 'genesis.yml'))

    def test_modified_genesis_is_rejected(self):
        with open(os.path.join(self.tmp, 'genesis.yml'), 'w') as f:
            yaml.safe_dump({'header': {'block_number': 1}}, f)

        with self.assertRaises(ValueError):
            GenesisBlock()

    def test_custom_genesis_requires_explicit_opt_in(self):
        src = os.path.join(os.path.dirname(__file__), '..', 'data', 'core', 'genesis.yml')
        with open(src) as f:
            data = yaml.safe_load(f)
        # The fixture is an exact copy of the packaged mainnet genesis; an
        # identical override is the same chain and is accepted. Change one
        # header field so this is genuinely a different genesis.
        data['header']['timestampSeconds'] = '1700000000'
        with open(os.path.join(self.tmp, 'genesis.yml'), 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)

        with self.assertRaises(ValueError):
            GenesisBlock()

        GenesisBlock.instance = None
        GenesisBlock.allow_custom_genesis(True)
        genesis = GenesisBlock()
        self.assertTrue(genesis.headerhash)

    def test_genesis_matches_pinned_hash(self):
        config.user.network_type = 'mainnet'
        self._copy_local_genesis()
        genesis = GenesisBlock()
        self.assertEqual(bytes(genesis.headerhash),
                         config.genesis_header_hashes['mainnet'])

    def test_peer_supplied_genesis_is_verified(self):
        from qsc.core.GenesisBlock import _load_block_file
        from qsc.core.genesis_fetch import GenesisFetchError, verify_genesis_block

        src = os.path.join(os.path.dirname(__file__), '..', 'data', 'core', 'genesis.yml')
        verify_genesis_block(_load_block_file(src), 'mainnet')

        # A peer cannot change the allocation: the header hash still matches, so
        # the recomputed state root is what rejects it.
        tampered = _load_block_file(src)
        tampered.genesis_balance[1].staked_balance += 1
        with self.assertRaises(GenesisFetchError):
            verify_genesis_block(tampered, 'mainnet')

    def test_pinned_hash_mismatch_is_rejected(self):
        config.user.network_type = 'mainnet'
        self._copy_local_genesis()
        previous = config.genesis_header_hashes['mainnet']
        config.genesis_header_hashes['mainnet'] = b'\x00' * 32
        try:
            with self.assertRaises(ValueError):
                GenesisBlock()
        finally:
            config.genesis_header_hashes['mainnet'] = previous
