# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""
Canonical account values for the state commitment.

The ``QSC-ACCOUNT-V3`` leaf commits the account record (balance, nonce and
counters) plus consensus-relevant auxiliary state: token balances, slaves,
lattice keys, multisig records and the OTS bitfield. Transaction-history and
inbox indexes remain in the state DB but are deliberately excluded from the
leaf; otherwise every leaf would grow with the account's full history and a
retention window would multiply that history many times over. Auxiliary values
are read from the state DB and overlaid with the current block's in-memory
writes (a read-your-writes overlay) so the root is computed before the batch is
persisted.
"""
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core import delegation, timelock
from qsc.core.delegation import (DELEGATION_BOOK_ADDRESS, DELEGATION_BOOK_ADDRESS_KECCAK,
                                 book_from_value, book_value, delegation_book_address_at)
from qsc.core.state_tree import ContentAddressedStateTree, SparseMerkleTree, address_key
from qsc.core.policy import (POLICY_ADDRESS, POLICY_ADDRESS_KECCAK, policy_address_at,
                             policy_from_value, policy_value)
from qsc.core.validator_registry import (POS_REGISTRY_ADDRESS,
                                         POS_REGISTRY_ADDRESS_KECCAK, registry_address_at,
                                         registry_from_value, registry_value)
from qsc.generated import qsc_pb2

ZERO_ADDRESS = b'\x00' * 32

ACCOUNT_VALUE_VERSION = b'QSC-ACCOUNT-V3'

AUX_PREFIXES = (
    b'p_tx_hash_',
    b'p_tokens_',
    b'p_slaves_',
    b'p_lattice_pk_',
    b'p_multisig_address_',
    b'p_multi_sig_spend_',
    b'p_inbox_message_',
    b'bitfield_',
    b'token_',
    b'slave_',
    b'lattice_pk_',
)

# Non-consensus history indexes. They are stored once in the state DB and are
# excluded from the account leaf to keep leaf size bounded.
UNCOMMITTED_AUX_PREFIXES = (
    b'p_tx_hash_',
    b'p_inbox_message_',
)

PAGINATED_FIELDS = (
    'paginated_tx_hash',
    'paginated_tokens_hash',
    'paginated_slaves_hash',
    'paginated_lattice_pk',
    'paginated_multisig_address',
    'paginated_multi_sig_spend',
    'paginated_inbox_message',
    'paginated_bitfield',
)

INDEXER_FIELDS = ('tokens', 'slaves', 'lattice_pk')


def account_primary_from_value(value: bytes, address: bytes):
    """Extract the primary account record from a committed QSC-ACCOUNT-V3 value."""
    value = bytes(value)
    if not value.startswith(ACCOUNT_VALUE_VERSION):
        return None
    pos = len(ACCOUNT_VALUE_VERSION)
    while pos + 4 <= len(value):
        key_len = int.from_bytes(value[pos:pos + 4], 'big')
        pos += 4
        key = value[pos:pos + key_len]
        pos += key_len
        if pos + 4 > len(value):
            return None
        value_len = int.from_bytes(value[pos:pos + 4], 'big')
        pos += 4
        entry = value[pos:pos + value_len]
        pos += value_len
        if key == bytes(address):
            return entry
    return None


def _primary_value(address_state) -> bytes:
    return bytes(address_state.pbdata.SerializeToString(deterministic=True))


def _committed_entries(address: bytes, entries: dict) -> dict:
    return {key: value for key, value in entries.items()
            if key == address or not any(key.startswith(prefix) for prefix in UNCOMMITTED_AUX_PREFIXES)}


def _serialize_entries(entries: dict) -> bytes:
    parts = [ACCOUNT_VALUE_VERSION]
    for key in sorted(entries):
        value = entries[key]
        parts.append(len(key).to_bytes(4, 'big'))
        parts.append(key)
        parts.append(len(value).to_bytes(4, 'big'))
        parts.append(value)
    return b''.join(parts)


def _parse_account(address: bytes, raw: bytes):
    if MultiSigAddressState.address_is_valid(address):
        pbdata = qsc_pb2.MultiSigAddressState()
        pbdata.ParseFromString(bytes(raw))
        return MultiSigAddressState(pbdata)
    pbdata = qsc_pb2.OptimizedAddressState()
    pbdata.ParseFromString(bytes(raw))
    return OptimizedAddressState(pbdata)


def _load_account(db, address: bytes):
    return _parse_account(address, db.get_raw(address))


def is_account_record(address: bytes, raw) -> bool:
    """True when ``raw`` is the account state record of ``address``.

    The state DB is shared with rows keyed by 64-byte hashes (blocks, for
    example), and a 64-byte hash is also a well-formed stateless address, so a
    block row looks like an account key. Only a value that parses as the
    account state whose ``address`` field is the key is an account.
    """
    if raw is None:
        return False
    address = bytes(address)
    if MultiSigAddressState.address_is_valid(address):
        pbdata = qsc_pb2.MultiSigAddressState()
    elif address == ZERO_ADDRESS or AddressState.address_is_valid(address):
        pbdata = qsc_pb2.OptimizedAddressState()
    else:
        return False
    try:
        pbdata.ParseFromString(bytes(raw))
    except Exception:
        return False
    return bytes(pbdata.address) == address


def account_raw_entries(db, address: bytes) -> dict:
    return _db_entries(db, address)


def account_value_from_entries(address: bytes, entries: dict) -> bytes:
    address = bytes(address)
    entries = {bytes(key): bytes(value) for key, value in entries.items()}
    account = _parse_account(address, entries[address])
    entries[address] = _primary_value(account)
    return _serialize_entries(_committed_entries(address, entries))


def _db_entries(db, address: bytes) -> dict:
    address = bytes(address)
    entries = {}
    try:
        entries[address] = db.get_raw(address)
    except KeyError:
        pass
    for prefix in AUX_PREFIXES:
        storage_prefix = prefix + address + b'_'
        for key, value in db.db.iterator(prefix=storage_prefix):
            entries[bytes(key)] = bytes(value)
    return entries


def account_value(address_state) -> bytes:
    """Primary account record only (genesis/temporary states)."""
    address = bytes(address_state.pbdata.address)
    return _serialize_entries({address: _primary_value(address_state)})


def account_value_db(db, address: bytes, address_state) -> bytes:
    """Primary record plus the auxiliary state currently stored in the DB."""
    address = bytes(address)
    entries = _db_entries(db, address)
    entries[address] = _primary_value(address_state)
    return _serialize_entries(_committed_entries(address, entries))


def _address_bucket(key: bytes, name: bytes) -> bytes:
    """First 32 bytes of the address inside a ``name + '_' + address + '_'`` key.

    Used only to group pending writes, so a lookup visits the writes of one
    address instead of all of them. Addresses are 32 or 64 bytes and can hold
    the separator byte, so the full prefix is still checked at use time.
    """
    start = len(name) + 1
    return bytes(key[start:start + 32])


def build_overlay_index(state_container) -> dict:
    """Group this block's pending storage writes by address, once per block.

    ``account_value_overlay`` used to scan every pending write of every
    paginated index and indexer for each changed account, so one block paid
    accounts times writes (P-04). The index turns that into one scan per block
    plus a short list per account.
    """
    index = {}
    if state_container is None:
        return index
    for field in PAGINATED_FIELDS:
        paginated = getattr(state_container, field, None)
        if paginated is None or getattr(paginated, 'name', None) is None:
            continue
        name = bytes(paginated.name)
        if not hasattr(paginated, 'key_value'):
            continue
        for key, values in paginated.key_value.items():
            key = bytes(key)
            if not key.startswith(name + b'_'):
                continue
            index.setdefault((name, _address_bucket(key, name)), []).append((key, values))
    for field in INDEXER_FIELDS:
        indexer = getattr(state_container, field, None)
        if indexer is None or not hasattr(indexer, 'data'):
            continue
        for key_tuple, metadata in indexer.data.items():
            if not key_tuple:
                continue
            bucket = bytes(key_tuple[0])[:32]
            index.setdefault((field, bucket), []).append((indexer, key_tuple, metadata))
    return index


def account_value_overlay(db, address: bytes, address_state, state_container,
                          overlay_index: dict = None) -> bytes:
    """Primary record plus DB auxiliary state overlaid with this block's writes."""
    address = bytes(address)
    entries = _db_entries(db, address)
    entries[address] = _primary_value(address_state)
    if state_container is not None:
        if overlay_index is None:
            overlay_index = build_overlay_index(state_container)
        bucket = address[:32]
        for field in PAGINATED_FIELDS:
            paginated = getattr(state_container, field, None)
            if paginated is None or getattr(paginated, 'name', None) is None:
                continue
            name = bytes(paginated.name)
            prefix = name + b'_' + address + b'_'
            for key, values in overlay_index.get((name, bucket), ()):
                if not key.startswith(prefix):
                    continue
                if values:
                    entries[key] = qsc_pb2.DataList(values=values).SerializeToString()
                else:
                    entries.pop(key, None)
        for field in INDEXER_FIELDS:
            for indexer, key_tuple, metadata in overlay_index.get((field, bucket), ()):
                if bytes(key_tuple[0]) != address:
                    continue
                storage_key = indexer.generate_key(key_tuple)
                if metadata.delete:
                    entries.pop(storage_key, None)
                else:
                    entries[storage_key] = metadata.SerializeToString()
    return _serialize_entries(_committed_entries(address, entries))


def state_root(address_states: dict, height=None) -> bytes:
    """Compute the root for ``{address: account_state}`` (no auxiliary DB state)."""
    tree = SparseMerkleTree(height=height)
    for address, address_state in address_states.items():
        if is_committed_address(address):
            tree.update(address_key(address, height=height), account_value(address_state))
    return tree.root


def account_proof(tree: SparseMerkleTree, address: bytes) -> dict:
    return tree.prove(address_key(address, keccak=tree.keccak))


def verify_account_proof(address: bytes, value: bytes, siblings: list, root: bytes) -> bool:
    keccak = len(bytes(root)) == 64 or bool(siblings and len(bytes(siblings[0])) == 64)
    return SparseMerkleTree.verify_proof(address_key(address, keccak=keccak), value,
                                         siblings, root)


def is_committed_address(address: bytes) -> bool:
    """Commits normal accounts, the 32-byte max-supply marker and the registry."""
    if not isinstance(address, (bytes, bytearray)):
        return False
    return (bytes(address) == ZERO_ADDRESS
            or bytes(address) in (POS_REGISTRY_ADDRESS, POS_REGISTRY_ADDRESS_KECCAK,
                                  POLICY_ADDRESS, POLICY_ADDRESS_KECCAK,
                                  DELEGATION_BOOK_ADDRESS, DELEGATION_BOOK_ADDRESS_KECCAK)
            or AddressState.address_is_valid(address)
            or MultiSigAddressState.address_is_valid(address))


def _registry_leaf_value(db):
    """Return the committed registry leaf value, or None if the registry is empty."""
    try:
        raw = db.get_raw(POS_REGISTRY_ADDRESS)
    except KeyError:
        return None
    reg = registry_from_value(bytes(raw))
    return registry_value(reg) if len(reg.entries) else None


def _policy_leaf_value(db):
    """Committed policy leaf, or None when no record has ever been written.

    Absent record means the compiled defaults are in force; committing nothing is
    what keeps a chain without policy byte-for-byte identical to before.
    """
    try:
        raw = bytes(db.get_raw(POLICY_ADDRESS))
    except KeyError:
        return None
    record = policy_from_value(raw)
    if not record.active and not record.scheduled and not record.revision:
        return None
    return policy_value(record)


_RESERVED_DB_KEYS = (POS_REGISTRY_ADDRESS, POLICY_ADDRESS, DELEGATION_BOOK_ADDRESS,
                     POS_REGISTRY_ADDRESS_KECCAK, POLICY_ADDRESS_KECCAK,
                     DELEGATION_BOOK_ADDRESS_KECCAK)


def state_root_from_state(state, height=None) -> bytes:
    """Compute the root over all committed accounts (including auxiliary state)."""
    tree = SparseMerkleTree(height=height)
    for key, raw_value in list(state._db.db):
        if bytes(key) in _RESERVED_DB_KEYS:
            continue
        if not is_committed_address(key) or not is_account_record(key, raw_value):
            continue
        account = _load_account(state._db, key)
        tree.update(address_key(key, height=height), account_value_db(state._db, key, account))
    registry_leaf = _registry_leaf_value(state._db)
    if registry_leaf is not None:
        tree.update(address_key(registry_address_at(height), height=height), registry_leaf)
    policy_leaf = _policy_leaf_value(state._db)
    if policy_leaf is not None:
        tree.update(address_key(policy_address_at(height), height=height), policy_leaf)
    _update_timelock_leaves_from_db(tree, state._db, height)
    _update_delegation_leaf(tree, state._db, height)
    return tree.root


def build_persistent_tree(state, db, batch=None, height=None) -> ContentAddressedStateTree:
    tree = ContentAddressedStateTree(db, batch=batch, height=height)
    for key, raw_value in list(state._db.db):
        if bytes(key) in _RESERVED_DB_KEYS:
            continue
        if not is_committed_address(key) or not is_account_record(key, raw_value):
            continue
        account = _load_account(db, key)
        tree.update(address_key(key, height=height), account_value_db(db, key, account))
    registry_leaf = _registry_leaf_value(db)
    if registry_leaf is not None:
        tree.update(address_key(registry_address_at(height), height=height), registry_leaf)
    policy_leaf = _policy_leaf_value(db)
    if policy_leaf is not None:
        tree.update(address_key(policy_address_at(height), height=height), policy_leaf)
    _update_timelock_leaves_from_db(tree, db, height)
    _update_delegation_leaf(tree, db, height)
    return tree


def build_persistent_tree_from_accounts(state, accounts: dict, db, batch=None,
                                        height=None) -> ContentAddressedStateTree:
    tree = ContentAddressedStateTree(db, batch=batch, height=height)
    for address, account in accounts.items():
        if is_committed_address(address):
            tree.update(address_key(address, height=height), account_value(account))
    return tree


def root_for_container(db, state_container, height=None) -> bytes:
    if height is None:
        height = getattr(state_container, 'block_number', None)
    tree = SparseMerkleTree(height=height)
    overlay_index = build_overlay_index(state_container) if state_container.addresses_state else None
    for address, account in state_container.addresses_state.items():
        if is_committed_address(address):
            tree.update(address_key(address, height=height),
                        account_value_overlay(db, address, account, state_container,
                                              overlay_index=overlay_index))
    reg = getattr(state_container, 'validator_registry', None)
    if reg is not None and len(reg.entries):
        tree.update(address_key(registry_address_at(height), height=height),
                    registry_value(reg))
    _update_policy_leaf(tree, state_container, height)
    _update_timelock_leaves_overlay(tree, state_container, height)
    _update_delegation_leaf_overlay(tree, state_container, height)
    return tree.root


def build_persistent_tree_from_container(state, state_container, db, batch=None,
                                         height=None) -> ContentAddressedStateTree:
    if height is None:
        height = getattr(state_container, 'block_number', None)
    tree = ContentAddressedStateTree(db, batch=batch, height=height)
    overlay_index = build_overlay_index(state_container) if state_container.addresses_state else None
    for address, account in state_container.addresses_state.items():
        if is_committed_address(address):
            tree.update(address_key(address, height=height),
                        account_value_overlay(db, address, account, state_container,
                                              overlay_index=overlay_index))
    reg = getattr(state_container, 'validator_registry', None)
    if reg is not None and len(reg.entries):
        tree.update(address_key(registry_address_at(height), height=height),
                    registry_value(reg))
    _update_policy_leaf(tree, state_container, height)
    _update_timelock_leaves_overlay(tree, state_container, height)
    _update_delegation_leaf_overlay(tree, state_container, height)
    return tree


def build_persistent_tree_with_overlay(state, state_container, db, batch=None,
                                       height=None) -> ContentAddressedStateTree:
    """Rebuild a full content-addressed tree from DB state plus a block overlay.

    Used at the hash migration fork, where every leaf key and node hash changes
    and the incremental tree from the parent cannot be reused. Accounts already
    in the DB are read there and overlaid with this block's changes; new accounts
    in the container are added too. Registry, policy, timelock and delegation
    leaves come from the container.
    """
    if height is None:
        height = getattr(state_container, 'block_number', None)
    tree = ContentAddressedStateTree(db, batch=batch, height=height)
    overlay_index = (build_overlay_index(state_container)
                     if state_container.addresses_state else None)
    seen = set()
    for raw_key, raw_value in list(state._db.db):
        key = bytes(raw_key)
        if key in _RESERVED_DB_KEYS or not is_committed_address(key):
            continue
        if not is_account_record(key, raw_value):
            continue
        account = state_container.addresses_state.get(key)
        if account is None:
            account = _load_account(db, key)
        tree.update(address_key(key, height=height),
                    account_value_overlay(db, key, account, state_container,
                                          overlay_index=overlay_index))
        seen.add(key)
    for address, account in state_container.addresses_state.items():
        if bytes(address) in seen or not is_committed_address(address):
            continue
        tree.update(address_key(address, height=height),
                    account_value_overlay(db, address, account, state_container,
                                          overlay_index=overlay_index))
    reg = getattr(state_container, 'validator_registry', None)
    if reg is not None and len(reg.entries):
        tree.update(address_key(registry_address_at(height), height=height),
                    registry_value(reg))
    _update_policy_leaf(tree, state_container, height)
    _update_timelock_leaves_overlay(tree, state_container, height)
    _update_delegation_leaf_overlay(tree, state_container, height)
    return tree


def _update_delegation_leaf(tree, db, height=None) -> None:
    """Commit the delegation book, or clear the leaf when nobody delegates."""
    try:
        raw = bytes(db.get_raw(DELEGATION_BOOK_ADDRESS))
    except KeyError:
        return
    book = book_from_value(raw)
    if len(book.entries):
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    book_value(book))


def _update_delegation_leaf_overlay(tree, state_container, height=None) -> None:
    book = getattr(state_container, 'delegation_book', None)
    if book is not None and len(book.entries):
        tree.update(address_key(delegation_book_address_at(height), height=height),
                    book_value(book))


def _update_timelock_leaves(tree, records, height=None) -> None:
    """One committed leaf per outstanding lock.

    The set is a working form, not a committed encoding: a block that creates or
    settles one lock rewrites one leaf, so a chain with many locks does not pay
    for all of them on every block.
    """
    for record in (records or ()):
        tree.update(timelock.entry_key(record.timelock, height=height), timelock.entry_value(record))


def _update_timelock_leaves_from_db(tree, db, height=None) -> None:
    try:
        rows = list(db.db.iterator(prefix=timelock.DB_PREFIX))
    except Exception:
        return
    for key, value in rows:
        record = timelock.entry_from_value(value)
        if record is None:
            continue
        lock_id = bytes(key)[len(timelock.DB_PREFIX):]
        tree.update(timelock.entry_key(lock_id, height=height), timelock.entry_value(record))


def _update_timelock_leaves_overlay(tree, state_container, height=None) -> None:
    locks = getattr(state_container, 'timelock_set', None)
    _update_timelock_leaves(tree, locks.records if locks is not None else (), height)


def _update_policy_leaf(tree, state_container, height=None) -> None:
    """Commit the container's record, or clear the leaf when there is none."""
    record = getattr(state_container, 'policy_record', None)
    key = address_key(policy_address_at(height), height=height)
    if record is not None and (record.revision or record.active or record.scheduled):
        tree.update(key, policy_value(record))
    else:
        tree.update(key, None)


class _SnapshotReader:
    """Read account state from a LevelDB snapshot, write tree nodes live.

    The pre-build runs in a background thread while the chain keeps adding
    blocks. Reads come from the snapshot so those blocks cannot change the
    result; new SMT nodes are content-addressed, so writing them to the live
    DB right away is safe.
    """

    def __init__(self, snapshot, db):
        self._snapshot = snapshot
        self._db = db

    @property
    def db(self):
        return self._snapshot

    def get_raw(self, key):
        value = self._snapshot.get(bytes(key), default=None)
        if value is None:
            value = self._db.get_optional(bytes(key))
        if value is None:
            raise KeyError
        return bytes(value)

    def get_optional(self, key):
        value = self._snapshot.get(bytes(key), default=None)
        if value is None:
            value = self._db.get_optional(bytes(key))
        return None if value is None else bytes(value)

    def put_raw(self, key, value, batch=None):
        self._db.put_raw(key, value, batch)

    def delete(self, key, batch=None):
        self._db.delete(key, batch)


def build_persistent_tree_from_snapshot(snapshot, db, height=None,
                                        cancelled=None, flush_every=128):
    """Build a new-format state tree from a DB snapshot in the background.

    Every leaf key and node hash uses the rule at ``height``. Blocks
    committed after the snapshot are replayed on top by the caller. Returns
    None when ``cancelled`` becomes true.
    """
    reader = _SnapshotReader(snapshot, db)
    tree = ContentAddressedStateTree(reader, batch=None, height=height)
    tree.CACHE_LIMIT = max(int(getattr(tree, 'CACHE_LIMIT', 0)), 262144)
    batch = db.get_batch()
    tree.set_batch(batch)
    count = 0
    for raw_key, raw_value in snapshot.iterator():
        key = bytes(raw_key)
        if key in _RESERVED_DB_KEYS or not is_committed_address(key):
            continue
        if not is_account_record(key, raw_value):
            continue
        if cancelled is not None and cancelled():
            return None
        account = _load_account(reader, key)
        tree.update(address_key(key, height=height),
                    account_value_overlay(reader, key, account, None, None))
        count += 1
        if count % max(1, int(flush_every)) == 0:
            db.write_batch(batch)
            tree.commit()
            batch = db.get_batch()
            tree.set_batch(batch)
    registry_leaf = _registry_leaf_value(reader)
    if registry_leaf is not None:
        tree.update(address_key(registry_address_at(height), height=height), registry_leaf)
    policy_leaf = _policy_leaf_value(reader)
    if policy_leaf is not None:
        tree.update(address_key(policy_address_at(height), height=height), policy_leaf)
    _update_timelock_leaves_from_db(tree, reader, height)
    _update_delegation_leaf(tree, reader, height)
    db.write_batch(batch)
    tree.commit()
    tree.set_batch(None)
    return tree
