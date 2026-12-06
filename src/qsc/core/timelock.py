# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Timelocked, optionally hash-conditional payments.

A lock moves coin out of the sender's balance into an **escrow account** whose
address is derived from the lock id. No key controls that address, so the sender
cannot spend the coin twice and a stranger cannot take it: the only two ways out
are the two transactions defined here, and both are checked against the record
committed at the lock's creation.

The record itself is committed under a reserved state-tree leaf, like the
validator registry and the delegation book, so every historical root says which
escrows were still outstanding. Because the coin sits in a normal account
balance, the supply accounting, the state commitment and the account encodings
are all unchanged; the leaf only holds attribution and the release conditions.

A lock releases two ways:

* the **beneficiary** claims it at or after ``unlock_height`` (and, if the lock
  was created with ``secret_hash``, only with the preimage), or
* the **sender** takes it back at or after ``refund_height`` if it was never
  claimed.

``refund_height`` is strictly after ``unlock_height``, so the beneficiary always
has a window in which the claim is the only possible spend. That window is what
makes the primitive usable for escrow and for the settlement leg of a payment
channel.
"""
import hashlib

from qsc.crypto.misc import address_from_pk, sha256
from qsc.generated import qsc_pb2

# Reserved 32-byte key whose state-tree leaf stores the outstanding locks.
TIMELOCK_SET_ADDRESS = hashlib.sha256(b'QSC-TIMELOCK-SET').digest()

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


def escrow_address(timelock: bytes) -> bytes:
    """Address that holds one lock's coin; derived from the lock id.

    Deterministic, so every node agrees. It is built through the normal address
    derivation (a 64-byte account address) so the escrow is an ordinary
    committed account -- a bare hash is not a valid address and would not be
    part of the state root, which would make the escrowed coin invisible to
    consensus. No key pair is published for it, so no signature can move the
    coin: only the claim and refund transactions can.
    """
    seed = (sha256(ESCROW_DOMAIN + bytes(timelock)) +
            sha256(b'QSC-TIMELOCK-ESCROW-KEY' + bytes(timelock)))
    return address_from_pk(seed)


def secret_hash(secret: bytes) -> bytes:
    return sha256(bytes(secret))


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
