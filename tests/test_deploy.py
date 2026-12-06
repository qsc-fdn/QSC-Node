# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import tempfile
from pathlib import Path
from unittest import TestCase

from qsc.deploy import ensure_env, set_testnet


class TestDeployHelpers(TestCase):
    def test_env_creation_and_testnet_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.env.example').write_text('QSC_NETWORK=mainnet\nQSC_MINING_ADDRESS=\n')
            self.assertFalse((root / '.env').exists())
            env = ensure_env(root)
            self.assertTrue(env.exists())
            self.assertIn('QSC_NETWORK=mainnet', env.read_text())
            set_testnet(root)
            self.assertIn('QSC_NETWORK=testnet', env.read_text())
