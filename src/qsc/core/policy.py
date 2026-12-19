# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""On-chain governance policy record (docs/governance.rst §3, §4).

One reserved 32-byte address holds a deterministic protobuf record, committed
verbatim as a single state-tree leaf. Absent record means "compiled defaults", so
a chain that has never written policy behaves exactly as it did before the
feature existed.

The node is deliberately dumb here: it validates that an update carries enough
approval weight under the rule *already in force*, and that the resulting record
is well formed. It never interprets why a change was made, who proposed it, or
whether it was discussed.
"""
import hashlib
from typing import Callable, NamedTuple

from qsc.generated import qsc_pb2

# Reserved address for the committed record. Not a spendable account.
from qsc.crypto.misc import keccak512, hash_for_height

POLICY_ADDRESS_DOMAIN = b'QSC-POLICY-REGISTRY'
POLICY_ADDRESS = hashlib.sha256(POLICY_ADDRESS_DOMAIN).digest()
POLICY_ADDRESS_KECCAK = keccak512(POLICY_ADDRESS_DOMAIN)


def policy_address_at(height=None) -> bytes:
    if height is not None:
        from qsc.core import pos
        if int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT):
            return POLICY_ADDRESS_KECCAK
    return POLICY_ADDRESS

POLICY_VALUE_VERSION = b'QSC-POLICY-V1'

# Namespaces this binary understands. An unknown namespace is rejected, not
# ignored: a node that cannot interpret a policy must not commit it. Adding a
# governed knob is one entry in ``NAMESPACES`` below (a reader, plus a hook when
# the record caches the value), never an edit to validation and apply.
NS_SIGNATURE_SCHEMES = 'consensus.signature_schemes'
NS_APPROVAL = 'governance.approval'

# Every algorithm that can author a signature consensus accepts: the four PQ
# transaction schemes plus ed25519, which is allowed as a validator key
# (``RegisterValidatorTransaction``) and can therefore propose, attest and vote.
SIGNATURE_SCHEME_KEYS = (
    'slh_dsa_sha2_256s',
    'ml_dsa_44',
    'ml_dsa_65',
    'ml_dsa_87',
    'ed25519',
)
SCHEME_ENABLED = b'enabled'
SCHEME_DISABLED = b'disabled'
APPROVAL_RULE_KEY = 'rule'

POLICY_MIN_DELAY = 10_000          # blocks; must exceed the operator upgrade window
# Putting a retired scheme back into service. A retirement cannot be promised to
# holders and then reversed inside the window they were given, and a key that
# leaked while the scheme was out of service must not become spendable again
# without notice, so a re-enable waits four times as long as a retirement.
POLICY_REENABLE_MIN_DELAY = 4 * POLICY_MIN_DELAY
MAX_ACTIVE_ENTRIES = 256
MAX_SCHEDULED_ENTRIES = 64
MAX_NAME_BYTES = 64
MAX_VALUE_BYTES = 512
MAX_CHANGES_PER_UPDATE = 16
MAX_DESCRIPTION_BYTES = 512

APPROVAL_DIGEST_DOMAIN = b'QSC-POLICY-APPROVAL-V1'

#: Domain the transaction signature itself covers (see Transaction.sign).
TX_DOMAIN = b'QSC-TX-V2'


class PolicyError(ValueError):
    """The update or record is not well formed; the transaction is invalid."""


# --- record codec ------------------------------------------------------------


def policy_value(record: qsc_pb2.PolicyRecord) -> bytes:
    """Canonical committed leaf value."""
    return POLICY_VALUE_VERSION + bytes(record.SerializeToString(deterministic=True))


def policy_from_value(value: bytes) -> qsc_pb2.PolicyRecord:
    """Parse a committed leaf value. Returns an empty record for empty input."""
    record = qsc_pb2.PolicyRecord()
    if not value:
        return record
    value = bytes(value)
    if value.startswith(POLICY_VALUE_VERSION):
        value = value[len(POLICY_VALUE_VERSION):]
    if value:
        record.ParseFromString(value)
    return record


def empty_record() -> qsc_pb2.PolicyRecord:
    return qsc_pb2.PolicyRecord()


# --- namespace readers -------------------------------------------------------


def scheme_key(scheme: str) -> str:
    return scheme if scheme in SIGNATURE_SCHEME_KEYS else ''


class Namespace(NamedTuple):
    """One governed namespace.

    ``read`` validates a value before it enters the record; ``apply`` runs on the
    namespace after an update is promoted, for namespaces whose value the record
    caches (the approval rule does; the scheme map is read from the entries).
    """

    read: Callable[[str, bytes], None]
    apply: Callable = None


def _read_scheme(key: str, value: bytes) -> None:
    if key not in SIGNATURE_SCHEME_KEYS:
        raise PolicyError('unknown signature scheme key %r' % (key,))
    if bytes(value) not in (SCHEME_ENABLED, SCHEME_DISABLED):
        raise PolicyError('scheme state for %r must be enabled/disabled' % (key,))


def _read_approval(key: str, value: bytes) -> None:
    if key != APPROVAL_RULE_KEY:
        raise PolicyError('the approval namespace only carries %r' % (APPROVAL_RULE_KEY,))
    rule = qsc_pb2.ApprovalRule()
    try:
        rule.ParseFromString(bytes(value))
    except Exception:
        raise PolicyError('approval rule does not decode') from None
    if not rule.kind:
        raise PolicyError('approval rule has no kind')
    if rule.threshold_den == 0:
        raise PolicyError('approval rule threshold_den must be positive')
    if rule.threshold_num == 0 or rule.threshold_num > rule.threshold_den:
        raise PolicyError('approval rule threshold must be a fraction in (0, 1]')
    for proposer in rule.proposers:
        if not proposer:
            raise PolicyError('empty proposer address in the approval rule')
        if len(proposer) > 128:
            raise PolicyError('proposer address is implausibly long')


def _apply_approval(record: qsc_pb2.PolicyRecord, changes) -> None:
    for change in changes:
        if change.key == APPROVAL_RULE_KEY:
            record.approval.CopyFrom(decode_approval_rule(change.value))


#: The one list of what this binary can commit. Key order is irrelevant; the
#: names are the wire vocabulary, so renaming one is a format change.
NAMESPACES = {
    NS_SIGNATURE_SCHEMES: Namespace(read=_read_scheme),
    NS_APPROVAL: Namespace(read=_read_approval, apply=_apply_approval),
}
KNOWN_NAMESPACES = tuple(NAMESPACES)


def read_value(namespace: str, key: str, value: bytes) -> None:
    """Validate an opaque value under its namespace reader.

    Raises :class:`PolicyError` if the namespace is unknown (a node must not
    commit a policy it cannot interpret) or the value would be undecodable.
    """
    reader = NAMESPACES.get(namespace)
    if reader is None:
        raise PolicyError('unknown policy namespace %r' % (namespace,))
    reader.read(key, value)


def decode_approval_rule(value: bytes) -> qsc_pb2.ApprovalRule:
    rule = qsc_pb2.ApprovalRule()
    rule.ParseFromString(bytes(value))
    if rule.threshold_den == 0:
        raise PolicyError('approval rule threshold_den must be positive')
    return rule


# --- ordering (§3.4) ---------------------------------------------------------


def entry_in_force(entries, namespace: str, key: str, height: int):
    """Entry with the greatest ``effective_height <= height``.

    Ties are broken by the lexicographically smallest ``tx_hash``; an exact tie is
    rejected at validation, so this only makes the reader total.
    """
    candidates = [
        e for e in entries
        if e.namespace == namespace and e.key == key and e.effective_height <= height
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda e: (-e.effective_height, bytes(e.tx_hash)))


def value_at(record: qsc_pb2.PolicyRecord, namespace: str, key: str, height: int,
             default: bytes = None):
    """Value in force for ``(namespace, key)`` at ``height``, or ``default``."""
    if record is None:
        return default
    entry = entry_in_force(tuple(record.active) + tuple(record.scheduled),
                           namespace, key, height)
    return bytes(entry.value) if entry is not None else default


def scheme_state(record: qsc_pb2.PolicyRecord, scheme: str, height: int):
    """``b'enabled'``/``b'disabled'`` for a scheme, or None when never set."""
    return value_at(record, NS_SIGNATURE_SCHEMES, scheme, height, None)


def is_scheme_disabled(record: qsc_pb2.PolicyRecord, scheme: str, height: int) -> bool:
    """True when ``scheme`` is retired at ``height``.

    A missing record, scheme or height is no gate: callers that cannot resolve
    the record (pre-genesis, replay of pruned history, a vote for a block not yet
    stored) keep the algorithm enabled rather than silently halting consensus.
    Anything that is not a decoded record counts as missing, so a stub object
    reaching a verifier cannot retire a scheme by accident.
    """
    if not isinstance(record, qsc_pb2.PolicyRecord) or not scheme or height is None:
        return False
    return scheme_state(record, scheme, height) == SCHEME_DISABLED


def record_rule(record: qsc_pb2.PolicyRecord, min_stake: int = None,
                height: int = None) -> qsc_pb2.ApprovalRule:
    """The approval rule in force: the active entry at ``height``, else bootstrap.

    From ``pos.POLICY_APPROVAL_ACTIVATION_HEIGHT`` a scheduled approval rule
    must not change governance before its ``effective_height``. When the height
    is known, read the entry in force first; the cached ``record.approval`` is
    only a fallback for older records that carry no approval entries at all.
    Below the activation height the old cached-field lookup stays, so replay of
    older blocks gives the historical rule.
    """
    from qsc.core import pos
    active_rule = (height is not None and
                   int(height) >= int(pos.POLICY_APPROVAL_ACTIVATION_HEIGHT))
    has_approval_entries = bool(record is not None and any(
        entry.namespace == NS_APPROVAL and entry.key == APPROVAL_RULE_KEY
        for entry in tuple(record.active) + tuple(record.scheduled)))
    if record is not None and active_rule:
        value = value_at(record, NS_APPROVAL, APPROVAL_RULE_KEY, int(height))
        if value:
            try:
                rule = decode_approval_rule(value)
                if rule.threshold_den:
                    return rule
            except PolicyError:
                pass
        if has_approval_entries:
            # An entry exists but none is in force yet. A pre-fix record cached
            # the scheduled future rule on apply; do not return that rule early.
            # The cached field is still the prior rule when it differs from all
            # future scheduled values.
            future_values = set()
            for entry in tuple(record.active) + tuple(record.scheduled):
                if (entry.namespace == NS_APPROVAL and
                        entry.key == APPROVAL_RULE_KEY and
                        int(entry.effective_height) > int(height)):
                    future_values.add(bytes(entry.value))
            if record.HasField('approval') and record.approval.threshold_den:
                cached = bytes(record.approval.SerializeToString(deterministic=True))
                if cached not in future_values:
                    return record.approval
        elif record.HasField('approval'):
            rule = record.approval
            if rule.threshold_den:
                return rule
    elif record is not None and record.HasField('approval'):
        rule = record.approval
        if rule.threshold_den:
            return rule
    if min_stake is None:
        if height is None:
            raise ValueError('height or min_stake is required')
        # Imported lazily: pos pulls in the address helpers, which import State,
        # which imports this module.
        from qsc.core import pos as _pos

        min_stake = _pos.min_stake_at(height)
    rule = qsc_pb2.ApprovalRule()
    rule.kind = 'stake_weighted'
    rule.threshold_num = 2
    rule.threshold_den = 3
    rule.min_stake = int(min_stake)
    for proposer in bootstrap_proposers():
        rule.proposers.append(proposer)
    return rule


def bootstrap_proposers():
    """Proposer allowlist from node config, so a fleet can start restricted.

    ``foundation_proposer_addresses`` (user config) or ``foundation_addresses``
    (dev config) may hold q-addresses or raw hex. An empty list keeps the design
    bootstrap: any payer may submit, validators still supply the weight.
    """
    try:
        from qsc.core import config
    except Exception:  # pragma: no cover - config always present in the node
        return []
    configured = (getattr(config.user, 'foundation_proposer_addresses', None)
                  or getattr(config.dev, 'foundation_addresses', None) or ())
    if isinstance(configured, (str, bytes)):
        configured = [configured]
    out = []
    from qsc.core.misc import logger

    for item in configured:
        try:
            if isinstance(item, (bytes, bytearray)):
                out.append(bytes(item))
            elif str(item).startswith('Q'):
                from qsc.crypto.address import address_from_string

                out.append(bytes(address_from_string(str(item))))
            else:
                # Bare hex is accepted so a config can avoid checksum casing.
                out.append(bytes.fromhex(str(item)))
        except Exception as error:
            logger.warning('ignoring foundation proposer address %r: %s', item, error)
    return out


def is_proposer_authorised(rule, address: bytes) -> bool:
    """True when the rule lets ``address`` submit a policy update.

    An empty allowlist means the bootstrap rule: any payer may submit. Validators
    still have to approve; the allowlist only decides who may *propose*.
    """
    allowed = [bytes(p) for p in rule.proposers]
    if not allowed:
        return True
    return bytes(address) in allowed


# --- approval digest (§4.2) --------------------------------------------------


def _pair(change):
    """Coerce a change to ``(key, value_bytes)``; accepts protos, dicts, pairs."""
    if hasattr(change, 'key'):
        key, value = change.key, change.value
    elif isinstance(change, dict):
        key, value = change['key'], change['value']
    else:
        key, value = change
    if isinstance(key, bytes):
        key = key.decode('ascii')
    return str(key), bytes(value)


def approval_digest(chain_id: bytes, namespace: str, changes, effective_height: int,
                    expiry_height: int = 0) -> bytes:
    """Canonical digest every approval signs.

    Framing (pinned, and mirrored by QSC_governance):

        H(domain || u32(len(chain_id)) || chain_id || namespace || 0x00
          || for each change sorted by key: key || 0x00 || u32(len(value))
             || value
          || u64(effective_height) || u64(expiry_height))

    ``H`` is SHA-256 below ``pos.KECCAK512_ACTIVATION_HEIGHT`` and legacy
    Keccak-512 at and above it.

    Fee, nonce and the paying account are deliberately excluded, so approvals can
    be collected before anyone builds the transaction; ``chain_id`` prevents
    cross-chain replay.
    """
    pairs = sorted((_pair(c) for c in changes), key=lambda kv: kv[0])
    out = bytearray(APPROVAL_DIGEST_DOMAIN)
    out += len(bytes(chain_id)).to_bytes(4, 'big') + bytes(chain_id)
    out += namespace.encode('ascii') + b'\x00'
    for key, value in pairs:
        out += key.encode('ascii') + b'\x00'
        out += len(value).to_bytes(4, 'big') + value
    out += int(effective_height).to_bytes(8, 'big')
    out += int(expiry_height or 0).to_bytes(8, 'big')
    return hash_for_height(bytes(out), effective_height)


# --- approval weight (§4.3) --------------------------------------------------


def approval_weight(state_container, registry, rule, digest: bytes, approvals):
    """Sum distinct eligible approval weight for ``digest``.

    Eligibility and weight come from the registry joined with the parent-root
    stake reader on the container; nothing is taken from the transaction's own
    claims. Duplicate, unregistered, wrongly-typed and badly-signed approvals are
    ignored rather than counted, never double-counted.

    Returns ``(approved_weight, total_weight, counted_by_address, ignored_reasons)``.
    """
    from qsc.core import pos
    from qsc.core.validator_registry import entry_is_active
    stake_of = getattr(state_container, 'stake_lookup', None)
    delegated_of = getattr(state_container, 'delegated_lookup', None)
    out_of = getattr(state_container, 'delegated_out_lookup', None)
    height = int(getattr(state_container, 'block_number', 0) or 0)
    new_weight_rule = height >= int(pos.POLICY_APPROVAL_ACTIVATION_HEIGHT)
    eligible = {}
    total = 0
    for entry in registry.entries:
        if new_weight_rule and bool(getattr(entry, 'slashed', False)):
            continue
        if new_weight_rule and height and not entry_is_active(entry, height):
            continue
        address = bytes(entry.address)
        if stake_of is not None:
            raw_stake = int(stake_of(address))
        else:
            account = state_container.addresses_state.get(address)
            raw_stake = int(getattr(account, 'staked_balance', 0)) if account is not None else 0
        if not new_weight_rule:
            if raw_stake >= int(rule.min_stake):
                eligible[bytes(entry.public_key)] = (address, str(entry.algorithm), raw_stake)
                total += raw_stake
            continue
        out = 0
        if out_of is not None:
            try:
                out = int(out_of(address) or 0)
            except Exception:
                out = 0
        own = max(0, raw_stake - out)
        if own < int(rule.min_stake):
            continue
        delegated = 0
        if delegated_of is not None:
            try:
                delegated = int(delegated_of(address) or 0)
            except Exception:
                delegated = 0
        weight = pos.delegated_weight(raw_stake, delegated, out, height)
        if weight <= 0:
            continue
        eligible[bytes(entry.public_key)] = (address, str(entry.algorithm), weight)
        total += weight

    counted = {}
    ignored = []
    for approval in approvals:
        public_key = bytes(approval.public_key)
        match = eligible.get(public_key)
        if match is None:
            ignored.append('public key %s is not an eligible validator'
                           % public_key.hex()[:16])
            continue
        address, algorithm, stake = match
        if approval.algorithm and str(approval.algorithm) != algorithm:
            ignored.append('algorithm %r does not match the registry entry for %s'
                           % (str(approval.algorithm), address.hex()[:16]))
            continue
        if address in counted:
            ignored.append('validator %s already counted once' % address.hex()[:16])
            continue
        if not verify_approval(public_key, digest, bytes(approval.signature)):
            ignored.append('bad signature from %s' % address.hex()[:16])
            continue
        counted[address] = stake

    return sum(counted.values()), total, counted, ignored


def verify_approval(public_key: bytes, digest: bytes, signature: bytes) -> bool:
    """Verify one detached approval against a registry public key."""
    if not signature:
        return False
    from qsc.crypto import slhdsa

    return bool(slhdsa.validate_signature(digest, signature, public_key))


# --- validation --------------------------------------------------------------


def required_delay(namespace: str, changes, record, block_number: int,
                   min_delay: int = POLICY_MIN_DELAY) -> int:
    """Minimum delay for this update under the rule already in force.

    Re-enabling a retired scheme is the one change that has to wait longer; every
    other value, including retiring one, uses the ordinary delay.
    """
    if namespace != NS_SIGNATURE_SCHEMES:
        return min_delay
    for change in changes:
        key, value = _pair(change)
        if bytes(value) == SCHEME_ENABLED and is_scheme_disabled(record, key, block_number):
            return max(min_delay, POLICY_REENABLE_MIN_DELAY)
    return min_delay


def validate_update(namespace: str, changes, effective_height: int, expiry_height: int,
                    description: str, block_number: int,
                    min_delay: int = POLICY_MIN_DELAY, record=None) -> None:
    """Shape and schedule checks for one update (§3.5, §4.5)."""
    if namespace not in NAMESPACES:
        raise PolicyError('unknown policy namespace %r' % (namespace,))

    seen = set()
    count = 0
    for change in changes:
        count += 1
        key = str(change.key)
        if not key:
            raise PolicyError('empty policy key')
        name = key.encode('utf-8', 'replace')
        if len(name) > MAX_NAME_BYTES:
            raise PolicyError('policy key longer than %d bytes' % MAX_NAME_BYTES)
        if key in seen:
            raise PolicyError('duplicate key in update: %r' % (key,))
        seen.add(key)
        if len(bytes(change.value)) > MAX_VALUE_BYTES:
            raise PolicyError('policy value longer than %d bytes' % MAX_VALUE_BYTES)
        read_value(namespace, key, change.value)

    if count == 0:
        raise PolicyError('a policy update must carry at least one change')
    if count > MAX_CHANGES_PER_UPDATE:
        raise PolicyError('at most %d changes per update' % MAX_CHANGES_PER_UPDATE)

    if len(description.encode('utf-8')) > MAX_DESCRIPTION_BYTES:
        raise PolicyError('description longer than %d bytes' % MAX_DESCRIPTION_BYTES)

    delay = (required_delay(namespace, changes, record, block_number, min_delay)
             if record is not None else min_delay)
    if effective_height < block_number + delay:
        raise PolicyError(
            'effective_height %d is closer than the required delay (%d blocks) to block %d'
            % (effective_height, delay, block_number))
    if expiry_height and expiry_height < effective_height:
        raise PolicyError('expiry_height must be 0 or >= effective_height')

    record = empty_record()
    validate_against_record(record, namespace, seen, effective_height)


def validate_against_record(record: qsc_pb2.PolicyRecord, namespace: str, keys,
                            effective_height: int) -> None:
    """A namespace may not be scheduled twice at the same height (§3.4)."""
    for entry in tuple(record.active) + tuple(record.scheduled):
        if (entry.namespace == namespace and entry.effective_height == effective_height
                and entry.key in keys):
            raise PolicyError(
                'namespace %r already has an entry at height %d'
                % (namespace, effective_height))


def check_caps(record: qsc_pb2.PolicyRecord) -> None:
    if len(record.active) > MAX_ACTIVE_ENTRIES:
        raise PolicyError('too many active policy entries')
    if len(record.scheduled) > MAX_SCHEDULED_ENTRIES:
        raise PolicyError('too many scheduled policy entries')


# --- apply (§4.6) ------------------------------------------------------------


def apply_update(record: qsc_pb2.PolicyRecord, namespace: str, changes, effective_height: int,
                 expiry_height: int, tx_hash: bytes, block_number: int
                 ) -> qsc_pb2.PolicyRecord:
    """Pure function of the current record plus one update.

    Appends the changes to ``scheduled``, promotes entries whose height has been
    reached into ``active`` (superseding older ones), prunes expired entries and
    bumps ``revision``.
    """
    updated = qsc_pb2.PolicyRecord()
    updated.CopyFrom(record if record is not None else empty_record())

    for change in changes:
        entry = updated.scheduled.add()
        entry.namespace = namespace
        entry.key = str(change.key)
        entry.value = bytes(change.value)
        entry.effective_height = int(effective_height)
        entry.expiry_height = int(expiry_height or 0)
        entry.tx_hash = bytes(tx_hash)

    still_scheduled = qsc_pb2.PolicyRecord()
    for entry in updated.scheduled:
        if entry.effective_height <= block_number:
            _promote(updated, entry)
        elif entry.expiry_height and entry.expiry_height < block_number:
            continue  # expired before it could take effect
        else:
            still_scheduled.scheduled.add().CopyFrom(entry)
    del updated.scheduled[:]
    for entry in still_scheduled.scheduled:
        updated.scheduled.add().CopyFrom(entry)

    config = NAMESPACES.get(namespace)
    if config is None:
        # Same rule as validation: a node never commits a policy it cannot read.
        raise PolicyError('unknown policy namespace %r' % (namespace,))
    # Apply cached hooks from entries in force at this block. From the policy
    # activation height the approval rule waits for its effective_height and
    # must not change the cached rule now. Below it the old immediate cache
    # write stays, so historical replay commits the historical record bytes.
    from qsc.core import pos
    audit_active = int(block_number) >= int(pos.POLICY_APPROVAL_ACTIVATION_HEIGHT)
    if audit_active and namespace == NS_APPROVAL:
        value = value_at(updated, NS_APPROVAL, APPROVAL_RULE_KEY, int(block_number))
        if value:
            try:
                decoded = decode_approval_rule(value)
                if decoded.threshold_den:
                    updated.approval.CopyFrom(decoded)
            except PolicyError:
                pass
    elif config.apply is not None:
        config.apply(updated, changes)

    updated.revision = int(updated.revision) + 1
    check_caps(updated)
    return updated


def _promote(record: qsc_pb2.PolicyRecord, entry: qsc_pb2.PolicyEntry) -> None:
    """Move ``entry`` into ``active``, replacing older entries for the same key."""
    kept = qsc_pb2.PolicyRecord()
    for existing in record.active:
        if existing.namespace == entry.namespace and existing.key == entry.key:
            if existing.effective_height <= entry.effective_height:
                continue
        kept.active.add().CopyFrom(existing)
    kept.active.add().CopyFrom(entry)
    del record.active[:]
    for item in kept.active:
        record.active.add().CopyFrom(item)
