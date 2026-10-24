# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
import os
from unittest import TestCase

import yaml
from google.protobuf.json_format import Parse

from qsc.core import config
from qsc.core.Block import Block
from qsc.generated import qsc_pb2
from qsc.core.misc import logger
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.txs.Transaction import Transaction
from tests.misc.helper import clean_genesis, set_qrl_dir

logger.initialize_default()


class TestGenesisBlock(TestCase):
    def __init__(self, *args, **kwargs):
        super(TestGenesisBlock, self).__init__(*args, **kwargs)

    def test_genesis_block_values(self):
        with clean_genesis():
            gb = GenesisBlock()

            self.assertIsNotNone(gb)
            self.assertEqual(0, gb.block_number)

            self.assertEqual(config.user.genesis_prev_headerhash, gb.prev_headerhash)
            self.assertEqual(1, len(gb.genesis_balance))
