# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import copy
from unittest import TestCase

from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.state_snapshot import (export_snapshot, import_snapshot,
                                     snapshot_page_from_dict, verify_snapshot)
from qsc.core.state_tree import ContentAddressedStateTree
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import set_qsc_dir


class TestStateSnapshot(TestCase):
    def test_export_verify_import_round_trip(self):
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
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
            with set_qsc_dir('no_data'):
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
            with set_qsc_dir('no_data'):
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

                tampered = copy.deepcopy(snapshot)
                address = bytes.fromhex(tampered['accounts'][0]['address'])
                tampered['accounts'][0]['raw'].append(
                    [(b'p_tx_hash_' + address + b'_0').hex(), '00'])
                with self.assertRaises(ValueError):
                    verify_snapshot(tampered)

                tampered = copy.deepcopy(snapshot)
                tampered['total_coin_supply'] += 1
                with self.assertRaises(ValueError):
                    verify_snapshot(tampered,
                                    expected_total_coin_supply=snapshot['total_coin_supply'])

                tampered = copy.deepcopy(snapshot)
                tampered['total_coin_supply'] = None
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


class TestSnapshotWithLocksAndDelegations(TestCase):
    """A snapshot carries the lock set and the delegation book, and rebuilds
    the per-lock committed leaves on import."""

    def test_locks_and_delegations_survive_a_round_trip(self):
        from qsc.core import delegation, timelock
        from qsc.core import state_commitment as sc
        from qsc.generated import qsc_pb2

        sender = b'\x01' * 64
        beneficiary = b'\x02' * 64
        validator = b'\x03' * 64
        lock_id = b'\x07' * 32

        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                state = State()
                chain_manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))

                locks = qsc_pb2.TimelockSet()
                self.assertTrue(timelock.add(locks, lock_id, sender, beneficiary,
                                             timelock.escrow_address(lock_id),
                                             5000, 10, 20))
                book = qsc_pb2.DelegationBook()
                self.assertTrue(delegation.add(book, sender, validator, 700))

                batch = state.batch
                state.put_timelock_set(locks, batch)
                state.put_delegation_book(book, batch)
                state.write_batch(batch)

                # A round-tripped copy, not deepcopy(): the header wrapper has
                # to point at the same protobuf header that gets the new root.
                block = Block.deserialize(genesis.serialize())
                block.pbdata.header.state_root = sc.state_root_from_state(state)
                snapshot = export_snapshot(state, block)
                self.assertEqual(snapshot['state_root'],
                                 verify_snapshot(snapshot).hex())
                self.assertIsNotNone(snapshot.get('timelock_set'))
                self.assertIsNotNone(snapshot.get('delegation_book'))

            GenesisBlock.instance = None
            with set_qsc_dir('no_data'):
                imported = State()
                root = import_snapshot(imported, snapshot)
                self.assertEqual(snapshot['state_root'], root.hex())

                imported_locks = imported.get_timelock_set()
                self.assertEqual(1, len(imported_locks.records))
                self.assertEqual(5000, imported_locks.records[0].amount)
                imported_book = imported.get_delegation_book()
                self.assertEqual(700, delegation.amount_of(imported_book, sender, validator))
                # The rebuilt state commits the same leaves it was given.
                self.assertEqual(root, sc.state_root_from_state(imported))
                # A second import into a non-empty state is refused.
                with self.assertRaises(ValueError):
                    import_snapshot(imported, snapshot)
        finally:
            GenesisBlock.instance = None
