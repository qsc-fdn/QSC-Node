# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
State snapshot export/import.

A snapshot contains every committed account's canonical V2 value and its raw
state-DB entries at a block's state root. Import verifies every value against
its raw entries and the aggregate Merkle root before writing the state. Snapshots
are currently taken at a node's tip; chain/header bootstrap is the next phase.
"""
import os
from typing import Optional

import orjson
import zstandard as zstd

from qsc.core.misc.fileutils import atomic_write
from qsc.core.state_commitment import (account_raw_entries, account_value_from_entries,
                                       address_key, build_persistent_tree,
                                       is_committed_address)
from qsc.core.state_tree import SparseMerkleTree
from qsc.generated import qsc_pb2

SNAPSHOT_VERSION = 1
SNAPSHOT_SUFFIX = '.json.zst'
LEGACY_SNAPSHOT_SUFFIX = '.json'
ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'


def encode_snapshot(snapshot: dict, compress: bool = True) -> bytes:
    payload = orjson.dumps(snapshot, option=orjson.OPT_SORT_KEYS)
    return zstd.ZstdCompressor().compress(payload) if compress else payload


def decode_snapshot(data: bytes) -> dict:
    if data.startswith(ZSTD_MAGIC):
        data = zstd.ZstdDecompressor().decompress(data)
    return orjson.loads(data)


def write_snapshot_file(path: str, snapshot: dict) -> None:
    atomic_write(path, encode_snapshot(snapshot, compress=path.endswith('.zst')))


def snapshot_path(qsc_dir: str, height: int) -> str:
    directory = os.path.join(qsc_dir, 'state_snapshots')
    compressed = os.path.join(directory, '%d%s' % (height, SNAPSHOT_SUFFIX))
    if os.path.exists(compressed):
        return compressed
    legacy = os.path.join(directory, '%d%s' % (height, LEGACY_SNAPSHOT_SUFFIX))
    return legacy if os.path.exists(legacy) else compressed


def read_snapshot_file(path: str) -> dict:
    with open(path, 'rb') as snapshot_file:
        return decode_snapshot(snapshot_file.read())


def committed_addresses(state) -> list:
    return sorted(key for key, _ in list(state._db.db) if is_committed_address(key))


def snapshot_account(state, address: bytes) -> dict:
    raw = account_raw_entries(state._db, address)
    value = account_value_from_entries(address, raw)
    return {
        'address': bytes(address).hex(),
        'value': value.hex(),
        'raw': [[k.hex(), v.hex()] for k, v in sorted(raw.items())],
    }


def snapshot_page(state, block, after: bytes = b'', limit: int = 100) -> dict:
    addresses = [address for address in committed_addresses(state) if address > bytes(after)]
    page = addresses[:limit]
    return {
        'header_hash': bytes(block.headerhash),
        'block_number': block.block_number,
        'state_root': bytes(block.blockheader.state_root),
        'total_coin_supply': state.total_coin_supply,
        'accounts': [snapshot_account(state, address) for address in page],
        'next_after': page[-1] if len(addresses) > limit else b'',
        'done': len(addresses) <= limit,
    }


def snapshot_page_from_dict(snapshot: dict, after: bytes = b'', limit: int = 100) -> dict:
    accounts = [account for account in snapshot['accounts']
                if bytes.fromhex(account['address']) > bytes(after)]
    page = accounts[:limit]
    return {
        'header_hash': bytes.fromhex(snapshot['header_hash']),
        'block_number': int(snapshot['block_number']),
        'state_root': bytes.fromhex(snapshot['state_root']),
        'total_coin_supply': int(snapshot['total_coin_supply']),
        'accounts': page,
        'next_after': bytes.fromhex(page[-1]['address']) if len(accounts) > limit else b'',
        'done': len(accounts) <= limit,
    }


def export_snapshot(state, block) -> dict:
    accounts = []
    tree = SparseMerkleTree()
    for key in committed_addresses(state):
        account = snapshot_account(state, key)
        value = bytes.fromhex(account['value'])
        tree.update(address_key(key), value)
        accounts.append(account)

    root = tree.root
    header_root = bytes(block.blockheader.state_root)
    if root != header_root:
        raise ValueError('state root does not match the block header')
    return {
        'version': SNAPSHOT_VERSION,
        'header_hash': block.headerhash.hex(),
        'block_number': block.block_number,
        'state_root': root.hex(),
        'total_coin_supply': state.total_coin_supply,
        'accounts': accounts,
    }


def verify_snapshot(snapshot: dict) -> bytes:
    if snapshot.get('version') != SNAPSHOT_VERSION:
        raise ValueError('unsupported snapshot version')
    tree = SparseMerkleTree()
    for entry in snapshot.get('accounts', []):
        address = bytes.fromhex(entry['address'])
        value = bytes.fromhex(entry['value'])
        raw = {bytes.fromhex(key): bytes.fromhex(val) for key, val in entry['raw']}
        if account_value_from_entries(address, raw) != value:
            raise ValueError('account value does not match its raw state')
        tree.update(address_key(address), value)
    root = tree.root
    if root != bytes.fromhex(snapshot['state_root']):
        raise ValueError('snapshot state root mismatch')
    return root


def import_snapshot(state, snapshot: dict, batch=None) -> bytes:
    """Write a verified snapshot into a (preferably empty) state DB."""
    root = verify_snapshot(snapshot)
    for entry in snapshot['accounts']:
        for key, value in entry['raw']:
            state._db.put_raw(bytes.fromhex(key), bytes.fromhex(value), batch)
    state._db.put_raw(b'total_coin_supply',
                      int(snapshot['total_coin_supply']).to_bytes(8, 'big', signed=False),
                      batch)
    state._db.put_raw(b'state_root', root, batch)
    if batch is not None:
        state.write_batch(batch)
    tree = build_persistent_tree(state, state._db, None)
    if tree.root != root:
        raise ValueError('imported state root mismatch')
    return root


def fetch_snapshot(request_fn, header_hash: Optional[bytes] = None, page_size: int = 200) -> dict:
    """Download and verify a snapshot using a function ``request(req) -> resp``."""
    accounts = []
    after = b''
    meta = None
    while True:
        request = qsc_pb2.GetStateSnapshotReq(
            header_hash=bytes(header_hash or b''), after=after, limit=page_size)
        response = request_fn(request)
        current = (bytes(response.header_hash), int(response.block_number),
                   bytes(response.state_root), int(response.total_coin_supply))
        if meta is None:
            meta = current
        elif current != meta:
            raise ValueError('state changed while downloading the snapshot')
        for account in response.accounts:
            accounts.append({
                'address': bytes(account.address).hex(),
                'value': bytes(account.value).hex(),
                'raw': [[bytes(kv.key).hex(), bytes(kv.value).hex()] for kv in account.raw],
            })
        if response.done:
            break
        if not response.next_after:
            raise ValueError('incomplete snapshot page')
        after = bytes(response.next_after)

    snapshot = {
        'version': SNAPSHOT_VERSION,
        'header_hash': meta[0].hex(),
        'block_number': meta[1],
        'state_root': meta[2].hex(),
        'total_coin_supply': meta[3],
        'accounts': accounts,
    }
    verify_snapshot(snapshot)
    return snapshot
