# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import copy
from unittest import TestCase

from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.state_snapshot import (export_snapshot, import_snapshot,
                                     snapshot_page_from_dict, verify_snapshot)
from qsc.core.state_tree import ContentAddressedStateTree
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import set_qrl_dir


class TestStateSnapshot(TestCase):
    def test_export_verify_import_round_trip(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                snapshot = export_snapshot(state, chain_manager.last_block)

                transfer = TransferTransaction.from_pbdata(genesis.transactions[1])
                treasury = transfer.addr_from
                source_balance = OptimizedAddressState.get_optimized_address_state(
                    state, treasury).balance
                self.assertEqual(snapshot['state_root'], verify_snapshot(snapshot).hex())

            GenesisBlock.instance = None
            with set_qrl_dir('no_data'):
                imported = State()
                root = import_snapshot(imported, snapshot)
                self.assertEqual(snapshot['state_root'], root.hex())
                self.assertEqual(source_balance,
                                 OptimizedAddressState.get_optimized_address_state(
                                     imported, treasury).balance)
                self.assertEqual(40_000_000 * 10 ** 9, imported.total_coin_supply)
                proof = ContentAddressedStateTree(imported._db, root=root).prove(
                    __import__('qsc.core.state_tree', fromlist=['address_key']).address_key(treasury))
                self.assertIsNotNone(proof['value'])
        finally:
            GenesisBlock.instance = None

    def test_tampered_snapshot_is_rejected(self):
        GenesisBlock.instance = None
        try:
            with set_qrl_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                snapshot = export_snapshot(state, chain_manager.last_block)
                verify_snapshot(snapshot)

                tampered = copy.deepcopy(snapshot)
                raw = tampered['accounts'][0]['raw']
                key, value = raw[0]
                raw[0] = [key, value[:-2] + ('00' if value[-2:] != '00' else '01')]
                with self.assertRaises(ValueError):
                    verify_snapshot(tampered)

                tampered = copy.deepcopy(snapshot)
                tampered['state_root'] = '00' * 32
                with self.assertRaises(ValueError):
                    verify_snapshot(tampered)
        finally:
            GenesisBlock.instance = None

    def test_snapshot_page_from_dict_serves_registry_on_first_page(self):
        registry = {'raw': 'abcd', 'value': 'ef01'}
        snapshot = {
            'version': 1,
            'header_hash': '11' * 32,
            'block_number': 5,
            'state_root': '22' * 32,
            'total_coin_supply': 0,
            'accounts': [{'address': '33' * 32, 'value': '44', 'raw': []}],
            'validator_registry': registry,
        }
        first = snapshot_page_from_dict(snapshot, b'', 100)
        self.assertEqual(registry['raw'], first['validator_registry'])
        second = snapshot_page_from_dict(snapshot, bytes.fromhex('33' * 32), 100)
        self.assertNotIn('validator_registry', second)
