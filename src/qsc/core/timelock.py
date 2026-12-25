# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Timelocked, optionally hash-conditional payments.

A lock moves coin out of the sender's balance into an **escrow account** whose
address is derived from the lock id. No key controls that address, so the sender
cannot spend the coin twice and a stranger cannot take it: the only two ways out
are the two transactions defined here, and both are checked against the record
committed at the lock's creation.

Each record is committed under its own state-tree leaf, keyed by a hash of the
lock id, so a block that creates or settles one lock rewrites one small leaf
instead of serialising every outstanding lock: the cost of a lock no longer
grows with the number of locks. Because the coin sits in a normal account
balance, the supply accounting, the state commitment and the account encodings
are all unchanged; a leaf only holds attribution and the release conditions.

The bulk ``TimelockSet`` message is still the working form a block loads, mutates
and hands to the snapshot export; it is not what the state root commits.

A lock releases two ways:

* the **beneficiary** claims it at or after ``unlock_height`` (and, if the lock
  was created with ``secret_hash``, only with the preimage), or
* the **sender** takes it back at or after ``refund_height`` if it was never
  claimed.

``refund_height`` is strictly after ``unlock_height``, so the beneficiary always
has a window in which the claim is the only possible spend. That window is what
makes the primitive usable for escrow and for the settlement leg of a payment
channel.

The ``secret_hash`` digest is length-tagged: 64 bytes is legacy Keccak-512
(the version-2 rule since the hash-migration fork) and 32 bytes is SHA-256.
A version-2 lock may only carry the 32-byte SHA-256 form from
``pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT`` onward; that is what lets one secret
hash-link a QSC lock to a SHA-256 HTLC on another chain. The height gate
lives in the create/claim transactions, not here: this module only knows how
to hash and verify each form.
"""
from qsc.crypto.misc import (KECCAK512_ACTIVATION_HEIGHT, address_from_pk,
                             sha256, hash_for_height)
from qsc.generated import qsc_pb2

# One committed leaf per outstanding lock, so an update is O(1) in the number
# of locks. The key is a domain-separated hash of the lock id: a lock id is a
# transaction hash, and committing it directly would let a caller aim a lock at
# an account's tree key.
ENTRY_VERSION = b'QSC-TIMELOCK-ENTRY-V1'
ENTRY_KEY_DOMAIN = b'QSC-TIMELOCK-KEY-V1'

# Local state-DB row prefix for the same records. Not committed (the tree leaves
# above are), so a node can enumerate the set for its own bookkeeping and for a
# snapshot export without the state root depending on the row layout.
DB_PREFIX = b'timelock_'

# Local undo row for one timelock settlement. A fresh revert container cannot
# reconstruct how much an earlier transaction in the same block paid into the
# escrow, so the exact swept amount is kept beside the block until it is
# reverted. It is not committed and does not affect the state root.
SETTLED_DB_PREFIX = b'qsc_timelock_settled_'
SETTLED_BYTES = 16

# Bulk form, used by the snapshot protocol and by tests. The state root commits
# the per-entry leaves, not this encoding.
SET_VALUE_VERSION = b'QSC-TIMELOCK-SET-V1'

# Hard cap on outstanding locks: the whole set is one state proof per block and
# every lock is a potential claim, so an unbounded set is a cheap way to make
# blocks expensive.
MAX_TIMELOCKS = 1024

ESCROW_DOMAIN = b'QSC-TIMELOCK-ESCROW-V1'


def set_value(pbdata: qsc_pb2.TimelockSet) -> bytes:
    """Canonical leaf value committed to the state tree.

    Records are sorted by id, so the committed bytes do not depend on the order
    in which locks were created or on the position a revert restores one to.
    Two nodes that hold the same locks always commit the same leaf.
    """
    canonical = qsc_pb2.TimelockSet()
    for record in sorted(pbdata.records, key=lambda item: bytes(item.timelock)):
        canonical.records.add().CopyFrom(record)
    return SET_VALUE_VERSION + bytes(canonical.SerializeToString(deterministic=True))


def set_from_value(value: bytes) -> qsc_pb2.TimelockSet:
    """Parse a committed leaf value back into a TimelockSet."""
    pbdata = qsc_pb2.TimelockSet()
    if not value:
        return pbdata
    value = bytes(value)
    if value.startswith(SET_VALUE_VERSION):
        value = value[len(SET_VALUE_VERSION):]
    if value:
        pbdata.ParseFromString(value)
    return pbdata


def entry_key(lock_id: bytes, height=None) -> bytes:
    """State-tree key for one lock's committed record."""
    return hash_for_height(ENTRY_KEY_DOMAIN + bytes(lock_id), height)


def entry_db_key(lock_id: bytes) -> bytes:
    return DB_PREFIX + bytes(lock_id)


def settled_db_key(txhash: bytes) -> bytes:
    return SETTLED_DB_PREFIX + bytes(txhash)


def put_settled_amount(state, batch, txhash: bytes, amount: int) -> None:
    """Remember the exact escrow amount swept by one settlement transaction."""
    database = getattr(state, '_db', None)
    if database is None:
        return
    database.put_raw(settled_db_key(txhash),
                     int(amount).to_bytes(SETTLED_BYTES, 'big'), batch)


def read_settled_amount(state, txhash: bytes):
    """Swept amount for ``txhash``, or None when no undo row is stored."""
    database = getattr(state, '_db', None)
    getter = getattr(database, 'get_optional', None)
    if not callable(getter):
        return None
    try:
        raw = getter(settled_db_key(txhash))
    except Exception:
        return None
    if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) != SETTLED_BYTES:
        return None
    return int.from_bytes(bytes(raw), 'big')


def remove_settled_amount(state, txhash: bytes, batch=None) -> bool:
    """Drop the settlement undo row during a revert."""
    database = getattr(state, '_db', None)
    getter = getattr(database, 'get_optional', None)
    deleter = getattr(database, 'delete', None)
    if not callable(getter) or not callable(deleter):
        return False
    key = settled_db_key(txhash)
    try:
        raw = getter(key)
    except Exception:
        return False
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return False
    try:
        deleter(key, batch)
    except Exception:
        return False
    return True


def entry_value(record) -> bytes:
    """Canonical committed leaf value for one record."""
    return ENTRY_VERSION + bytes(record.SerializeToString(deterministic=True))


def entry_from_value(value: bytes):
    """Parse one committed entry leaf; None when it is not an entry."""
    value = bytes(value or b'')
    if not value.startswith(ENTRY_VERSION):
        return None
    record = qsc_pb2.TimelockRecord()
    try:
        record.ParseFromString(value[len(ENTRY_VERSION):])
    except Exception:
        return None
    return record


def record_ids(pbdata: qsc_pb2.TimelockSet) -> set:
    """The ids in a working set, for diffing one block's changes."""
    return {bytes(record.timelock) for record in pbdata.records}


def changes(pbdata: qsc_pb2.TimelockSet, previous_ids) -> tuple:
    """``(added, removed)`` ids between the parent's set and this one.

    A record's content never changes after creation, so an id that is present on
    both sides is unchanged and needs no leaf write.
    """
    current = record_ids(pbdata)
    previous = {bytes(lock) for lock in (previous_ids or ())}
    return current - previous, previous - current


def escrow_address(timelock: bytes, height=None) -> bytes:
    """Address that holds one lock's coin; derived from the lock id.

    Deterministic, so every node agrees. It is built through the normal address
    derivation (a 64-byte account address) so the escrow is an ordinary
    committed account -- a bare hash is not a valid address and would not be
    part of the state root, which would make the escrowed coin invisible to
    consensus. No key pair is published for it, so no signature can move the
    coin: only the claim and refund transactions can.
    """
    seed = (hash_for_height(ESCROW_DOMAIN + bytes(timelock), height) +
            hash_for_height(b'QSC-TIMELOCK-ESCROW-KEY' + bytes(timelock), height))
    # Before the fork both hashes are 32 bytes, so the seed is 64 bytes and
    # address_from_pk takes its stateless-key branch. At and after the fork
    # both hashes are 64 bytes: fold the seed back to 64 bytes so the same
    # branch is used and the escrow stays an ordinary account address.
    if len(seed) != 64:
        seed = hash_for_height(seed, height)
    return address_from_pk(seed)


def secret_hash(secret: bytes, height=None, version=None) -> bytes:
    """Hash a timelock secret with the rule for an explicit height or version.

    A pre-fork lock (version 1, height below ``KECCAK512_ACTIVATION_HEIGHT``)
    uses SHA-256; a post-fork lock (version 2) uses 64-byte legacy Keccak-512.
    Callers must state which rule they use: omitting both arguments is an error
    so a post-fork lock cannot silently get a 32-byte pre-fork digest.
    """
    if height is None:
        if version is None:
            raise ValueError('secret_hash needs an explicit height or transaction version')
        from qsc.core import pos
        height = (int(pos.KECCAK512_ACTIVATION_HEIGHT)
                  if int(version) >= 2 else 0)
    return hash_for_height(bytes(secret), height)


def sha256_secret_hash(secret: bytes) -> bytes:
    """32-byte SHA-256 digest of a timelock secret.

    This is the form a cross-chain HTLC commits to when the other leg
    (Ethereum/Garden) verifies SHA-256. A version-2 lock may carry it only
    from ``pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT``; see
    :func:`verify_secret` for the length-tagged dispatch.
    """
    return sha256(bytes(secret))


def secret_hash_for_digest(secret: bytes, digest: bytes) -> bytes:
    """Hash ``secret`` with the scheme ``digest``'s length tags.

    32 bytes -> SHA-256, 64 bytes -> legacy Keccak-512 (via
    ``hash_for_height`` at the fork height). Any other length is not a
    timelock digest this chain recognises and raises ``ValueError``, so a
    malformed record can never be matched by accident.
    """
    digest = bytes(digest or b'')
    if len(digest) == 32:
        return sha256_secret_hash(secret)
    if len(digest) == 64:
        return hash_for_height(bytes(secret), KECCAK512_ACTIVATION_HEIGHT)
    raise ValueError('timelock secret_hash must be 32 or 64 bytes, got %d'
                     % len(digest))


def verify_secret(secret: bytes, digest: bytes) -> bool:
    """True when ``secret`` is the preimage of the length-tagged ``digest``.

    Dispatches on the digest length alone (32 = SHA-256, 64 = Keccak-512),
    independent of transaction version or height; callers enforce any
    activation-height gate. A digest of any other length never verifies.
    """
    digest = bytes(digest or b'')
    if len(digest) not in (32, 64):
        return False
    return secret_hash_for_digest(secret, digest) == digest


def find(pbdata: qsc_pb2.TimelockSet, timelock: bytes):
    """Return the record for ``timelock`` or None."""
    timelock = bytes(timelock)
    for record in pbdata.records:
        if bytes(record.timelock) == timelock:
            return record
    return None


def add(pbdata: qsc_pb2.TimelockSet, timelock: bytes, sender: bytes,
        beneficiary: bytes, escrow: bytes, amount: int, unlock_height: int,
        refund_height: int, secret_digest: bytes = b'') -> bool:
    """Append a lock. Returns False when the id exists or the set is full."""
    timelock = bytes(timelock)
    if int(amount) <= 0:
        return False
    if find(pbdata, timelock) is not None:
        return False
    if len(pbdata.records) >= MAX_TIMELOCKS:
        return False
    record = pbdata.records.add()
    record.timelock = timelock
    record.sender = bytes(sender)
    record.beneficiary = bytes(beneficiary)
    record.escrow = bytes(escrow)
    record.amount = int(amount)
    record.unlock_height = int(unlock_height)
    record.refund_height = int(refund_height)
    record.secret_hash = bytes(secret_digest or b'')
    return True


def restore(pbdata: qsc_pb2.TimelockSet, record) -> bool:
    """Put a settled record back, for a revert. Fields are copied verbatim."""
    if find(pbdata, bytes(record.timelock)) is not None:
        return False
    pbdata.records.add().CopyFrom(record)
    return True


def remove(pbdata: qsc_pb2.TimelockSet, timelock: bytes) -> bool:
    """Drop a settled lock, so it can never be spent a second time."""
    timelock = bytes(timelock)
    for index, record in enumerate(pbdata.records):
        if bytes(record.timelock) == timelock:
            del pbdata.records[index]
            return True
    return False
