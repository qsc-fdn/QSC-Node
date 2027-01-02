# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Compact binary snapshot files and streaming import for fast sync."""
import copy
import os
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.state_snapshot import (
    SNAPSHOT_BINARY_MAGIC, SnapshotFileImport, export_snapshot,
    fetch_snapshot_to_file, import_snapshot_file, read_snapshot_file,
    recover_snapshot_import, snapshot_page_from_dict, snapshot_page_from_file,
    snapshot_path, verify_snapshot_file, write_snapshot_file)
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import set_qsc_dir


def _genesis_transfer():
    genesis = GenesisBlock()
    return TransferTransaction.from_pbdata(genesis.transactions[1])


class TestStateSnapshotStream(TestCase):
    def _genesis_snapshot(self):
        GenesisBlock.instance = None
        with set_qsc_dir('no_data'):
            state = State()
            chain_manager = ChainManager(state)
            self.assertTrue(chain_manager.load(GenesisBlock()))
            snapshot = export_snapshot(state, chain_manager.last_block)
            transfer = _genesis_transfer()
            treasury = transfer.addr_from
            balance = OptimizedAddressState.get_optimized_address_state(
                state, treasury).balance
        return snapshot, treasury, balance

    def test_binary_file_round_trip_and_magic(self):
        snapshot, _, _ = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, snapshot)
            with open(path, 'rb') as handle:
                self.assertTrue(handle.read(len(SNAPSHOT_BINARY_MAGIC)) == SNAPSHOT_BINARY_MAGIC)
            self.assertEqual(snapshot, read_snapshot_file(path))
            self.assertEqual(bytes.fromhex(snapshot['state_root']),
                             verify_snapshot_file(path))

    def test_tampered_binary_file_is_rejected(self):
        snapshot, _, _ = self._genesis_snapshot()
        tampered = copy.deepcopy(snapshot)
        entry = tampered['accounts'][0]
        key, value = entry['raw'][0]
        entry['raw'][0] = [key, value[:-2] + ('00' if value[-2:] != '00' else '01')]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, tampered)
            with self.assertRaises(ValueError):
                verify_snapshot_file(path)

    def test_streaming_import_file(self):
        snapshot, treasury, balance = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, snapshot)
            GenesisBlock.instance = None
            with set_qsc_dir('no_data'):
                state = State()
                root = import_snapshot_file(
                    state, path, chunk=2,
                    expected_state_root=bytes.fromhex(snapshot['state_root']),
                    expected_header_hash=bytes.fromhex(snapshot['header_hash']),
                    expected_block_number=snapshot['block_number'],
                    expected_total_coin_supply=snapshot['total_coin_supply'])
                self.assertEqual(snapshot['state_root'], root.hex())
                self.assertEqual(
                    balance,
                    OptimizedAddressState.get_optimized_address_state(
                        state, treasury).balance)
                self.assertEqual(40_000_000 * 10 ** 9, state.total_coin_supply)
        GenesisBlock.instance = None

    def test_fetch_snapshot_to_file_streams_pages(self):
        snapshot, _, _ = self._genesis_snapshot()
        accounts = []
        for entry in snapshot['accounts']:
            raw = [SimpleNamespace(key=bytes.fromhex(k), value=bytes.fromhex(v))
                   for k, v in entry['raw']]
            accounts.append(SimpleNamespace(
                address=bytes.fromhex(entry['address']),
                value=bytes.fromhex(entry['value']), raw=raw))
        accounts.sort(key=lambda item: item.address)
        requests = []

        def request_fn(request):
            requests.append(request)
            after = bytes(request.after)
            remaining = [a for a in accounts if a.address > after]
            page = remaining[:request.limit]
            response = SimpleNamespace(
                header_hash=bytes.fromhex(snapshot['header_hash']),
                block_number=snapshot['block_number'],
                state_root=bytes.fromhex(snapshot['state_root']),
                total_coin_supply=snapshot['total_coin_supply'],
                accounts=page,
                next_after=page[-1].address if len(remaining) > request.limit else b'',
                done=len(remaining) <= request.limit,
                validator_registry=bytes.fromhex(snapshot['validator_registry']['raw'])
                if snapshot.get('validator_registry') else b'',
                policy=b'', delegation_book=b'', timelock_set=b'')
            return response

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'stream.snapshot')
            meta = fetch_snapshot_to_file(request_fn, path, header_hash=None,
                                          page_size=2)
            self.assertEqual(meta['block_number'], snapshot['block_number'])
            self.assertEqual(bytes.fromhex(snapshot['state_root']),
                             verify_snapshot_file(path))
            self.assertEqual(snapshot, read_snapshot_file(path))
            self.assertLessEqual(len(requests), (len(accounts) // 2) + 1)

    def test_streaming_export_from_db_snapshot(self):
        from qsc.core.state_snapshot import export_snapshot_from_db_snapshot_to_file
        GenesisBlock.instance = None
        with set_qsc_dir('no_data'):
            state = State()
            chain_manager = ChainManager(state)
            self.assertTrue(chain_manager.load(GenesisBlock()))
            block = chain_manager.last_block
            snapshot = export_snapshot(state, block)
            db_snapshot = state._db.db.snapshot()
            frozen = SimpleNamespace(
                block_number=block.block_number,
                headerhash=bytes(block.headerhash),
                blockheader=SimpleNamespace(
                    state_root=bytes(block.blockheader.state_root)))
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, '7.snapshot')
                export_snapshot_from_db_snapshot_to_file(db_snapshot, frozen, path)
                self.assertEqual(snapshot, read_snapshot_file(path))
                self.assertEqual(bytes.fromhex(snapshot['state_root']),
                                 verify_snapshot_file(path))
        GenesisBlock.instance = None

    def test_snapshot_page_from_file_matches_dict(self):
        snapshot, _, _ = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, snapshot)
            header_hash = bytes.fromhex(snapshot['header_hash'])
            after = b''
            pages = 0
            while True:
                page = snapshot_page_from_file(
                    path, after, 2, expected_header_hash=header_hash)
                expected = snapshot_page_from_dict(snapshot, after, 2)
                self.assertEqual(page, expected)
                pages += 1
                if page['done']:
                    break
                self.assertTrue(page['next_after'])
                after = page['next_after']
            self.assertGreater(pages, 1)
            with self.assertRaises(ValueError):
                snapshot_page_from_file(path, expected_header_hash=b'\x00' * 32)

    def test_file_import_rollback_restores_genesis_state(self):
        GenesisBlock.instance = None
        with set_qsc_dir('no_data'):
            state = State()
            chain_manager = ChainManager(state)
            self.assertTrue(chain_manager.load(GenesisBlock()))
            snapshot = export_snapshot(state, chain_manager.last_block)
            before = {bytes(key): bytes(value)
                      for key, value in state._db.db}
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, '7.snapshot')
                write_snapshot_file(path, snapshot)
                operation = SnapshotFileImport(
                    state, path, replace=True, chunk=2,
                    expected_state_root=bytes.fromhex(snapshot['state_root']),
                    expected_header_hash=bytes.fromhex(snapshot['header_hash']),
                    expected_block_number=snapshot['block_number'],
                    expected_total_coin_supply=snapshot['total_coin_supply'])
                changed = {bytes(key): bytes(value)
                           for key, value in state._db.db}
                self.assertNotEqual(before, changed)
                operation.rollback()
            after = {bytes(key): bytes(value)
                     for key, value in state._db.db}
            self.assertEqual(before, after)
        GenesisBlock.instance = None

    def test_apply_fast_sync_uses_file_path(self):
        from qsc.core.p2p.p2pfactory import P2PFactory
        factory = P2PFactory.__new__(P2PFactory)
        factory._fast_sync_in_progress = True
        factory._chain_manager = SimpleNamespace(height=7)
        factory._fast_sync_failed_peers = set()
        factory._peer_height = lambda peer: 7
        source_peer = SimpleNamespace(
            peer=SimpleNamespace(ip='1.2.3.4'),
            send_get_headerhash_list=lambda height: None)
        block = SimpleNamespace(block_number=7)
        record = {'hash': b'\x01' * 32}
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'snapshot.snapshot')
            with open(path, 'wb') as handle:
                handle.write(b'x')
            with patch('qsc.core.fast_sync.apply_checkpoint_file') as file_apply, \
                    patch('qsc.core.fast_sync.apply_checkpoint') as dict_apply:
                factory._apply_fast_sync(source_peer, block, path, record, [], height=7)
            file_apply.assert_called_once_with(
                factory._chain_manager, block, path, record, [])
            dict_apply.assert_not_called()
            self.assertFalse(os.path.exists(path))

    def test_page_cache_serves_late_pages_without_rescan(self):
        from unittest.mock import patch as mock_patch
        import qsc.core.state_snapshot as state_snapshot
        snapshot, _, _ = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, snapshot)
            header_hash = bytes.fromhex(snapshot['header_hash'])
            first = snapshot_page_from_file(path, b'', 2, expected_header_hash=header_hash)
            self.assertTrue(os.path.exists(path + '.pages'))
            self.assertTrue(os.path.exists(path + '.pages.idx'))
            with mock_patch.object(state_snapshot, '_snapshot_records',
                                   side_effect=AssertionError('file rescanned')):
                page = snapshot_page_from_file(
                    path, first['next_after'], 2, expected_header_hash=header_hash)
            self.assertEqual(page, snapshot_page_from_dict(
                snapshot, first['next_after'], 2))

    def test_apply_checkpoint_file_verifies_once(self):
        from unittest.mock import Mock, patch as mock_patch
        from qsc.core import fast_sync
        block = SimpleNamespace(block_number=7, headerhash=b'\x02' * 32,
                                blockheader=SimpleNamespace(state_root=b'\x03' * 32))
        record = {'total_coin_supply': 40_000_000 * 10 ** 9}
        manager = Mock()
        with mock_patch.object(fast_sync, 'verify_snapshot_file',
                               return_value=b'\x03' * 32) as verify:
            fast_sync.apply_checkpoint_file(manager, block, '/tmp/s.snapshot', record, [])
        verify.assert_called_once()
        manager.bootstrap_from_checkpoint.assert_called_once_with(
            block, '/tmp/s.snapshot', record, prior_blocks=[],
            verified_root=b'\x03' * 32)

    def test_file_import_journal_recovers_after_crash(self):
        GenesisBlock.instance = None
        with set_qsc_dir('no_data'):
            state = State()
            chain_manager = ChainManager(state)
            self.assertTrue(chain_manager.load(GenesisBlock()))
            snapshot = export_snapshot(state, chain_manager.last_block)
            before = {bytes(key): bytes(value)
                      for key, value in state._db.db}
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, '7.snapshot')
                write_snapshot_file(path, snapshot)
                operation = SnapshotFileImport(
                    state, path, replace=True, chunk=2,
                    expected_state_root=bytes.fromhex(snapshot['state_root']),
                    expected_header_hash=bytes.fromhex(snapshot['header_hash']),
                    expected_block_number=snapshot['block_number'],
                    expected_total_coin_supply=snapshot['total_coin_supply'])
                changed = {bytes(key): bytes(value)
                           for key, value in state._db.db}
                self.assertNotEqual(before, changed)
                operation._close_journal_file()
                self.assertTrue(recover_snapshot_import(state))
                self.assertFalse(recover_snapshot_import(state))
            after = {bytes(key): bytes(value)
                     for key, value in state._db.db}
            self.assertEqual(before, after)
        GenesisBlock.instance = None

    def test_corrupt_page_cache_rebuilds(self):
        snapshot, _, _ = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, '7.snapshot')
            write_snapshot_file(path, snapshot)
            header_hash = bytes.fromhex(snapshot['header_hash'])
            first = snapshot_page_from_file(path, b'', 2, expected_header_hash=header_hash)
            cache_path = path + '.pages'
            with open(cache_path, 'rb') as handle:
                data = bytearray(handle.read())
            self.assertGreater(len(data), 25)
            data[24] ^= 0xff
            with open(cache_path, 'wb') as handle:
                handle.write(data)
            page = snapshot_page_from_file(
                path, first['next_after'], 2, expected_header_hash=header_hash)
            self.assertEqual(page, snapshot_page_from_dict(
                snapshot, first['next_after'], 2))

    def test_binary_suffix_leaves_legacy_names_for_downgrade(self):
        snapshot, _, _ = self._genesis_snapshot()
        with tempfile.TemporaryDirectory() as directory:
            legacy = os.path.join(directory, '9.json.zst')
            write_snapshot_file(legacy, snapshot)
            with open(legacy, 'rb') as handle:
                self.assertNotEqual(handle.read(len(SNAPSHOT_BINARY_MAGIC)),
                                    SNAPSHOT_BINARY_MAGIC)
            self.assertEqual(snapshot, read_snapshot_file(legacy))
            binary = os.path.join(directory, '9.snapshot')
            write_snapshot_file(binary, snapshot)
            qsc_dir = os.path.dirname(os.path.join(directory, 'state_snapshots'))
            os.mkdir(os.path.join(directory, 'state_snapshots'))
            os.replace(legacy, os.path.join(directory, 'state_snapshots', '9.json.zst'))
            os.replace(binary, os.path.join(directory, 'state_snapshots', '9.snapshot'))
            self.assertEqual(
                snapshot_path(directory, 9),
                os.path.join(directory, 'state_snapshots', '9.snapshot'))

    def test_packed_field_length_is_capped(self):
        import io
        import struct
        from qsc.core.state_snapshot import MAX_SNAPSHOT_FIELD_BYTES, _read_packed_bytes
        with self.assertRaises(ValueError):
            _read_packed_bytes(io.BytesIO(
                struct.pack('>I', MAX_SNAPSHOT_FIELD_BYTES + 1)))
