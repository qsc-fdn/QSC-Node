# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""On-chain stake delegation book.

Delegation lets an account back a registered validator with stake it owns. The
coin never moves to the validator's account: it is staked on the *delegator's*
account (``staked_balance``), which keeps the supply invariant and the slashing
rules exactly as they were before delegation existed. What the book records is
the attribution: which validator the delegator's stake counts for.

That attribution has two consensus effects, both of which are pure functions of
committed state, so any node can recompute them from a historical state root:

* **Weight** -- a validator's consensus weight is its own staked balance plus
  the stake delegated to it (``core/pos.validators_from_registry``).
* **Reward split** -- the validator's attester share is divided into a protocol
  commission and pro-rata payments to its delegators, which are emitted as
  additional coinbase entries (``core/pos.attester_distribution``).

The book is committed under a reserved 32-byte key, like the validator registry
and the policy record, so it participates in the state root without changing the
account leaf encoding. Before the activation height the leaf does not exist and
the state root is byte-identical to a pre-delegation node's.
"""
import hashlib

from qsc.generated import qsc_pb2

# Reserved 32-byte "address" whose state-tree leaf stores the delegation book.
# Not a spendable account: only a key under which the book is committed.
from qsc.crypto.misc import keccak512

DELEGATION_BOOK_DOMAIN = b'QSC-POS-DELEGATION-BOOK'
DELEGATION_BOOK_ADDRESS = hashlib.sha256(DELEGATION_BOOK_DOMAIN).digest()
DELEGATION_BOOK_ADDRESS_KECCAK = keccak512(DELEGATION_BOOK_DOMAIN)


def delegation_book_address_at(height=None) -> bytes:
    if height is not None:
        from qsc.core import pos
        if int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT):
            return DELEGATION_BOOK_ADDRESS_KECCAK
    return DELEGATION_BOOK_ADDRESS

BOOK_VALUE_VERSION = b'QSC-DELEGATION-BOOK-V1'

# Hard cap on delegation entries. Each entry is a plausible reward recipient, so
# the coinbase grows with it, and the whole book is one state proof per block.
MAX_DELEGATIONS = 1024


def book_value(pbdata: qsc_pb2.DelegationBook) -> bytes:
    """Canonical leaf value committed to the state tree.

    Entries are sorted by (delegator, validator), so the committed bytes do not
    depend on the order entries were created in or on the position a revert
    restores one to. Sorting here rather than on write keeps every reader of a
    leaf (proofs, snapshots) looking at the same canonical form.
    """
    canonical = qsc_pb2.DelegationBook()
    for entry in sorted(pbdata.entries,
                        key=lambda item: (bytes(item.delegator), bytes(item.validator))):
        canonical.entries.add().CopyFrom(entry)
    return BOOK_VALUE_VERSION + bytes(canonical.SerializeToString(deterministic=True))


def book_from_value(value: bytes) -> qsc_pb2.DelegationBook:
    """Parse a committed leaf value back into a DelegationBook."""
    pbdata = qsc_pb2.DelegationBook()
    if not value:
        return pbdata
    value = bytes(value)
    if value.startswith(BOOK_VALUE_VERSION):
        value = value[len(BOOK_VALUE_VERSION):]
    if value:
        pbdata.ParseFromString(value)
    return pbdata


def _entry(pbdata: qsc_pb2.DelegationBook, delegator: bytes, validator: bytes):
    delegator = bytes(delegator)
    validator = bytes(validator)
    for entry in pbdata.entries:
        if bytes(entry.delegator) == delegator and bytes(entry.validator) == validator:
            return entry
    return None


def amount_of(pbdata: qsc_pb2.DelegationBook, delegator: bytes, validator: bytes) -> int:
    """Stake ``delegator`` has delegated to ``validator``."""
    entry = _entry(pbdata, delegator, validator)
    return int(entry.amount) if entry is not None else 0


def delegated_in(pbdata: qsc_pb2.DelegationBook, validator: bytes) -> int:
    """Total stake delegated to ``validator`` by every delegator."""
    validator = bytes(validator)
    return sum(int(entry.amount) for entry in pbdata.entries
               if bytes(entry.validator) == validator)


def delegated_out(pbdata: qsc_pb2.DelegationBook, delegator: bytes) -> int:
    """Total stake ``delegator`` has delegated to every validator."""
    delegator = bytes(delegator)
    return sum(int(entry.amount) for entry in pbdata.entries
               if bytes(entry.delegator) == delegator)


def delegators_of(pbdata: qsc_pb2.DelegationBook, validator: bytes) -> list:
    """``[(delegator, amount), ...]`` for one validator, sorted by delegator.

    Sorted so the reward split is independent of the order entries were added
    in: a coinbase must be reproducible from the book alone.
    """
    validator = bytes(validator)
    pairs = [(bytes(entry.delegator), int(entry.amount))
             for entry in pbdata.entries
             if bytes(entry.validator) == validator and int(entry.amount) > 0]
    pairs.sort(key=lambda pair: pair[0])
    return pairs


def delegated_totals(pbdata: qsc_pb2.DelegationBook) -> dict:
    """``{validator_address: delegated_stake}`` for every validator with stake."""
    totals = {}
    for entry in pbdata.entries:
        if int(entry.amount) <= 0:
            continue
        validator = bytes(entry.validator)
        totals[validator] = totals.get(validator, 0) + int(entry.amount)
    return totals


def delegated_out_totals(pbdata: qsc_pb2.DelegationBook) -> dict:
    """``{delegator_address: delegated_stake}`` for every delegator with stake.

    Used to keep a validator's own weight from counting the principal it gave
    to another validator a second time.
    """
    totals = {}
    for entry in pbdata.entries:
        if int(entry.amount) <= 0:
            continue
        delegator = bytes(entry.delegator)
        totals[delegator] = totals.get(delegator, 0) + int(entry.amount)
    return totals


def add(pbdata: qsc_pb2.DelegationBook, delegator: bytes, validator: bytes,
        amount: int) -> bool:
    """Add ``amount`` to a delegation, merging into an existing entry.

    Returns False when the book is full and the pair is new, so the caller can
    reject the transaction rather than commit a partial delegation.
    """
    amount = int(amount)
    if amount <= 0:
        return False
    delegator = bytes(delegator)
    validator = bytes(validator)
    entry = _entry(pbdata, delegator, validator)
    if entry is not None:
        entry.amount = int(entry.amount) + amount
        return True
    if len(pbdata.entries) >= MAX_DELEGATIONS:
        return False
    entry = pbdata.entries.add()
    entry.delegator = delegator
    entry.validator = validator
    entry.amount = amount
    return True


def delegators_of_records(pbdata: qsc_pb2.DelegationBook, delegator: bytes) -> list:
    """Entries ``delegator`` made, sorted by validator, for deterministic encoding."""
    delegator = bytes(delegator)
    entries = [entry for entry in pbdata.entries
               if bytes(entry.delegator) == delegator and int(entry.amount) > 0]
    entries.sort(key=lambda entry: bytes(entry.validator))
    return entries


def drop_delegator(pbdata: qsc_pb2.DelegationBook, delegator: bytes) -> int:
    """Remove every delegation made by ``delegator``; returns entries removed.

    Used when the delegator's stake is burned: the coin that backed the
    delegation no longer exists, so keeping the entry would leave the validator
    with weight it is not backed for.
    """
    delegator = bytes(delegator)
    keep = [entry for entry in pbdata.entries if bytes(entry.delegator) != delegator]
    removed = len(pbdata.entries) - len(keep)
    if removed:
        del pbdata.entries[:]
        pbdata.entries.extend(keep)
    return removed


def drop_validator(pbdata: qsc_pb2.DelegationBook, validator: bytes) -> list:
    """Remove every entry that points at ``validator``.

    Returns ``[(delegator, amount), ...]`` sorted by delegator, so the caller
    can carry the entries for a revert. Used when the key is slashed: a slashed
    key never proposes again, so keeping its backing would hold book slots for
    weight the chain cannot use. The coin stays staked on the delegator's own
    account, which is free to delegate again.
    """
    validator = bytes(validator)
    dropped = [(bytes(entry.delegator), int(entry.amount))
               for entry in pbdata.entries
               if bytes(entry.validator) == validator and int(entry.amount) > 0]
    if not dropped:
        return dropped
    keep = [entry for entry in pbdata.entries if bytes(entry.validator) != validator]
    del pbdata.entries[:]
    pbdata.entries.extend(keep)
    dropped.sort(key=lambda pair: pair[0])
    return dropped


def trim_plan(pbdata: qsc_pb2.DelegationBook, delegator: bytes,
              keep: int) -> list:
    """The cut a delegator's book would take to fit inside ``keep`` units.

    Returns ``[(validator, amount), ...]`` in the order the cut takes them:
    entries sorted by validator, so every node removes the same amount from the
    same entry. Empty when the delegator already holds ``keep`` or less.
    """
    delegator = bytes(delegator)
    shortfall = delegated_out(pbdata, delegator) - max(0, int(keep))
    plan = []
    if shortfall <= 0:
        return plan
    pairs = [(bytes(entry.validator), int(entry.amount))
             for entry in pbdata.entries
             if bytes(entry.delegator) == delegator and int(entry.amount) > 0]
    pairs.sort(key=lambda pair: pair[0])
    for validator, amount in pairs:
        if shortfall <= 0:
            break
        take = min(amount, shortfall)
        plan.append((validator, take))
        shortfall -= take
    return plan


def trim_out(pbdata: qsc_pb2.DelegationBook, delegator: bytes,
             keep: int) -> list:
    """Apply ``trim_plan`` to the book and return the entries it removed."""
    plan = trim_plan(pbdata, delegator, keep)
    for validator, amount in plan:
        subtract(pbdata, delegator, validator, amount)
    return plan


def subtract(pbdata: qsc_pb2.DelegationBook, delegator: bytes, validator: bytes,
             amount: int) -> bool:
    """Remove ``amount`` from a delegation, dropping the entry when it hits zero."""
    amount = int(amount)
    if amount <= 0:
        return False
    entry = _entry(pbdata, delegator, validator)
    if entry is None or int(entry.amount) < amount:
        return False
    remaining = int(entry.amount) - amount
    if remaining == 0:
        for index, item in enumerate(pbdata.entries):
            if bytes(item.delegator) == bytes(delegator) and \
                    bytes(item.validator) == bytes(validator):
                del pbdata.entries[index]
                break
    else:
        entry.amount = remaining
    return True
