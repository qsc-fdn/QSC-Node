# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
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
from qsc.core.delegation import DELEGATION_BOOK_ADDRESS, book_from_value, book_value
from qsc.core.state_tree import ContentAddressedStateTree, SparseMerkleTree, address_key
from qsc.core.policy import (POLICY_ADDRESS, policy_from_value, policy_value)
from qsc.core.validator_registry import (POS_REGISTRY_ADDRESS, registry_from_value,
                                         registry_value)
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


def state_root(address_states: dict) -> bytes:
    """Compute the root for ``{address: account_state}`` (no auxiliary DB state)."""
    tree = SparseMerkleTree()
    for address, address_state in address_states.items():
        if is_committed_address(address):
            tree.update(address_key(address), account_value(address_state))
    return tree.root


def account_proof(tree: SparseMerkleTree, address: bytes) -> dict:
    return tree.prove(address_key(address))


def verify_account_proof(address: bytes, value: bytes, siblings: list, root: bytes) -> bool:
    return SparseMerkleTree.verify_proof(address_key(address), value, siblings, root)


def is_committed_address(address: bytes) -> bool:
    """Commits normal accounts, the 32-byte max-supply marker and the registry."""
    if not isinstance(address, (bytes, bytearray)):
        return False
    return (bytes(address) == ZERO_ADDRESS
            or bytes(address) == POS_REGISTRY_ADDRESS
            or bytes(address) == POLICY_ADDRESS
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


def state_root_from_state(state) -> bytes:
    """Compute the root over all committed accounts (including auxiliary state)."""
    tree = SparseMerkleTree()
    for key, _ in list(state._db.db):
        if bytes(key) in (POS_REGISTRY_ADDRESS, POLICY_ADDRESS, DELEGATION_BOOK_ADDRESS):
            continue
        if not is_committed_address(key):
            continue
        account = _load_account(state._db, key)
        tree.update(address_key(key), account_value_db(state._db, key, account))
    registry_leaf = _registry_leaf_value(state._db)
    if registry_leaf is not None:
        tree.update(address_key(POS_REGISTRY_ADDRESS), registry_leaf)
    policy_leaf = _policy_leaf_value(state._db)
    if policy_leaf is not None:
        tree.update(address_key(POLICY_ADDRESS), policy_leaf)
    _update_timelock_leaves_from_db(tree, state._db)
    _update_delegation_leaf(tree, state._db)
    return tree.root


def build_persistent_tree(state, db, batch=None) -> ContentAddressedStateTree:
    tree = ContentAddressedStateTree(db, batch=batch)
    for key, _ in list(state._db.db):
        if bytes(key) in (POS_REGISTRY_ADDRESS, POLICY_ADDRESS, DELEGATION_BOOK_ADDRESS):
            continue
        if not is_committed_address(key):
            continue
        account = _load_account(db, key)
        tree.update(address_key(key), account_value_db(db, key, account))
    registry_leaf = _registry_leaf_value(db)
    if registry_leaf is not None:
        tree.update(address_key(POS_REGISTRY_ADDRESS), registry_leaf)
    policy_leaf = _policy_leaf_value(db)
    if policy_leaf is not None:
        tree.update(address_key(POLICY_ADDRESS), policy_leaf)
    _update_timelock_leaves_from_db(tree, db)
    _update_delegation_leaf(tree, db)
    return tree


def build_persistent_tree_from_accounts(state, accounts: dict, db, batch=None) -> ContentAddressedStateTree:
    tree = ContentAddressedStateTree(db, batch=batch)
    for address, account in accounts.items():
        if is_committed_address(address):
            tree.update(address_key(address), account_value(account))
    return tree


def root_for_container(db, state_container) -> bytes:
    tree = SparseMerkleTree()
    overlay_index = build_overlay_index(state_container) if state_container.addresses_state else None
    for address, account in state_container.addresses_state.items():
        if is_committed_address(address):
            tree.update(address_key(address),
                        account_value_overlay(db, address, account, state_container,
                                              overlay_index=overlay_index))
    reg = getattr(state_container, 'validator_registry', None)
    if reg is not None and len(reg.entries):
        tree.update(address_key(POS_REGISTRY_ADDRESS), registry_value(reg))
    _update_policy_leaf(tree, state_container)
    _update_timelock_leaves_overlay(tree, state_container)
    _update_delegation_leaf_overlay(tree, state_container)
    return tree.root


def build_persistent_tree_from_container(state, state_container, db, batch=None) -> ContentAddressedStateTree:
    tree = ContentAddressedStateTree(db, batch=batch)
    overlay_index = build_overlay_index(state_container) if state_container.addresses_state else None
    for address, account in state_container.addresses_state.items():
        if is_committed_address(address):
            tree.update(address_key(address),
                        account_value_overlay(db, address, account, state_container,
                                              overlay_index=overlay_index))
    reg = getattr(state_container, 'validator_registry', None)
    if reg is not None and len(reg.entries):
        tree.update(address_key(POS_REGISTRY_ADDRESS), registry_value(reg))
    _update_policy_leaf(tree, state_container)
    _update_timelock_leaves_overlay(tree, state_container)
    _update_delegation_leaf_overlay(tree, state_container)
    return tree


def _update_delegation_leaf(tree, db) -> None:
    """Commit the delegation book, or clear the leaf when nobody delegates."""
    try:
        raw = bytes(db.get_raw(DELEGATION_BOOK_ADDRESS))
    except KeyError:
        return
    book = book_from_value(raw)
    if len(book.entries):
        tree.update(address_key(DELEGATION_BOOK_ADDRESS), book_value(book))


def _update_delegation_leaf_overlay(tree, state_container) -> None:
    book = getattr(state_container, 'delegation_book', None)
    if book is not None and len(book.entries):
        tree.update(address_key(DELEGATION_BOOK_ADDRESS), book_value(book))


def _update_timelock_leaves(tree, records) -> None:
    """One committed leaf per outstanding lock.

    The set is a working form, not a committed encoding: a block that creates or
    settles one lock rewrites one leaf, so a chain with many locks does not pay
    for all of them on every block.
    """
    for record in (records or ()):
        tree.update(timelock.entry_key(record.timelock), timelock.entry_value(record))


def _update_timelock_leaves_from_db(tree, db) -> None:
    try:
        rows = list(db.db.iterator(prefix=timelock.DB_PREFIX))
    except Exception:
        return
    for key, value in rows:
        record = timelock.entry_from_value(value)
        if record is None:
            continue
        lock_id = bytes(key)[len(timelock.DB_PREFIX):]
        tree.update(timelock.entry_key(lock_id), timelock.entry_value(record))


def _update_timelock_leaves_overlay(tree, state_container) -> None:
    locks = getattr(state_container, 'timelock_set', None)
    _update_timelock_leaves(tree, locks.records if locks is not None else ())


def _update_policy_leaf(tree, state_container) -> None:
    """Commit the container's record, or clear the leaf when there is none."""
    record = getattr(state_container, 'policy_record', None)
    if record is not None and (record.revision or record.active or record.scheduled):
        tree.update(address_key(POLICY_ADDRESS), policy_value(record))
    else:
        tree.update(address_key(POLICY_ADDRESS), None)
