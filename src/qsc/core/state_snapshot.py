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
from qsc.core.state_commitment import (account_raw_entries, account_value_from_entries,
                                       address_key, build_persistent_tree,
                                       is_committed_address)
from qsc.core.state_tree import SparseMerkleTree

SNAPSHOT_VERSION = 1


def export_snapshot(state, block) -> dict:
    accounts = []
    tree = SparseMerkleTree()
    for key, _ in list(state._db.db):
        if not is_committed_address(key):
            continue
        raw = account_raw_entries(state._db, key)
        value = account_value_from_entries(key, raw)
        tree.update(address_key(key), value)
        accounts.append({
            'address': key.hex(),
            'value': value.hex(),
            'raw': [[k.hex(), v.hex()] for k, v in sorted(raw.items())],
        })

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
