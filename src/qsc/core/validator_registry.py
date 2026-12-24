# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""On-chain PoS validator registry (registration-gated membership).

The active proposer set is no longer taken from ``config.user.pos_validators``
at every height. Instead, validators register their proposer public key on
chain (via ``RegisterValidatorTransaction``) and the registry is committed to
the state tree under a reserved address. Because the tree is content-addressed,
the registry can be read at any historical state root, which makes proposer
selection deterministic across the chain even as validators join and leave.

The registry is append-only for membership: an entry is never removed, so a
key that has exited cannot be re-registered and rejoining requires a new
proposer key. A voluntary exit writes a ``deregistered_height`` tombstone that
takes the entry out of the proposer and finality sets from that height, while
the entry itself stays committed so the decision is reproducible at every
historical state root.
"""
import hashlib

from qsc.crypto.misc import address_from_pk, keccak512
from qsc.generated import qsc_pb2

# A reserved 32-byte "address" whose state-tree leaf stores the registry. It is
# not a spendable account; it is only a key under which the registry is committed.
POS_REGISTRY_DOMAIN = b'QSC-POS-VALIDATOR-REGISTRY'
POS_REGISTRY_ADDRESS = hashlib.sha256(POS_REGISTRY_DOMAIN).digest()
POS_REGISTRY_ADDRESS_KECCAK = keccak512(POS_REGISTRY_DOMAIN)


def registry_address_at(height=None) -> bytes:
    """Reserved registry leaf address for ``height``."""
    if height is not None:
        from qsc.core import pos
        if int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT):
            return POS_REGISTRY_ADDRESS_KECCAK
    return POS_REGISTRY_ADDRESS

REGISTRY_VALUE_VERSION = b'QSC-VALIDATOR-REGISTRY-V1'

# Hard cap on registry entries. Every entry costs a state proof per block
# during proposer selection, so an unbounded registry is a cheap way to stall
# the chain. The cap covers bonded validators and free attesters together, so
# it sits above ``pos.MAX_FREE_ATTESTERS`` (1,000) plus the 1,024 validator
# slots the bond was sized for.
MAX_VALIDATORS = 1400  # 1,000 free attester slots + 400 bonded validator slots


def registry_value(pbdata: qsc_pb2.ValidatorRegistry) -> bytes:
    """Canonical leaf value committed to the state tree."""
    return REGISTRY_VALUE_VERSION + bytes(pbdata.SerializeToString(deterministic=True))


def registry_from_value(value: bytes) -> qsc_pb2.ValidatorRegistry:
    """Parse a committed leaf value back into a ValidatorRegistry."""
    pbdata = qsc_pb2.ValidatorRegistry()
    if not value:
        return pbdata
    value = bytes(value)
    if value.startswith(REGISTRY_VALUE_VERSION):
        value = value[len(REGISTRY_VALUE_VERSION):]
    if value:
        pbdata.ParseFromString(value)
    return pbdata


def find_by_address(pbdata: qsc_pb2.ValidatorRegistry, address: bytes):
    """Return the entry registered for ``address`` or None."""
    for entry in pbdata.entries:
        if bytes(entry.address) == bytes(address):
            return entry
    return None


def find_by_key_id(pbdata: qsc_pb2.ValidatorRegistry, key_id: str):
    """Return the entry using ``key_id`` or None."""
    for entry in pbdata.entries:
        if str(entry.key_id) == str(key_id):
            return entry
    return None


def find_by_ip(pbdata: qsc_pb2.ValidatorRegistry, ip: bytes, active_only: bool = True,
               height: int = None):
    """Return the entry that claimed ``ip``, or None.

    Entries with an empty ``ip`` make no claim. With ``active_only`` (the
    default) a slashed entry, or one whose voluntary exit has taken effect,
    no longer holds its address. When ``height`` is given an exit scheduled in
    the future still reserves the address until that effective height.
    """
    ip = bytes(ip or b'')
    if not ip:
        return None
    for entry in getattr(pbdata, 'entries', []) or []:
        if bytes(getattr(entry, 'ip', b'') or b'') != ip:
            continue
        if active_only:
            if bool(getattr(entry, 'slashed', False)):
                # A caught key keeps its IP claim: it can never register again,
                # and its address must not become free for a new key.
                return entry
            exit_height = int(getattr(entry, 'deregistered_height', 0) or 0)
            if exit_height and (height is None or int(height) >= exit_height):
                continue
        return entry
    return None


def registry_from_records(records) -> qsc_pb2.ValidatorRegistry:
    """Seed the registry from the bootstrap ``pos_validators`` config records."""
    reg = qsc_pb2.ValidatorRegistry()
    for record in records or []:
        key_id = str(record.get('key_id', '')).strip()
        algorithm = str(record.get('algorithm', ''))
        public_key_hex = str(record.get('public_key', '') or '')
        if not key_id or not public_key_hex:
            continue
        try:
            public_key = bytes.fromhex(public_key_hex)
        except (TypeError, ValueError):
            continue
        entry = reg.entries.add()
        entry.address = address_from_pk(public_key)
        entry.public_key = public_key
        entry.algorithm = algorithm
        entry.key_id = key_id
    return reg


def is_prunable_tombstone(entry, height: int) -> bool:
    """True for a voluntary exit whose effective height has passed.

    A slashed entry is never pruned: it must keep the key out for good. A
    deregistered entry may be removed once the exit has taken effect, so it no
    longer counts toward the registry cap. A key that exited may register again
    later with a fresh bond.
    """
    from qsc.core import pos
    if int(height) < int(pos.REGISTRY_FIX_ACTIVATION_HEIGHT):
        return False
    if bool(getattr(entry, 'slashed', False)):
        return False
    exit_height = int(getattr(entry, 'deregistered_height', 0) or 0)
    return exit_height > 0 and int(height) >= exit_height


def key_id_is_taken(pbdata: qsc_pb2.ValidatorRegistry, key_id: str) -> bool:
    """True if ``key_id`` belongs to an entry or a pruned exited entry."""
    key_id = str(key_id)
    if find_by_key_id(pbdata, key_id) is not None:
        return True
    return key_id in (str(item) for item in
                      getattr(pbdata, 'retired_key_ids', []) or [])


def prune_expired_exits(pbdata: qsc_pb2.ValidatorRegistry, height: int) -> int:
    """Remove voluntary-exit tombstones whose exit height has passed.

    The key_id of each pruned entry stays in ``retired_key_ids``, so a new
    proposer key can never reuse an old finality key_id.
    """
    kept = []
    removed = 0
    retired = [str(item) for item in
               getattr(pbdata, 'retired_key_ids', []) or []]
    for entry in pbdata.entries:
        if is_prunable_tombstone(entry, height):
            removed += 1
            key_id = str(getattr(entry, 'key_id', '') or '')
            if key_id and key_id not in retired:
                retired.append(key_id)
            continue
        kept.append(entry)
    if removed:
        del pbdata.entries[:]
        for entry in kept:
            pbdata.entries.add().CopyFrom(entry)
        del pbdata.retired_key_ids[:]
        for key_id in retired:
            pbdata.retired_key_ids.append(key_id)
    return removed


def registration_has_room(pbdata: qsc_pb2.ValidatorRegistry, height: int) -> bool:
    """Whether a new entry fits after expired exit tombstones are ignored."""
    live = sum(1 for entry in pbdata.entries
               if not is_prunable_tombstone(entry, height))
    return live < MAX_VALIDATORS


def registered_stake_floor(state_container, address: bytes, height: int) -> int:
    """Staked balance a registered key must keep at ``height``.

    Zero when the key holds no active registry entry, has exited, or is an
    attester-only entry. Otherwise a bonded entry keeps the proposer bond.
    This stops a refundable bond from holding a registry slot after the stake
    is withdrawn; the key must deregister first, and the expired exit then
    frees its slot.
    """
    from qsc.core import pos
    height = int(height)
    if height < int(pos.REGISTRY_FIX_ACTIVATION_HEIGHT):
        return 0
    registry = getattr(state_container, 'validator_registry', None)
    if not isinstance(registry, qsc_pb2.ValidatorRegistry):
        return 0
    entry = find_by_address(registry, bytes(address))
    if entry is None:
        return 0
    if bool(getattr(entry, 'slashed', False)):
        return 0
    if int(getattr(entry, 'deregistered_height', 0) or 0) > 0:
        return 0
    if bool(getattr(entry, 'attester_only', False)):
        # Attesters are bond-free and need no balance.
        return 0
    return int(pos.min_stake_at(height))


def add_entry(pbdata: qsc_pb2.ValidatorRegistry, address: bytes,
              public_key: bytes, algorithm: str, key_id: str,
              attester_only: bool = False, ip: bytes = b'',
              prune_height: int = None):
    """Append a validator if it is not already registered.

    Both the address and the ``key_id`` must be unique: ``key_id`` is the
    lookup key of the finality keyring, so allowing duplicates would let one
    entry shadow another signer.

    ``attester_only`` records a bond-free join. It is not the role: the role
    follows stake, so an attester that later stakes ``pos.MIN_STAKE`` becomes a
    proposer with no new registration.

    ``ip`` is the public P2P address the node claims. One active entry holds a
    given address, so one host runs one node of either tier. An empty ``ip``
    claims nothing and never conflicts.

    A free attester needs no voucher. Between
    ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` and
    ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT`` it must hold
    ``pos.ATTESTER_MIN_STAKE`` of its own, which the caller checks; from the
    second height it needs no stake. The tier cap (``pos.MAX_FREE_ATTESTERS``)
    and the one-IP rule are the other limits.
    """
    # All refusal checks run before any prune, so a rejected call never changes
    # the registry.
    if key_id_is_taken(pbdata, key_id):
        return False
    if find_by_ip(pbdata, ip) is not None:
        return False
    existing = find_by_address(pbdata, address)
    if existing is not None:
        rejoin = (prune_height is not None and
                  is_prunable_tombstone(existing, int(prune_height)))
        if not rejoin:
            return False
    if prune_height is not None:
        if not registration_has_room(pbdata, int(prune_height)):
            return False
        prune_expired_exits(pbdata, int(prune_height))
    elif len(pbdata.entries) >= MAX_VALIDATORS:
        return False
    entry = pbdata.entries.add()
    entry.address = bytes(address)
    entry.public_key = bytes(public_key)
    entry.algorithm = str(algorithm)
    entry.key_id = str(key_id)
    if attester_only:
        entry.attester_only = True
    if ip:
        entry.ip = bytes(ip)
    return True


def count_free_attesters(pbdata: qsc_pb2.ValidatorRegistry, staked_lookup=None,
                         min_stake: int = None, height: int = None) -> int:
    """Bond-free entries in the registry, for the ``MAX_FREE_ATTESTERS`` cap.

    ``staked_lookup(address)`` lets the caller leave out a key whose stake now
    meets ``min_stake``: its pay auto-staked to the bond, so it is a proposer
    and no longer holds a free attester slot. Without a lookup every flagged
    entry counts, which is the conservative answer.

    ``height`` lets the caller count only entries that are still active. A
    slashed key and a key whose exit height has passed hold no slot, so the
    tier cannot be filled for good by keys that left or were punished. The
    entry stays in the registry, so neither key can register again.
    """
    total = 0
    for entry in getattr(pbdata, 'entries', []) or []:
        if not bool(getattr(entry, 'attester_only', False)):
            continue
        if height is not None and not entry_is_active(entry, int(height)):
            continue
        if staked_lookup is not None and min_stake is not None:
            try:
                staked = int(staked_lookup(bytes(entry.address)) or 0)
            except Exception:
                staked = 0
            if staked >= int(min_stake):
                continue
        total += 1
    return total


def mark_slashed(pbdata: qsc_pb2.ValidatorRegistry, address: bytes,
                 height: int = 0) -> bool:
    """Tombstone the registry entry for ``address`` after a proven offence."""
    entry = find_by_address(pbdata, bytes(address))
    if entry is None:
        return False
    if entry.slashed:
        return False
    entry.slashed = True
    if height:
        entry.slashed_height = int(height)
    return True


def mark_reinstated(pbdata: qsc_pb2.ValidatorRegistry, address: bytes,
                    height: int) -> bool:
    """Clear the slashed flag and record the height the key returned at.

    Burned stake and dropped delegations stay gone; the key must stake again.
    The height is kept as the cutoff that rejects old slash evidence.
    """
    entry = find_by_address(pbdata, bytes(address))
    if entry is None or not bool(getattr(entry, 'slashed', False)):
        return False
    entry.slashed = False
    entry.slashed_height = int(height)
    return True


def is_slashed(pbdata: qsc_pb2.ValidatorRegistry, address: bytes) -> bool:
    entry = find_by_address(pbdata, bytes(address))
    return bool(entry is not None and getattr(entry, 'slashed', False))


def mark_deregistered(pbdata: qsc_pb2.ValidatorRegistry, address: bytes,
                      effective_height: int) -> bool:
    """Record a voluntary exit that takes effect at ``effective_height``.

    The entry is kept: removing it would let the same key register again in a
    later block and re-enter the set between two heights of the exit window.
    """
    entry = find_by_address(pbdata, bytes(address))
    if entry is None:
        return False
    if bool(getattr(entry, 'slashed', False)):
        return False
    if int(getattr(entry, 'deregistered_height', 0)) > 0:
        return False
    entry.deregistered_height = int(effective_height)
    return True


def record_attester_slot(entry, signed: bool, height: int) -> bool:
    """Count one drawn slot for a free attester; True if it is evicted.

    ``signed`` says whether its signature was in the certificate for that slot.
    The counters cover one eviction window and are judged when the window rolls
    over, so a key that misses a few blocks is safe and a key that is down for
    most of a window leaves the tier. The window index is stored with the
    counters, so every node judges the same window at the same block.
    """
    from qsc.core import pos
    window = int(pos.attester_eviction_window(height))
    evicted = False
    if int(getattr(entry, 'attester_window', 0) or 0) != window:
        # The window that just closed is judged on its own counters, then the
        # new window starts empty. An entry from before the activation height
        # carries window 0 and empty counters, so it is simply moved forward.
        if int(pos.attester_is_evictable(
                int(getattr(entry, 'attester_signed', 0) or 0),
                int(getattr(entry, 'attester_missed', 0) or 0))):
            entry.deregistered_height = int(height)
            evicted = True
        entry.attester_window = window
        entry.attester_signed = 0
        entry.attester_missed = 0
    if not evicted:
        if signed:
            entry.attester_signed = int(getattr(entry, 'attester_signed', 0) or 0) + 1
        else:
            entry.attester_missed = int(getattr(entry, 'attester_missed', 0) or 0) + 1
    return evicted


def deregistered_height(pbdata: qsc_pb2.ValidatorRegistry, address: bytes) -> int:
    entry = find_by_address(pbdata, bytes(address))
    if entry is None:
        return 0
    return int(getattr(entry, 'deregistered_height', 0))


def last_penalized_height(pbdata: qsc_pb2.ValidatorRegistry, address: bytes) -> int:
    entry = find_by_address(pbdata, bytes(address))
    if entry is None:
        return 0
    return int(getattr(entry, 'last_penalized_height', 0))


def mark_penalized(pbdata: qsc_pb2.ValidatorRegistry, address: bytes,
                   window_end: int) -> bool:
    """Record that liveness up to ``window_end`` has been settled."""
    entry = find_by_address(pbdata, bytes(address))
    if entry is None:
        return False
    entry.last_penalized_height = int(window_end)
    return True


def entry_is_active(entry, height: int) -> bool:
    """Whether ``entry`` may propose or sign finality at ``height``."""
    if bool(getattr(entry, 'slashed', False)):
        return False
    exit_height = int(getattr(entry, 'deregistered_height', 0))
    return exit_height == 0 or int(height) < exit_height


def to_validators(pbdata: qsc_pb2.ValidatorRegistry, chain_manager, height: int,
                  min_stake: int = 0, staked_lookup=None, delegated_lookup=None,
                  delegated_out_lookup=None, active_height: int = None):
    """Convert a registry into a sorted list of ``pos.Validator`` objects.

    ``staked_lookup(height, address)`` may be supplied to reuse a batched or
    cached stake source; by default it reads the chain state proof.

    ``delegated_lookup(address)`` returns the stake delegated to that validator
    at the same height. It is added to the validator's weight *after* the
    ``min_stake`` filter, so entry into the proposer set stays an own-bond rule:
    a validator cannot qualify on other people's money.

    ``delegated_out_lookup(address)`` returns the stake that account delegated
    to other validators. That principal already counts in the target's weight,
    so it is removed from the delegator's own stake: each coin is counted once.
    """
    from qsc.core import pos
    if staked_lookup is None:
        staked_lookup = chain_manager.get_staked_balance_at
    rule_height = int(height) if active_height is None else int(active_height)
    validators = []
    for entry in pbdata.entries:
        # A slashed key is tombstoned: it stays in the registry (so it cannot be
        # registered again) but never returns to the proposer or finality set,
        # however much stake the account later accumulates. A voluntary exit is
        # the same idea with a height: the validator keeps proposing until the
        # exit takes effect, then leaves the set for good.
        if not entry_is_active(entry, rule_height):
            continue
        address = bytes(entry.address)
        try:
            stake = int(staked_lookup(int(height), address))
        except Exception:
            stake = 0
        own = stake
        if delegated_out_lookup is not None and rule_height >= int(
                pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT):
            try:
                own = max(0, stake - int(delegated_out_lookup(address) or 0))
            except Exception:
                own = stake
        validators.append(pos.Validator(
            key_id=str(entry.key_id),
            address=address,
            stake=own,
            public_key=bytes(entry.public_key),
            algorithm=str(entry.algorithm)))
    if min_stake:
        validators = [validator for validator in validators
                      if validator.stake >= int(min_stake)]
    if validators and (delegated_lookup is not None or
                       rule_height >= int(pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT)):
        weighted = []
        for validator in validators:
            try:
                delegated = (int(delegated_lookup(validator.address) or 0)
                             if delegated_lookup is not None else 0)
            except Exception:
                delegated = 0
            try:
                out = (int(delegated_out_lookup(validator.address) or 0)
                       if delegated_out_lookup is not None
                       and rule_height >= int(pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT)
                       else 0)
            except Exception:
                out = 0
            staked = int(validator.stake) + out
            weight = pos.delegated_weight(staked, delegated, out, rule_height)
            weighted.append(pos.Validator(
                key_id=validator.key_id,
                address=validator.address,
                stake=int(weight),
                public_key=validator.public_key,
                algorithm=validator.algorithm,
                own_stake=int(validator.stake)))
        validators = weighted
    return sorted(validators, key=lambda validator: validator.address)
