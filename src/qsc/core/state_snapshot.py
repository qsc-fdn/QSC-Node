# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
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
import struct
import tempfile
import threading
import time
from typing import Any, Optional

import zstandard as zstd

from qsc.core.misc.fileutils import atomic_write, _fsync_directory
from qsc.core.state_commitment import (AUX_PREFIXES, UNCOMMITTED_AUX_PREFIXES,
                                       account_raw_entries, account_value_from_entries,
                                       address_key, is_account_record, is_committed_address)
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
SNAPSHOT_BINARY_MAGIC = b'QSCSNP3\n'
IMPORT_JOURNAL_MAGIC = b'QSCSNAPJ1\n'
SUPPORTED_SNAPSHOT_VERSIONS = (1, 2)
SNAPSHOT_SUFFIX = '.snapshot'
LEGACY_ZSTD_SNAPSHOT_SUFFIX = '.json.zst'
LEGACY_SNAPSHOT_SUFFIX = '.json'
ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
MAX_SNAPSHOT_PAGES = 200_000
MAX_SNAPSHOT_ACCOUNTS = 20_000_000
MAX_SNAPSHOT_RAW_ENTRIES = 4096
MAX_SNAPSHOT_RAW_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_FIELD_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_DECOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_SNAPSHOT_FILE_BYTES = 512 * 1024 * 1024
PAGE_CACHE_REBUILD_INTERVAL_SECONDS = 60.0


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


def _pack_bytes(value: bytes) -> bytes:
    value = bytes(value)
    return struct.pack('>I', len(value)) + value


def _read_exact(reader, count: int) -> bytes:
    data = reader.read(count)
    if len(data) != count:
        raise ValueError('truncated snapshot')
    return data


def _read_packed_bytes(reader, limit: int = MAX_SNAPSHOT_FIELD_BYTES) -> bytes:
    length = struct.unpack('>I', _read_exact(reader, 4))[0]
    if length > limit:
        raise ValueError('snapshot field exceeds size limit')
    return _read_exact(reader, length)


def _as_bytes(value) -> bytes:
    return bytes.fromhex(value) if isinstance(value, str) else bytes(value)


class _SnapshotWriter:
    """Stream a snapshot dict into the compact binary v3 format."""

    def __init__(self, compressor):
        self._writer = compressor
        self.count = 0

    def _write(self, data: bytes):
        self.count += len(data)
        if self.count > MAX_SNAPSHOT_FILE_BYTES:
            raise ValueError('snapshot exceeds size limit')
        self._writer.write(data)

    def write_meta(self, snapshot: dict) -> None:
        extras = []
        flags = 0
        for bit, name in enumerate(('validator_registry', 'policy',
                                    'delegation_book', 'timelock_set')):
            item = snapshot.get(name)
            if item is not None:
                flags |= (1 << bit)
                raw = item.get('raw') if isinstance(item, dict) else item
                extras.append(_as_bytes(raw))
        meta = struct.pack('>Q', int(snapshot['block_number']))
        meta += _pack_bytes(_as_bytes(snapshot['header_hash']))
        meta += _pack_bytes(_as_bytes(snapshot['state_root']))
        meta += struct.pack('>Q', int(snapshot['total_coin_supply']))
        meta += bytes([flags])
        for raw in extras:
            meta += _pack_bytes(raw)
        self._write(b'M' + meta)

    def write_account(self, address, raw_entries) -> None:
        record = struct.pack('>I', len(raw_entries))
        for key, value in raw_entries:
            record += _pack_bytes(_as_bytes(key)) + _pack_bytes(_as_bytes(value))
        self._write(b'A' + _pack_bytes(_as_bytes(address)) + record)

    def finish(self) -> None:
        self._write(b'E')


def _iter_snapshot_stream(reader):
    """Yield ('meta', meta) then ('account', address, raw_dict) records."""
    while True:
        marker = reader.read(1)
        if not marker:
            raise ValueError('truncated snapshot')
        if marker == b'E':
            return
        if marker == b'M':
            block_number = struct.unpack('>Q', _read_exact(reader, 8))[0]
            header_hash = _read_packed_bytes(reader)
            state_root = _read_packed_bytes(reader)
            supply = struct.unpack('>Q', _read_exact(reader, 8))[0]
            flags = _read_exact(reader, 1)[0]
            meta = {'block_number': block_number, 'header_hash': header_hash,
                    'state_root': state_root, 'total_coin_supply': supply}
            names = ('validator_registry', 'policy',
                     'delegation_book', 'timelock_set')
            for bit, name in enumerate(names):
                if flags & (1 << bit):
                    meta[name] = _read_packed_bytes(reader)
            yield ('meta', meta)
        elif marker == b'A':
            address = _read_packed_bytes(reader)
            count = struct.unpack('>I', _read_exact(reader, 4))[0]
            if count > MAX_SNAPSHOT_RAW_ENTRIES:
                raise ValueError('snapshot account has too many raw entries')
            raw = {}
            size = 0
            for _ in range(count):
                key = _read_packed_bytes(reader)
                value = _read_packed_bytes(reader)
                size += len(key) + len(value)
                if size > MAX_SNAPSHOT_RAW_BYTES:
                    raise ValueError('snapshot account raw state is too large')
                raw[key] = value
            yield ('account', address, raw)
        else:
            raise ValueError('bad snapshot record')


class _LimitedReader:
    """Reader that enforces the decompressed snapshot size limit."""

    def __init__(self, stream, limit: int):
        self._stream = stream
        self._limit = limit
        self._read = 0

    def read(self, count: int = -1) -> bytes:
        data = self._stream.read(count)
        self._read += len(data)
        if self._read > self._limit:
            raise ValueError('decompressed snapshot exceeds size limit')
        return data


def _open_snapshot_records(path: str):
    """Open a snapshot file (v3 binary or legacy JSON) as a record iterator."""
    with open(path, 'rb') as handle:
        magic = handle.read(len(SNAPSHOT_BINARY_MAGIC))
    if magic == SNAPSHOT_BINARY_MAGIC:
        handle = open(path, 'rb')
        handle.read(len(SNAPSHOT_BINARY_MAGIC))
        decompressor = zstd.ZstdDecompressor()
        stream = decompressor.stream_reader(handle)
        return handle, _iter_snapshot_stream(_LimitedReader(stream, MAX_SNAPSHOT_DECOMPRESSED_BYTES))

    def legacy():
        snapshot = read_snapshot_file(path)
        meta = {
            'block_number': int(snapshot['block_number']),
            'header_hash': bytes.fromhex(snapshot['header_hash']),
            'state_root': bytes.fromhex(snapshot['state_root']),
            'total_coin_supply': int(snapshot['total_coin_supply']),
        }
        for name in ('validator_registry', 'policy',
                     'delegation_book', 'timelock_set'):
            if snapshot.get(name) is not None:
                meta[name] = bytes.fromhex(snapshot[name]['raw'])
        yield ('meta', meta)
        for entry in snapshot['accounts']:
            yield ('account', bytes.fromhex(entry['address']),
                   {bytes.fromhex(k): bytes.fromhex(v) for k, v in entry['raw']})
    return None, legacy()


def _snapshot_records(path: str):
    handle, records = _open_snapshot_records(path)
    if handle is None:
        yield from records
        return
    try:
        yield from records
    finally:
        handle.close()


def _has_binary_snapshot_fields(snapshot: dict) -> bool:
    return (isinstance(snapshot, dict)
            and all(snapshot.get(key) is not None for key in
                    ('header_hash', 'block_number', 'state_root',
                     'total_coin_supply', 'accounts'))
            and isinstance(snapshot.get('accounts'), list)
            and all(isinstance(entry, dict) and 'address' in entry
                    and 'raw' in entry for entry in snapshot['accounts'][:1]))


def write_snapshot_file(path: str, snapshot: dict) -> None:
    if (not path.endswith(SNAPSHOT_SUFFIX)
            or not _has_binary_snapshot_fields(snapshot)):
        atomic_write(path, encode_snapshot(snapshot, compress=path.endswith('.zst')))
        return
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o600
    tmp_fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.tmp-', suffix='.snapshot')
    try:
        with os.fdopen(tmp_fd, 'wb') as raw:
            raw.write(SNAPSHOT_BINARY_MAGIC)
            with zstd.ZstdCompressor().stream_writer(raw, closefd=False) as compressor:
                writer = _SnapshotWriter(compressor)
                writer.write_meta(snapshot)
                for entry in snapshot['accounts']:
                    writer.write_account(entry['address'], entry['raw'])
                writer.finish()
            raw.flush()
            os.fsync(raw.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _fsync_directory(directory)


def snapshot_path(qsc_dir: str, height: int) -> str:
    directory = os.path.join(qsc_dir, 'state_snapshots')
    binary = os.path.join(directory, '%d%s' % (height, SNAPSHOT_SUFFIX))
    if os.path.exists(binary):
        return binary
    compressed = os.path.join(directory, '%d%s' % (height, LEGACY_ZSTD_SNAPSHOT_SUFFIX))
    if os.path.exists(compressed):
        return compressed
    legacy = os.path.join(directory, '%d%s' % (height, LEGACY_SNAPSHOT_SUFFIX))
    return legacy if os.path.exists(legacy) else binary


def read_snapshot_file(path: str) -> dict:
    with open(path, 'rb') as snapshot_file:
        prefix = snapshot_file.read(len(SNAPSHOT_BINARY_MAGIC))
        if prefix == SNAPSHOT_BINARY_MAGIC:
            data = None
        else:
            data = prefix + snapshot_file.read()
    if data is None:
        snapshot = None
        accounts: list[dict] = []
        for record in _snapshot_records(path):
            if record[0] == 'meta':
                meta = record[1]
                snapshot = {
                    'version': SNAPSHOT_VERSION,
                    'header_hash': meta['header_hash'].hex(),
                    'block_number': meta['block_number'],
                    'state_root': meta['state_root'].hex(),
                    'total_coin_supply': meta['total_coin_supply'],
                    'accounts': accounts,
                }
                for name in ('validator_registry', 'policy',
                             'delegation_book', 'timelock_set'):
                    if meta.get(name) is not None:
                        raw = meta[name]
                        if name == 'validator_registry':
                            value = registry_value(registry_from_value(raw))
                        elif name == 'policy':
                            value = policy_value(policy_from_value(raw))
                        elif name == 'delegation_book':
                            value = book_value(book_from_value(raw))
                        else:
                            value = None
                        item = {'raw': raw.hex()}
                        if value is not None:
                            item['value'] = value.hex()
                        snapshot[name] = item
            else:
                _, address, raw = record
                try:
                    value = account_value_from_entries(address, raw)
                except Exception as exc:
                    raise ValueError('account raw state is malformed: %s' % exc)
                accounts.append({
                    'address': address.hex(),
                    'value': value.hex(),
                    'raw': [[k.hex(), v.hex()] for k, v in sorted(raw.items())],
                })
        if snapshot is None:
            raise ValueError('snapshot has no header metadata')
        return snapshot
    return decode_snapshot(data)


def committed_addresses(state) -> list:
    return sorted(key for key, value in list(state._db.db)
                  if is_committed_account(key) and is_account_record(key, value))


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
    for key, value in state._db.db.iterator(start=after):
        if key <= after or not is_committed_account(key):
            continue
        if not is_account_record(key, value):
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


PAGE_CACHE_MAGIC = b'QSCSNPC1'
PAGE_INDEX_MAGIC = b'QSCSNPI1'
_PAGE_CACHE_LOCKS: dict[str, Any] = {}
_PAGE_CACHE_LOCKS_GUARD = threading.Lock()
_PAGE_CACHE_REBUILT_AT: dict[str, float] = {}


def _page_cache_lock(path: str):
    key = os.path.abspath(path)
    with _PAGE_CACHE_LOCKS_GUARD:
        lock = _PAGE_CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PAGE_CACHE_LOCKS[key] = lock
        return lock


def _encode_meta_record(meta: dict) -> bytes:
    flags = 0
    extras = []
    for bit, name in enumerate(('validator_registry', 'policy',
                                'delegation_book', 'timelock_set')):
        raw = meta.get(name)
        if raw is not None:
            flags |= (1 << bit)
            extras.append(_as_bytes(raw))
    payload = struct.pack('>Q', int(meta['block_number']))
    payload += _pack_bytes(_as_bytes(meta['header_hash']))
    payload += _pack_bytes(_as_bytes(meta['state_root']))
    payload += struct.pack('>Q', int(meta['total_coin_supply']))
    payload += bytes([flags])
    for raw in extras:
        payload += _pack_bytes(raw)
    return b'M' + payload


def _parse_meta_from_reader(reader) -> dict:
    block_number = struct.unpack('>Q', _read_exact(reader, 8))[0]
    header_hash = _read_packed_bytes(reader)
    state_root = _read_packed_bytes(reader)
    supply = struct.unpack('>Q', _read_exact(reader, 8))[0]
    flags = _read_exact(reader, 1)[0]
    meta = {'block_number': block_number, 'header_hash': header_hash,
            'state_root': state_root, 'total_coin_supply': supply}
    for bit, name in enumerate(('validator_registry', 'policy',
                                'delegation_book', 'timelock_set')):
        if flags & (1 << bit):
            meta[name] = _read_packed_bytes(reader)
    return meta


def _encode_account_record(address: bytes, raw) -> bytes:
    items = list(raw.items()) if isinstance(raw, dict) else list(raw)
    record = struct.pack('>I', len(items))
    for key, value in items:
        record += _pack_bytes(_as_bytes(key)) + _pack_bytes(_as_bytes(value))
    return b'A' + _pack_bytes(bytes(address)) + record


def _read_account_from_reader(reader):
    marker = _read_exact(reader, 1)
    if marker != b'A':
        raise ValueError('bad snapshot page cache record')
    address = _read_packed_bytes(reader)
    count = struct.unpack('>I', _read_exact(reader, 4))[0]
    if count > MAX_SNAPSHOT_RAW_ENTRIES:
        raise ValueError('snapshot account has too many raw entries')
    raw = {}
    size = 0
    for _ in range(count):
        key = _read_packed_bytes(reader)
        value = _read_packed_bytes(reader)
        size += len(key) + len(value)
        if size > MAX_SNAPSHOT_RAW_BYTES:
            raise ValueError('snapshot account raw state is too large')
        raw[key] = value
    return address, raw


def _page_cache_paths(path: str):
    return path + '.pages', path + '.pages.idx'


def _page_cache_matches(cache_path: str, index_path: str, source_stat) -> bool:
    try:
        with open(cache_path, 'rb') as cache:
            header = _read_exact(cache, len(PAGE_CACHE_MAGIC) + 16)
        with open(index_path, 'rb') as index:
            idx_header = _read_exact(index, 16)
    except (OSError, ValueError):
        return False
    if header[:len(PAGE_CACHE_MAGIC)] != PAGE_CACHE_MAGIC:
        return False
    size, mtime = struct.unpack('>QQ', header[len(PAGE_CACHE_MAGIC):])
    if idx_header[:len(PAGE_INDEX_MAGIC)] != PAGE_INDEX_MAGIC:
        return False
    return size == source_stat.st_size and mtime == source_stat.st_mtime_ns


def _build_page_cache(path: str, cache_path: str, index_path: str) -> None:
    """Decompress one snapshot file into a seekable cache and offset index."""
    source_stat = os.stat(path)
    directory = os.path.dirname(os.path.abspath(path))
    cache_fd, cache_created = tempfile.mkstemp(
        dir=directory, prefix='.pages-', suffix='.tmp')
    idx_fd, idx_created = tempfile.mkstemp(
        dir=directory, prefix='.pages-idx-', suffix='.tmp')
    cache_tmp: Optional[str] = cache_created
    idx_tmp: Optional[str] = idx_created
    count = 0
    try:
        with os.fdopen(cache_fd, 'wb') as cache, os.fdopen(idx_fd, 'wb') as index:
            cache.write(PAGE_CACHE_MAGIC)
            cache.write(struct.pack('>QQ', source_stat.st_size, source_stat.st_mtime_ns))
            index.write(PAGE_INDEX_MAGIC)
            index.write(struct.pack('>Q', 0))
            wrote_meta = False
            for record in _snapshot_records(path):
                if record[0] == 'meta':
                    if wrote_meta:
                        raise ValueError('duplicate snapshot metadata')
                    wrote_meta = True
                    cache.write(_encode_meta_record(record[1]))
                    continue
                if not wrote_meta:
                    raise ValueError('snapshot has no header metadata')
                _, address, raw = record
                count += 1
                if count > MAX_SNAPSHOT_ACCOUNTS:
                    raise ValueError('invalid snapshot account list')
                index.write(struct.pack('>Q', cache.tell()))
                cache.write(_encode_account_record(address, raw))
            if not wrote_meta:
                raise ValueError('snapshot has no header metadata')
            after_stat = os.stat(path)
            if (after_stat.st_size != source_stat.st_size
                    or after_stat.st_mtime_ns != source_stat.st_mtime_ns):
                raise ValueError('snapshot file changed while building the page cache')
            index.seek(len(PAGE_INDEX_MAGIC))
            index.write(struct.pack('>Q', count))
            cache.flush()
            index.flush()
            os.fsync(cache.fileno())
            os.fsync(index.fileno())
        assert cache_tmp is not None and idx_tmp is not None
        os.chmod(cache_tmp, 0o600)
        os.chmod(idx_tmp, 0o600)
        os.replace(idx_tmp, index_path)
        idx_tmp = None
        os.replace(cache_tmp, cache_path)
        cache_tmp = None
        _fsync_directory(directory)
    finally:
        for tmp in (cache_tmp, idx_tmp):
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


def _ensure_page_cache(path: str):
    cache_path, index_path = _page_cache_paths(path)
    source_stat = os.stat(path)
    if not _page_cache_matches(cache_path, index_path, source_stat):
        with _page_cache_lock(path):
            source_stat = os.stat(path)
            if not _page_cache_matches(cache_path, index_path, source_stat):
                _build_page_cache(path, cache_path, index_path)
    return cache_path, index_path


def _discard_page_cache(path: str, cache_path: str, index_path: str) -> bool:
    """Delete a corrupt page cache and rebuild it, at most once a minute."""
    key = os.path.abspath(path)
    with _page_cache_lock(path):
        now = time.monotonic()
        last = _PAGE_CACHE_REBUILT_AT.get(key)
        if last is not None and now - last < PAGE_CACHE_REBUILD_INTERVAL_SECONDS:
            return False
        _PAGE_CACHE_REBUILT_AT[key] = now
        for candidate in (cache_path, index_path):
            try:
                os.remove(candidate)
            except OSError:
                pass
        _build_page_cache(path, cache_path, index_path)
        return True


def _read_snapshot_page_from_cache(path: str, after: bytes, limit: int,
                                   expected_header_hash: Optional[bytes]) -> dict:
    cache_path, index_path = _page_cache_paths(path)
    with open(cache_path, 'rb') as cache, open(index_path, 'rb') as index:
        cache.seek(len(PAGE_CACHE_MAGIC) + 16)
        marker = _read_exact(cache, 1)
        if marker != b'M':
            raise ValueError('snapshot page cache has no metadata')
        meta = _parse_meta_from_reader(cache)
        if expected_header_hash is not None \
                and meta['header_hash'] != bytes(expected_header_hash):
            raise ValueError('snapshot header hash mismatch')
        idx_header = _read_exact(index, len(PAGE_INDEX_MAGIC) + 8)
        if idx_header[:len(PAGE_INDEX_MAGIC)] != PAGE_INDEX_MAGIC:
            raise ValueError('bad snapshot page index')
        count = struct.unpack('>Q', idx_header[len(PAGE_INDEX_MAGIC):])[0]

        def offset_at(entry: int) -> int:
            index.seek(len(PAGE_INDEX_MAGIC) + 8 + entry * 8)
            return struct.unpack('>Q', _read_exact(index, 8))[0]

        def address_at(offset: int) -> bytes:
            cache.seek(offset)
            return _read_account_from_reader(cache)[0]

        if after:
            lo, hi = 0, count
            while lo < hi:
                mid = (lo + hi) // 2
                if address_at(offset_at(mid)) <= after:
                    lo = mid + 1
                else:
                    hi = mid
            start = lo
        else:
            start = 0
        page: list[dict] = []
        next_after = b''
        done = True
        if start < count:
            cache.seek(offset_at(start))
            position = start
            while position < count:
                if len(page) >= limit:
                    done = False
                    break
                address, raw = _read_account_from_reader(cache)
                try:
                    value = account_value_from_entries(address, raw)
                except Exception as exc:
                    raise ValueError('account raw state is malformed: %s' % exc)
                page.append({
                    'address': address.hex(),
                    'value': value.hex(),
                    'raw': [[k.hex(), v.hex()] for k, v in sorted(raw.items())],
                })
                next_after = address
                position += 1
    result = {
        'header_hash': meta['header_hash'],
        'block_number': meta['block_number'],
        'state_root': meta['state_root'],
        'total_coin_supply': meta['total_coin_supply'],
        'accounts': page,
        'next_after': b'' if done else next_after,
        'done': done,
    }
    if not after:
        for name in ('validator_registry', 'policy',
                     'delegation_book', 'timelock_set'):
            raw = meta.get(name)
            if raw is not None:
                result[name] = raw.hex()
    return result


def snapshot_page_from_file(path: str, after: bytes = b'', limit: int = 100,
                            expected_header_hash: Optional[bytes] = None) -> dict:
    """Build one snapshot page from a seekable cache of the snapshot file.

    The first request for a file decompresses it once into a cache beside the
    file, with an offset index of the account addresses. Later requests seek
    by binary search and read only the records of the page. A corrupt cache is
    deleted and rebuilt once, with a cooldown to limit rebuilds.
    """
    after = bytes(after)
    limit = max(1, int(limit))
    cache_path, index_path = _page_cache_paths(path)
    _ensure_page_cache(path)
    try:
        return _read_snapshot_page_from_cache(
            path, after, limit, expected_header_hash)
    except (OSError, ValueError, KeyError, struct.error) as exc:
        if isinstance(exc, ValueError) and 'header hash mismatch' in str(exc):
            raise
        if not _discard_page_cache(path, cache_path, index_path):
            raise
    return _read_snapshot_page_from_cache(path, after, limit, expected_header_hash)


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


class _SnapshotDBView:
    """Read-only DB view over a LevelDB snapshot for off-lock export."""

    def __init__(self, snapshot):
        self._snapshot = snapshot
        self.db = self

    def get(self, key, default=None):
        return self._snapshot.get(bytes(key), default=default)

    def iterator(self, **kwargs):
        return self._snapshot.iterator(**kwargs)

    def __iter__(self):
        return self._snapshot.iterator()

    def get_raw(self, key):
        if isinstance(key, str):
            key = bytes(key, 'utf-8')
        value = self._snapshot.get(key)
        if value is None:
            raise KeyError
        return value

    def get_optional(self, key):
        if isinstance(key, str):
            key = bytes(key, 'utf-8')
        return self._snapshot.get(key)

    def close(self):
        self._snapshot.close()


class _SnapshotStateView:
    """Read-only State view bound to a LevelDB snapshot."""

    def __init__(self, snapshot):
        self._db = _SnapshotDBView(snapshot)

    @property
    def total_coin_supply(self):
        try:
            return int.from_bytes(self._db.get_raw(b'total_coin_supply'),
                                  byteorder='big', signed=False)
        except KeyError:
            return 0

    def get_timelock_set(self):
        pbdata = qsc_pb2.TimelockSet()
        for key, value in self._db.db.iterator(prefix=timelock.DB_PREFIX):
            record = timelock.entry_from_value(value)
            if record is not None:
                pbdata.records.add().CopyFrom(record)
        return pbdata


def export_snapshot_from_db_snapshot(db_snapshot, block) -> dict:
    """Export a snapshot from a LevelDB snapshot taken under the chain lock.

    The caller takes the LevelDB snapshot while the chain lock is held and
    calls this function off the lock. The LevelDB snapshot is closed when the
    export ends.
    """
    view = _SnapshotStateView(db_snapshot)
    try:
        return export_snapshot(view, block)
    finally:
        try:
            view._db.close()
        except Exception:
            pass


def export_snapshot_from_db_snapshot_to_file(db_snapshot, block, path: str) -> None:
    """Stream the state from a LevelDB snapshot straight into a binary file.

    Accounts are read from the LevelDB snapshot in key order and written one
    at a time, so memory stays at one account plus the Merkle tree. The
    header state root is checked before the file is moved into place. The
    LevelDB snapshot is closed when the export ends.
    """
    from qsc.core.misc.fileutils import _fsync_directory
    view = _SnapshotStateView(db_snapshot)
    height = int(block.block_number)
    directory = os.path.dirname(os.path.abspath(path))
    tmp_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        try:
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            mode = 0o600
        meta = {
            'block_number': height,
            'header_hash': bytes(block.headerhash),
            'state_root': bytes(block.blockheader.state_root),
            'total_coin_supply': view.total_coin_supply,
        }
        registry = _registry_snapshot(view)
        if registry is not None:
            meta['validator_registry'] = bytes.fromhex(registry['raw'])
        policy = _policy_snapshot(view)
        if policy is not None:
            meta['policy'] = bytes.fromhex(policy['raw'])
        delegation = _delegation_snapshot(view)
        if delegation is not None:
            meta['delegation_book'] = bytes.fromhex(delegation['raw'])
        locks = _timelock_snapshot(view)
        if locks is not None:
            meta['timelock_set'] = bytes.fromhex(locks['raw'])
        tree = SparseMerkleTree(height=height)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.tmp-', suffix='.snapshot')
        with os.fdopen(fd, 'wb') as raw_file:
            raw_file.write(SNAPSHOT_BINARY_MAGIC)
            with zstd.ZstdCompressor().stream_writer(raw_file, closefd=False) as compressor:
                writer = _SnapshotWriter(compressor)
                writer.write_meta(meta)
                for key, raw_value in view._db.db.iterator():
                    address = bytes(key)
                    if not is_committed_account(address):
                        continue
                    if not is_account_record(address, raw_value):
                        continue
                    account = snapshot_account(view, address)
                    raw_entries = [(bytes.fromhex(k), bytes.fromhex(v))
                                   for k, v in account['raw']]
                    tree.update(address_key(address, height=height),
                                bytes.fromhex(account['value']))
                    writer.write_account(address, raw_entries)
                _update_snapshot_special_leaves(tree, meta, height)
                if tree.root != bytes(block.blockheader.state_root):
                    raise ValueError('state root does not match the block header')
                writer.finish()
            raw_file.flush()
            os.fsync(raw_file.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
        _fsync_directory(directory)
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if tmp_path is None:
            try:
                view._db.close()
            except Exception:
                pass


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


def _check_snapshot_expectations(meta, root, expected_state_root=None,
                                 expected_header_hash=None,
                                 expected_block_number=None,
                                 expected_total_coin_supply=None):
    height = int(meta['block_number'])
    supply = int(meta['total_coin_supply'])
    header_hash = bytes(meta['header_hash'])
    state_root = bytes(meta['state_root'])
    if height < 0:
        raise ValueError('invalid snapshot block number')
    if expected_block_number is not None and height != int(expected_block_number):
        raise ValueError('snapshot block number does not match the checkpoint')
    if expected_header_hash is not None and header_hash != bytes(expected_header_hash):
        raise ValueError('snapshot header hash does not match the checkpoint')
    if expected_total_coin_supply is None:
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
    if expected_total_coin_supply is not None and supply != int(expected_total_coin_supply):
        raise ValueError('snapshot total supply does not match the checkpoint')
    if expected_state_root is not None and state_root != bytes(expected_state_root):
        raise ValueError('snapshot state root does not match the checkpoint')
    if root != state_root:
        raise ValueError('snapshot state root mismatch')
    return state_root


def _update_snapshot_special_leaves(tree, meta, height):
    registry = meta.get('validator_registry')
    if registry is not None:
        reg = registry_from_value(registry)
        if len(reg.entries) == 0:
            raise ValueError('empty validator registry in snapshot')
        tree.update(address_key(registry_address_at(height), height=height),
                    registry_value(reg))
    policy_snapshot = meta.get('policy')
    if policy_snapshot is not None:
        record = policy_from_value(policy_snapshot)
        if not (record.revision or len(record.active) or len(record.scheduled)):
            raise ValueError('empty policy record in snapshot')
        tree.update(address_key(policy_address_at(height), height=height),
                    policy_value(record))
    delegation = meta.get('delegation_book')
    if delegation is not None:
        book = book_from_value(delegation)
        if len(book.entries) == 0:
            raise ValueError('empty delegation book in snapshot')
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    book_value(book))
    locks = meta.get('timelock_set')
    if locks is not None:
        lock_set = timelock.set_from_value(locks)
        if len(lock_set.records) == 0:
            raise ValueError('empty timelock set in snapshot')
        for record in lock_set.records:
            tree.update(timelock.entry_key(record.timelock, height=height),
                        timelock.entry_value(record))


def verify_snapshot_file(path: str, expected_state_root: Optional[bytes] = None,
                         expected_header_hash: Optional[bytes] = None,
                         expected_block_number: Optional[int] = None,
                         expected_total_coin_supply: Optional[bytes] = None) -> bytes:
    """Verify a snapshot file one record at a time, with bounded memory."""
    meta = None
    height = 0
    tree = None
    last_address = None
    count = 0
    for record in _snapshot_records(path):
        if record[0] == 'meta':
            if meta is not None:
                raise ValueError('duplicate snapshot metadata')
            meta = record[1]
            height = int(meta['block_number'])
            if height < 0:
                raise ValueError('invalid snapshot block number')
            tree = SparseMerkleTree(height=height)
            continue
        if meta is None or tree is None:
            raise ValueError('snapshot account before metadata')
        _, address, raw = record
        if last_address is not None and address <= last_address:
            if address == last_address:
                raise ValueError('duplicate account in snapshot')
            raise ValueError('snapshot accounts are not sorted by address')
        last_address = address
        count += 1
        if count > MAX_SNAPSHOT_ACCOUNTS:
            raise ValueError('invalid snapshot account list')
        _validate_account_raw(address, raw)
        try:
            value = account_value_from_entries(address, raw)
        except Exception:
            raise ValueError('account raw state is malformed')
        tree.update(address_key(address, height=height), value)
    if meta is None or tree is None:
        raise ValueError('snapshot has no header metadata')
    _update_snapshot_special_leaves(tree, meta, height)
    return _check_snapshot_expectations(
        meta, tree.root, expected_state_root=expected_state_root,
        expected_header_hash=expected_header_hash,
        expected_block_number=expected_block_number,
        expected_total_coin_supply=expected_total_coin_supply)


def _snapshot_import_journal_path(state) -> str:
    db = getattr(state, '_db', None)
    db_dir = getattr(db, 'db_dir', None)
    if db_dir:
        directory = os.path.dirname(os.path.abspath(db_dir))
    else:
        from qsc.core import config
        directory = config.user.data_dir
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, 'snapshot_import.journal')


def _journal_write_backup(handle, key, value):
    key = bytes(key)
    value = bytes(value)
    handle.write(b'B' + struct.pack('>I', len(key)) + key
                 + struct.pack('>I', len(value)) + value)


def _journal_write_key(handle, key):
    key = bytes(key)
    handle.write(b'K' + struct.pack('>I', len(key)) + key)


def _iter_journal(path: str):
    with open(path, 'rb') as handle:
        magic = handle.read(len(IMPORT_JOURNAL_MAGIC))
        if len(magic) < len(IMPORT_JOURNAL_MAGIC):
            if IMPORT_JOURNAL_MAGIC.startswith(magic):
                return
            raise ValueError('bad snapshot import journal')
        if magic != IMPORT_JOURNAL_MAGIC:
            raise ValueError('bad snapshot import journal')
        while True:
            kind = handle.read(1)
            if not kind:
                return
            if kind == b'K':
                try:
                    length = struct.unpack('>I', _read_exact(handle, 4))[0]
                    if length > MAX_SNAPSHOT_FIELD_BYTES:
                        raise ValueError('snapshot journal key is too large')
                    yield ('K', _read_exact(handle, length), None)
                except ValueError:
                    return
            elif kind == b'B':
                try:
                    length = struct.unpack('>I', _read_exact(handle, 4))[0]
                    if length > MAX_SNAPSHOT_FIELD_BYTES:
                        raise ValueError('snapshot journal key is too large')
                    key = _read_exact(handle, length)
                    vlen = struct.unpack('>I', _read_exact(handle, 4))[0]
                    if vlen > MAX_SNAPSHOT_RAW_BYTES:
                        raise ValueError('snapshot journal value is too large')
                    yield ('B', key, _read_exact(handle, vlen))
                except ValueError:
                    return
            else:
                raise ValueError('bad snapshot journal record')


def _apply_snapshot_journal(state, path: str) -> None:
    from qsc.core.misc.fileutils import _fsync_directory
    if not os.path.exists(path):
        return
    if os.path.getsize(path) < len(IMPORT_JOURNAL_MAGIC):
        with open(path, 'rb') as handle:
            prefix = handle.read()
        if not IMPORT_JOURNAL_MAGIC.startswith(prefix):
            raise ValueError('bad snapshot import journal')
        os.remove(path)
        _fsync_directory(os.path.dirname(os.path.abspath(path)))
        return
    batch = state._db.get_batch()
    pending = 0
    for kind, key, _ in _iter_journal(path):
        if kind != 'K':
            continue
        state._db.delete(key, batch)
        pending += 1
        if pending >= 1000:
            state.write_batch(batch, sync=True)
            batch = state._db.get_batch()
            pending = 0
    if pending:
        state.write_batch(batch, sync=True)
    batch = state._db.get_batch()
    pending = 0
    for kind, key, value in _iter_journal(path):
        if kind != 'B':
            continue
        state._db.put_raw(key, value, batch)
        pending += 1
        if pending >= 1000:
            state.write_batch(batch, sync=True)
            batch = state._db.get_batch()
            pending = 0
    if pending:
        state.write_batch(batch, sync=True)
    os.remove(path)
    _fsync_directory(os.path.dirname(os.path.abspath(path)))


def recover_snapshot_import(state) -> bool:
    """Finish a crashed snapshot import by restoring its journal."""
    path = _snapshot_import_journal_path(state)
    if not os.path.exists(path):
        return False
    _apply_snapshot_journal(state, path)
    return True


class SnapshotFileImport:
    """Import a snapshot file in chunks with a crash-safe journal."""

    def __init__(self, state, path: str, replace: bool = False, chunk: int = 500,
                 expected_state_root: Optional[bytes] = None,
                 expected_header_hash: Optional[bytes] = None,
                 expected_block_number: Optional[int] = None,
                 expected_total_coin_supply: Optional[bytes] = None,
                 verified_root: Optional[bytes] = None):
        recover_snapshot_import(state)
        self._state = state
        self._journal = None
        self._journal_path: Optional[str] = None
        self._finished = False
        self.root: Optional[bytes] = None
        if replace:
            if int(state.get_mainchain_height()) > 0:
                raise ValueError('snapshot replace needs a genesis-only state DB')
        elif not _state_is_empty(state):
            raise ValueError('snapshot import needs an empty state DB')
        meta = None
        for record in _snapshot_records(path):
            if record[0] == 'meta':
                meta = record[1]
                break
        if meta is None:
            raise ValueError('snapshot has no header metadata')
        if verified_root is not None:
            root = _check_snapshot_expectations(
                meta, bytes(verified_root),
                expected_state_root=expected_state_root,
                expected_header_hash=expected_header_hash,
                expected_block_number=expected_block_number,
                expected_total_coin_supply=expected_total_coin_supply)
            root = bytes(verified_root)
        else:
            root = verify_snapshot_file(
                path, expected_state_root=expected_state_root,
                expected_header_hash=expected_header_hash,
                expected_block_number=expected_block_number,
                expected_total_coin_supply=expected_total_coin_supply)
        height = int(meta['block_number'])
        keep = (b'state_version', b'upgrade_schedule', b'dev_config_current_state_key')
        self._open_journal()

        def log_key(key):
            _journal_write_key(self._journal, key)

        try:
            if replace:
                for key, value in state._db.db:
                    key = bytes(key)
                    if key in keep or key.startswith(b'dev_config_'):
                        continue
                    _journal_write_backup(self._journal, key, bytes(value))
                self._sync_journal()
                batch = state._db.get_batch()
                for key, _ in state._db.db:
                    key = bytes(key)
                    if key in keep or key.startswith(b'dev_config_'):
                        continue
                    state._db.delete(key, batch)
                state.write_batch(batch, sync=True)
            batch = state._db.get_batch()
            tree = ContentAddressedStateTree(state._db, batch=batch, height=height,
                                             write_log=log_key)
            count = 0
            for record in _snapshot_records(path):
                if record[0] != 'account':
                    continue
                _, address, raw = record
                _validate_account_raw(address, raw)
                value = account_value_from_entries(address, raw)
                for key, raw_value in raw.items():
                    log_key(key)
                    state._db.put_raw(key, raw_value, batch)
                tree.update(address_key(address, height=height), value)
                count += 1
                if count % max(1, int(chunk)) == 0:
                    self._sync_journal()
                    state.write_batch(batch, sync=True)
                    batch = state._db.get_batch()
                    tree.set_batch(batch)
                    tree.commit()
            _update_snapshot_special_leaves(tree, meta, height)
            if tree.root != root:
                raise ValueError('imported state root mismatch')

            def put_special(key, value):
                log_key(key)
                state._db.put_raw(key, value, batch)

            if meta.get('validator_registry') is not None:
                put_special(POS_REGISTRY_ADDRESS, meta['validator_registry'])
            if meta.get('policy') is not None:
                put_special(POLICY_ADDRESS, meta['policy'])
            if meta.get('delegation_book') is not None:
                put_special(DELEGATION_BOOK_ADDRESS, meta['delegation_book'])
            if meta.get('timelock_set') is not None:
                timelock_set = timelock.set_from_value(meta['timelock_set'])
                for record in timelock_set.records:
                    log_key(timelock.entry_db_key(bytes(record.timelock)))
                state.put_timelock_set(timelock_set, batch)
            put_special(b'total_coin_supply',
                        int(meta['total_coin_supply']).to_bytes(8, 'big', signed=False))
            put_special(b'state_root', root)
            self._sync_journal()
            state.write_batch(batch, sync=True)
            self.root = root
        except BaseException:
            try:
                self.rollback()
            except Exception:
                pass
            raise

    def _open_journal(self):
        from qsc.core.misc.fileutils import _fsync_directory
        path = _snapshot_import_journal_path(self._state)
        directory = os.path.dirname(os.path.abspath(path))
        handle = open(path, 'wb')
        try:
            handle.write(IMPORT_JOURNAL_MAGIC)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            try:
                os.remove(path)
            except OSError:
                pass
            raise
        _fsync_directory(directory)
        self._journal = handle
        self._journal_path = path

    def _sync_journal(self):
        if self._journal is not None:
            self._journal.flush()
            os.fsync(self._journal.fileno())

    def _close_journal_file(self):
        if self._journal is not None:
            try:
                self._journal.flush()
            except Exception:
                pass
            try:
                self._journal.close()
            except Exception:
                pass
            self._journal = None

    def rollback(self):
        """Undo this import and restore the state before it started."""
        if self._finished:
            return
        self._close_journal_file()
        path = self._journal_path
        if path is not None:
            _apply_snapshot_journal(self._state, path)
        self._finished = True

    def commit(self):
        """Keep the imported rows and drop the crash journal."""
        from qsc.core.misc.fileutils import _fsync_directory
        if self._finished:
            return
        self._close_journal_file()
        path = self._journal_path
        if path is not None:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            _fsync_directory(os.path.dirname(os.path.abspath(path)))
        self._finished = True


def import_snapshot_file(state, path: str, replace: bool = False, chunk: int = 500,
                         expected_state_root: Optional[bytes] = None,
                         expected_header_hash: Optional[bytes] = None,
                         expected_block_number: Optional[int] = None,
                         expected_total_coin_supply: Optional[bytes] = None,
                         verified_root: Optional[bytes] = None) -> bytes:
    """Verify and import a snapshot file in chunks, keeping memory low."""
    operation = SnapshotFileImport(
        state, path, replace=replace, chunk=chunk,
        expected_state_root=expected_state_root,
        expected_header_hash=expected_header_hash,
        expected_block_number=expected_block_number,
        expected_total_coin_supply=expected_total_coin_supply,
        verified_root=verified_root)
    root = operation.root
    if root is None:
        raise ValueError('snapshot import did not produce a state root')
    operation.commit()
    return root


def fetch_snapshot_to_file(request_fn, path: str, header_hash: Optional[bytes] = None,
                           page_size: int = 200) -> dict:
    """Download snapshot pages into a compact binary file, one page at a time.

    Memory is bounded to one page. The caller verifies the file with
    ``verify_snapshot_file`` before import.
    """
    from qsc.core.misc.fileutils import _fsync_directory
    meta = None
    pages = 0
    accounts = 0
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.tmp-', suffix='.snapshot')
    after = b''
    try:
        with os.fdopen(tmp_fd, 'wb') as raw:
            raw.write(SNAPSHOT_BINARY_MAGIC)
            with zstd.ZstdCompressor().stream_writer(raw, closefd=False) as compressor:
                writer = _SnapshotWriter(compressor)
                while True:
                    pages += 1
                    if pages > MAX_SNAPSHOT_PAGES or accounts > MAX_SNAPSHOT_ACCOUNTS:
                        raise ValueError('snapshot exceeds the import limits')
                    request = qsc_pb2.GetStateSnapshotReq(
                        header_hash=bytes(header_hash or b''), after=after,
                        limit=page_size)
                    response = request_fn(request)
                    current = (bytes(response.header_hash), int(response.block_number),
                               bytes(response.state_root), int(response.total_coin_supply))
                    if current[3] < 0:
                        raise ValueError('snapshot total supply is invalid')
                    if meta is None:
                        meta = current
                        writer.write_meta({
                            'header_hash': current[0],
                            'block_number': current[1],
                            'state_root': current[2],
                            'total_coin_supply': current[3],
                            'validator_registry': bytes(response.validator_registry)
                            if response.validator_registry else None,
                            'policy': bytes(response.policy)
                            if getattr(response, 'policy', None) else None,
                            'delegation_book': bytes(response.delegation_book)
                            if getattr(response, 'delegation_book', None) else None,
                            'timelock_set': bytes(response.timelock_set)
                            if getattr(response, 'timelock_set', None) else None,
                        })
                    elif current != meta:
                        raise ValueError('state changed while downloading the snapshot')
                    for account in response.accounts:
                        accounts += 1
                        if accounts > MAX_SNAPSHOT_ACCOUNTS:
                            raise ValueError('snapshot exceeds the import limits')
                        raw_entries = []
                        raw_bytes = 0
                        for kv in account.raw:
                            key = bytes(kv.key)
                            value = bytes(kv.value)
                            raw_bytes += len(key) + len(value)
                            if max(len(key), len(value)) > MAX_SNAPSHOT_FIELD_BYTES:
                                raise ValueError('snapshot field exceeds size limit')
                            if raw_bytes > MAX_SNAPSHOT_RAW_BYTES:
                                raise ValueError('snapshot account raw state is too large')
                            raw_entries.append((key, value))
                        if len(raw_entries) > MAX_SNAPSHOT_RAW_ENTRIES:
                            raise ValueError('snapshot account has too many raw entries')
                        writer.write_account(bytes(account.address), raw_entries)
                    if raw.tell() > MAX_SNAPSHOT_FILE_BYTES:
                        raise ValueError('snapshot exceeds size limit')
                    if response.done:
                        break
                    if not response.next_after:
                        raise ValueError('incomplete snapshot page')
                    after = bytes(response.next_after)
                writer.finish()
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    _fsync_directory(directory)
    return {'header_hash': meta[0], 'block_number': meta[1],
            'state_root': meta[2], 'total_coin_supply': meta[3]}
