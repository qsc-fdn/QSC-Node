# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
State snapshot export/import.

A snapshot contains every committed account's canonical V3 value and its raw
state-DB entries at a block's state root. Import verifies every value against
its raw entries and the aggregate Merkle root before writing the state. Snapshots
are currently taken at a node's tip; chain/header bootstrap is the next phase.
"""
import io
import json
import os
from typing import Optional

import zstandard as zstd

from qsc.core.misc.fileutils import atomic_write
from qsc.core.state_commitment import (AUX_PREFIXES, UNCOMMITTED_AUX_PREFIXES,
                                       account_raw_entries, account_value_from_entries,
                                       address_key, is_committed_address)
from qsc.core.state_tree import ContentAddressedStateTree, SparseMerkleTree
from qsc.core.delegation import (DELEGATION_BOOK_ADDRESS, DELEGATION_BOOK_ADDRESS_KECCAK,
                                 book_from_value, book_value, delegation_book_address_at)
from qsc.core.policy import (POLICY_ADDRESS, POLICY_ADDRESS_KECCAK, policy_address_at,
                             policy_from_value, policy_value)
from qsc.core import timelock
from qsc.core.validator_registry import (POS_REGISTRY_ADDRESS,
                                         POS_REGISTRY_ADDRESS_KECCAK, registry_address_at,
                                         registry_from_value, registry_value)
from qsc.generated import qsc_pb2

SNAPSHOT_VERSION = 2
SUPPORTED_SNAPSHOT_VERSIONS = (1, 2)
SNAPSHOT_SUFFIX = '.json.zst'
LEGACY_SNAPSHOT_SUFFIX = '.json'
ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
MAX_SNAPSHOT_PAGES = 200_000
MAX_SNAPSHOT_ACCOUNTS = 20_000_000
MAX_SNAPSHOT_RAW_ENTRIES = 4096
MAX_SNAPSHOT_RAW_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_DECOMPRESSED_BYTES = 512 * 1024 * 1024


def encode_snapshot(snapshot: dict, compress: bool = True) -> bytes:
    payload = json.dumps(snapshot, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return zstd.ZstdCompressor().compress(payload) if compress else payload


def decode_snapshot(data: bytes) -> dict:
    if data.startswith(ZSTD_MAGIC):
        decompressor = zstd.ZstdDecompressor()
        chunks = []
        total = 0
        with decompressor.stream_reader(io.BytesIO(data)) as reader:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SNAPSHOT_DECOMPRESSED_BYTES:
                    raise ValueError('decompressed snapshot exceeds size limit')
                chunks.append(chunk)
        data = b''.join(chunks)
    return json.loads(data)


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
    return sorted(key for key, _ in list(state._db.db) if is_committed_account(key))


def is_committed_account(address) -> bool:
    """True for committed spendable accounts (excludes reserved markers)."""
    return (is_committed_address(address)
            and bytes(address) not in (POS_REGISTRY_ADDRESS, POLICY_ADDRESS,
                                       DELEGATION_BOOK_ADDRESS,
                                       POS_REGISTRY_ADDRESS_KECCAK, POLICY_ADDRESS_KECCAK,
                                       DELEGATION_BOOK_ADDRESS_KECCAK))


def _registry_snapshot(state) -> Optional[dict]:
    """Committed registry value and raw bytes, or None when the registry is empty."""
    try:
        raw = bytes(state._db.get_raw(POS_REGISTRY_ADDRESS))
    except KeyError:
        return None
    reg = registry_from_value(raw)
    if len(reg.entries) == 0:
        return None
    return {'raw': raw.hex(), 'value': registry_value(reg).hex()}


def _delegation_snapshot(state) -> Optional[dict]:
    """Committed delegation book and its raw bytes, or None when nobody delegates."""
    try:
        raw = bytes(state._db.get_raw(DELEGATION_BOOK_ADDRESS))
    except KeyError:
        return None
    book = book_from_value(raw)
    if len(book.entries) == 0:
        return None
    return {'raw': raw.hex(), 'value': book_value(book).hex()}


def _timelock_snapshot(state) -> Optional[dict]:
    """Outstanding locks in their bulk form, or None when nothing is locked.

    Each lock has its own committed leaf, so there is no single leaf to copy:
    the snapshot carries the set and the importer rebuilds the leaves.
    """
    locks = state.get_timelock_set()
    if len(locks.records) == 0:
        return None
    return {'raw': timelock.set_value(locks).hex()}


def _policy_snapshot(state) -> Optional[dict]:
    """Committed policy leaf, or None when no record has ever been written."""
    try:
        raw = bytes(state._db.get_raw(POLICY_ADDRESS))
    except KeyError:
        return None
    record = policy_from_value(raw)
    if not (record.revision or len(record.active) or len(record.scheduled)):
        return None
    return {'raw': raw.hex(), 'value': policy_value(record).hex()}


def _committed_account_raw(address: bytes, raw: dict) -> dict:
    address = bytes(address)
    return {bytes(key): bytes(value) for key, value in raw.items()
            if bytes(key) == address
            or not any(bytes(key).startswith(prefix) for prefix in UNCOMMITTED_AUX_PREFIXES)}


def snapshot_account(state, address: bytes) -> dict:
    raw = _committed_account_raw(address, account_raw_entries(state._db, address))
    value = account_value_from_entries(address, raw)
    return {
        'address': bytes(address).hex(),
        'value': value.hex(),
        'raw': [[k.hex(), v.hex()] for k, v in sorted(raw.items())],
    }


def snapshot_page(state, block, after: bytes = b'', limit: int = 100) -> dict:
    after = bytes(after)
    page = []
    # LevelDB keys are ordered. Start at the previous page boundary and stop
    # after limit+1 committed addresses instead of materializing every account
    # for every page.
    for key, _ in state._db.db.iterator(start=after):
        if key <= after or not is_committed_account(key):
            continue
        page.append(key)
        if len(page) > limit:
            break
    done = len(page) <= limit
    page = page[:limit]
    result = {
        'header_hash': bytes(block.headerhash),
        'block_number': block.block_number,
        'state_root': bytes(block.blockheader.state_root),
        'total_coin_supply': state.total_coin_supply,
        'accounts': [snapshot_account(state, address) for address in page],
        'next_after': page[-1] if not done and page else b'',
        'done': done,
    }
    if not after:
        registry = _registry_snapshot(state)
        result['validator_registry'] = registry['raw'] if registry else None
        policy_snapshot = _policy_snapshot(state)
        result['policy'] = policy_snapshot['raw'] if policy_snapshot else None
        delegation = _delegation_snapshot(state)
        result['delegation_book'] = delegation['raw'] if delegation else None
        locks = _timelock_snapshot(state)
        result['timelock_set'] = locks['raw'] if locks else None
    return result


def snapshot_page_from_dict(snapshot: dict, after: bytes = b'', limit: int = 100) -> dict:
    accounts = [account for account in snapshot['accounts']
                if bytes.fromhex(account['address']) > bytes(after)]
    page = accounts[:limit]
    result = {
        'header_hash': bytes.fromhex(snapshot['header_hash']),
        'block_number': int(snapshot['block_number']),
        'state_root': bytes.fromhex(snapshot['state_root']),
        'total_coin_supply': int(snapshot['total_coin_supply']),
        'accounts': page,
        'next_after': bytes.fromhex(page[-1]['address']) if len(accounts) > limit else b'',
        'done': len(accounts) <= limit,
    }
    if not after and snapshot.get('validator_registry'):
        result['validator_registry'] = snapshot['validator_registry']['raw']
    if not after and snapshot.get('policy'):
        result['policy'] = snapshot['policy']['raw']
    if not after and snapshot.get('delegation_book'):
        result['delegation_book'] = snapshot['delegation_book']['raw']
    if not after and snapshot.get('timelock_set'):
        result['timelock_set'] = snapshot['timelock_set']['raw']
    return result


def export_snapshot(state, block) -> dict:
    accounts = []
    height = int(block.block_number)
    tree = SparseMerkleTree(height=height)
    for key in committed_addresses(state):
        account = snapshot_account(state, key)
        value = bytes.fromhex(account['value'])
        tree.update(address_key(key, height=height), value)
        accounts.append(account)

    registry = _registry_snapshot(state)
    snapshot = {
        'version': SNAPSHOT_VERSION,
        'header_hash': block.headerhash.hex(),
        'block_number': block.block_number,
        'state_root': '',
        'total_coin_supply': state.total_coin_supply,
        'accounts': accounts,
    }
    if registry is not None:
        tree.update(address_key(registry_address_at(height), height=height),
                    bytes.fromhex(registry['value']))
        snapshot['validator_registry'] = registry

    policy_snapshot = _policy_snapshot(state)
    if policy_snapshot is not None:
        tree.update(address_key(policy_address_at(height), height=height),
                    bytes.fromhex(policy_snapshot['value']))
        snapshot['policy'] = policy_snapshot

    delegation = _delegation_snapshot(state)
    if delegation is not None:
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    bytes.fromhex(delegation['value']))
        snapshot['delegation_book'] = delegation

    locks = _timelock_snapshot(state)
    if locks is not None:
        for record in timelock.set_from_value(bytes.fromhex(locks['raw'])).records:
            tree.update(timelock.entry_key(record.timelock, height=height),
                        timelock.entry_value(record))
        snapshot['timelock_set'] = locks

    root = tree.root
    header_root = bytes(block.blockheader.state_root)
    if root != header_root:
        raise ValueError('state root does not match the block header')
    snapshot['state_root'] = root.hex()
    return snapshot


def _validate_account_raw(address: bytes, raw: dict) -> None:
    """Reject raw rows that do not belong to this committed account."""
    address = bytes(address)
    if address not in raw:
        raise ValueError('snapshot account has no primary record')
    if len(raw) > MAX_SNAPSHOT_RAW_ENTRIES:
        raise ValueError('snapshot account has too many raw entries')
    size = 0
    for key, value in raw.items():
        size += len(key) + len(value)
        if size > MAX_SNAPSHOT_RAW_BYTES:
            raise ValueError('snapshot account raw state is too large')
        if key == address:
            continue
        allowed = False
        for prefix in AUX_PREFIXES:
            if prefix in UNCOMMITTED_AUX_PREFIXES:
                continue
            if key.startswith(prefix + address + b'_'):
                allowed = True
                break
        if not allowed:
            raise ValueError('snapshot account contains a disallowed raw key')


def verify_snapshot(snapshot: dict, expected_state_root: Optional[bytes] = None,
                    expected_header_hash: Optional[bytes] = None,
                    expected_block_number: Optional[int] = None,
                    expected_total_coin_supply: Optional[int] = None) -> bytes:
    if snapshot.get('version') not in SUPPORTED_SNAPSHOT_VERSIONS:
        raise ValueError('unsupported snapshot version')
    height = int(snapshot.get('block_number', 0) or 0)
    if height < 0:
        raise ValueError('invalid snapshot block number')
    supply = snapshot.get('total_coin_supply')
    if isinstance(supply, bool) or not isinstance(supply, int) or supply < 0:
        raise ValueError('snapshot total supply is missing or invalid')
    if expected_block_number is not None and int(height) != int(expected_block_number):
        raise ValueError('snapshot block number does not match the checkpoint')
    header_hash = bytes.fromhex(snapshot['header_hash'])
    if expected_header_hash is not None and header_hash != bytes(expected_header_hash):
        raise ValueError('snapshot header hash does not match the checkpoint')
    if expected_total_coin_supply is None:
        # If this snapshot names a configured signed checkpoint, bind its
        # supply to the checkpoint metadata too.
        from qsc.core.checkpoints import CheckpointError, configured_checkpoint_records
        try:
            records = configured_checkpoint_records()
        except CheckpointError:
            records = {}
        for record in records.values():
            if bytes(record.get('hash') or b'') == header_hash \
                    and record.get('total_coin_supply') is not None:
                expected_total_coin_supply = record['total_coin_supply']
                break
    if expected_total_coin_supply is not None \
            and int(supply) != int(expected_total_coin_supply):
        raise ValueError('snapshot total supply does not match the checkpoint')
    accounts = snapshot.get('accounts')
    if not isinstance(accounts, list) or len(accounts) > MAX_SNAPSHOT_ACCOUNTS:
        raise ValueError('invalid snapshot account list')
    tree = SparseMerkleTree(height=height)
    seen = set()
    for entry in accounts:
        address = bytes.fromhex(entry['address'])
        if address in seen:
            raise ValueError('duplicate account in snapshot')
        seen.add(address)
        value = bytes.fromhex(entry['value'])
        try:
            raw = {bytes.fromhex(key): bytes.fromhex(val) for key, val in entry['raw']}
        except (TypeError, ValueError):
            raise ValueError('malformed raw account state in snapshot')
        _validate_account_raw(address, raw)
        try:
            computed_value = account_value_from_entries(address, raw)
        except Exception:
            raise ValueError('account raw state is malformed')
        if computed_value != value:
            raise ValueError('account value does not match its raw state')
        tree.update(address_key(address, height=height), value)
    registry = snapshot.get('validator_registry')
    if registry is not None:
        registry_raw = bytes.fromhex(registry['raw'])
        reg = registry_from_value(registry_raw)
        if len(reg.entries) == 0:
            raise ValueError('empty validator registry in snapshot')
        if registry_value(reg).hex() != registry['value']:
            raise ValueError('validator registry value mismatch')
        tree.update(address_key(registry_address_at(height), height=height),
                    bytes.fromhex(registry['value']))
    policy_snapshot = snapshot.get('policy')
    if policy_snapshot is not None:
        record = policy_from_value(bytes.fromhex(policy_snapshot['raw']))
        if not (record.revision or len(record.active) or len(record.scheduled)):
            raise ValueError('empty policy record in snapshot')
        if policy_value(record).hex() != policy_snapshot['value']:
            raise ValueError('policy value mismatch')
        tree.update(address_key(policy_address_at(height), height=height),
                    bytes.fromhex(policy_snapshot['value']))
    delegation = snapshot.get('delegation_book')
    if delegation is not None:
        book = book_from_value(bytes.fromhex(delegation['raw']))
        if len(book.entries) == 0:
            raise ValueError('empty delegation book in snapshot')
        if book_value(book).hex() != delegation['value']:
            raise ValueError('delegation book value mismatch')
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    bytes.fromhex(delegation['value']))
    locks = snapshot.get('timelock_set')
    if locks is not None:
        lock_set = timelock.set_from_value(bytes.fromhex(locks['raw']))
        if len(lock_set.records) == 0:
            raise ValueError('empty timelock set in snapshot')
        for record in lock_set.records:
            tree.update(timelock.entry_key(record.timelock, height=height),
                        timelock.entry_value(record))
    root = tree.root
    state_root = bytes.fromhex(snapshot['state_root'])
    if expected_state_root is not None and state_root != bytes(expected_state_root):
        raise ValueError('snapshot state root does not match the checkpoint')
    if root != state_root:
        raise ValueError('snapshot state root mismatch')
    return root


def _state_is_empty(state) -> bool:
    if int(state.get_mainchain_height()) >= 0:
        return False
    for key, _ in state._db.db:
        if bytes(key) not in (b'state_version', b'upgrade_schedule'):
            return False
    return True


def import_snapshot(state, snapshot: dict, batch=None, expected_state_root: Optional[bytes] = None,
                    expected_header_hash: Optional[bytes] = None, expected_block_number: Optional[int] = None,
                    expected_total_coin_supply: Optional[int] = None, replace: bool = False) -> bytes:
    """Write a verified snapshot into an empty (or genesis-only) state DB.

    Verification runs before any write. The snapshot rows and the state-tree
    nodes are queued in one LevelDB batch; if a caller supplies the batch it
    owns the commit, otherwise this call commits it only after the root check
    passes. With ``replace`` a genesis-only state is cleared in the same batch,
    so an authenticated checkpoint can replace a normally loaded genesis state
    atomically. A failure leaves the database unchanged.
    """
    if replace:
        if int(state.get_mainchain_height()) > 0:
            raise ValueError('snapshot replace needs a genesis-only state DB')
    elif not _state_is_empty(state):
        raise ValueError('snapshot import needs an empty state DB')
    root = verify_snapshot(snapshot, expected_state_root=expected_state_root,
                           expected_header_hash=expected_header_hash,
                           expected_block_number=expected_block_number,
                           expected_total_coin_supply=expected_total_coin_supply)
    height = int(snapshot.get('block_number', 0) or 0)
    own_batch = batch is None
    if own_batch:
        batch = state._db.get_batch()
    if replace:
        keep = (b'state_version', b'upgrade_schedule', b'dev_config_current_state_key')
        keys = [bytes(key) for key, _ in state._db.db]
        for key in keys:
            if key in keep or key.startswith(b'dev_config_'):
                continue
            state._db.delete(key, batch)
    for entry in snapshot['accounts']:
        for key, value in entry['raw']:
            state._db.put_raw(bytes.fromhex(key), bytes.fromhex(value), batch)
    registry = snapshot.get('validator_registry')
    if registry is not None:
        state._db.put_raw(POS_REGISTRY_ADDRESS, bytes.fromhex(registry['raw']), batch)
    policy_snapshot = snapshot.get('policy')
    if policy_snapshot is not None:
        state._db.put_raw(POLICY_ADDRESS, bytes.fromhex(policy_snapshot['raw']), batch)
    delegation = snapshot.get('delegation_book')
    if delegation is not None:
        state._db.put_raw(DELEGATION_BOOK_ADDRESS, bytes.fromhex(delegation['raw']), batch)
    locks = snapshot.get('timelock_set')
    if locks is not None:
        state.put_timelock_set(timelock.set_from_value(bytes.fromhex(locks['raw'])), batch)
    state._db.put_raw(b'total_coin_supply',
                      int(snapshot['total_coin_supply']).to_bytes(8, 'big', signed=False),
                      batch)
    state._db.put_raw(b'state_root', root, batch)
    # Rebuild the content-addressed tree nodes into the same batch without
    # reading back uncommitted rows from the DB.
    tree = ContentAddressedStateTree(state._db, batch=batch, height=height)
    for entry in snapshot['accounts']:
        tree.update(address_key(bytes.fromhex(entry['address']), height=height),
                    bytes.fromhex(entry['value']))
    if registry is not None:
        tree.update(address_key(registry_address_at(height), height=height),
                    bytes.fromhex(registry['value']))
    if policy_snapshot is not None:
        tree.update(address_key(policy_address_at(height), height=height),
                    bytes.fromhex(policy_snapshot['value']))
    if delegation is not None:
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    bytes.fromhex(delegation['value']))
    if locks is not None:
        for record in timelock.set_from_value(bytes.fromhex(locks['raw'])).records:
            tree.update(timelock.entry_key(record.timelock, height=height),
                        timelock.entry_value(record))
    if tree.root != root:
        raise ValueError('imported state root mismatch')
    if own_batch:
        state.write_batch(batch)
    return root



def fetch_snapshot(request_fn, header_hash: Optional[bytes] = None, page_size: int = 200,
                   expected_block_number: Optional[int] = None,
                   expected_state_root: Optional[bytes] = None,
                   expected_total_coin_supply: Optional[int] = None) -> dict:
    """Download and verify a snapshot using a function ``request(req) -> resp``.

    The page loop is bounded: a malicious peer cannot keep the importer
    allocating pages forever by never setting ``done``.
    """
    accounts: list[dict] = []
    after = b''
    meta = None
    registry_raw = None
    policy_raw = None
    delegation_raw = None
    timelock_raw = None
    pages = 0
    while True:
        pages += 1
        if pages > MAX_SNAPSHOT_PAGES or len(accounts) > MAX_SNAPSHOT_ACCOUNTS:
            raise ValueError('snapshot exceeds the import limits')
        request = qsc_pb2.GetStateSnapshotReq(
            header_hash=bytes(header_hash or b''), after=after, limit=page_size)
        response = request_fn(request)
        current = (bytes(response.header_hash), int(response.block_number),
                   bytes(response.state_root), int(response.total_coin_supply))
        if int(response.total_coin_supply) < 0:
            raise ValueError('snapshot total supply is invalid')
        if meta is None:
            meta = current
        elif current != meta:
            raise ValueError('state changed while downloading the snapshot')
        if not after and response.validator_registry:
            registry_raw = bytes(response.validator_registry)
        if not after and getattr(response, 'policy', None):
            policy_raw = bytes(response.policy)
        if not after and getattr(response, 'delegation_book', None):
            delegation_raw = bytes(response.delegation_book)
        if not after and getattr(response, 'timelock_set', None):
            timelock_raw = bytes(response.timelock_set)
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
    if registry_raw:
        registry = registry_from_value(registry_raw)
        snapshot['validator_registry'] = {
            'raw': registry_raw.hex(),
            'value': registry_value(registry).hex(),
        }
    if policy_raw:
        record = policy_from_value(policy_raw)
        snapshot['policy'] = {
            'raw': policy_raw.hex(),
            'value': policy_value(record).hex(),
        }
    if delegation_raw:
        book = book_from_value(delegation_raw)
        snapshot['delegation_book'] = {
            'raw': delegation_raw.hex(),
            'value': book_value(book).hex(),
        }
    if timelock_raw:
        lock_set = timelock.set_from_value(timelock_raw)
        snapshot['timelock_set'] = {'raw': timelock.set_value(lock_set).hex()}
    verify_snapshot(snapshot,
                    expected_state_root=expected_state_root,
                    expected_header_hash=header_hash,
                    expected_block_number=expected_block_number,
                    expected_total_coin_supply=expected_total_coin_supply)
    return snapshot
