# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Post-quantum key lifecycle: one-time-signature budget, health, rotation and
recovery.

Nothing here derives the signature scheme or the signing budget from an
address. An address is treated as an opaque identifier; the scheme and the
number of signatures a key can produce are properties of the key itself and
are supplied as a :class:`KeyProfile`. A new scheme therefore needs a profile,
not a new branch on address length or address descriptor bits.
"""
from dataclasses import dataclass
from typing import Optional

from qsc.core import config

OK = 'ok'
ROTATE = 'rotate'
RESERVE_ONLY = 'reserve-only'
EXHAUSTED = 'exhausted'
UNBOUNDED = 'unbounded'

DEFAULT_WARN_FRACTION = 0.1


@dataclass(frozen=True)
class KeyProfile:
    """Signature-scheme metadata for one key, independent of its address."""
    scheme: str
    num_signatures: Optional[int] = None
    address: bytes = b''
    ots_index: int = 0

    @property
    def bounded(self) -> bool:
        """True when the scheme consumes one-time keys and has a finite budget."""
        return self.num_signatures is not None


def profile_from_keypair(key) -> KeyProfile:
    """Build a profile from a wallet key object.

    Stateless schemes expose ``number_signatures is None``; stateful schemes
    expose the tree capacity. The address is copied for reporting only.
    """
    scheme = getattr(key, 'scheme', None) or getattr(key, 'hash_function', 'unknown')
    number = getattr(key, 'number_signatures', None)
    address = getattr(key, 'address', b'') or b''
    index = getattr(key, 'ots_index', 0) or 0
    return KeyProfile(scheme=str(scheme),
                      num_signatures=None if number is None else int(number),
                      address=bytes(address),
                      ots_index=int(index))


def profile_from_public_key(public_key: bytes, scheme: str = None) -> KeyProfile:
    """Build a profile from a public key alone (no address involved)."""
    from qsc.crypto.slhdsa import scheme_from_public_key

    public_key = bytes(public_key)
    scheme = scheme or scheme_from_public_key(public_key)
    if scheme is not None:
        return KeyProfile(str(scheme), None)
    # Legacy XMSS / XMSS^MT public key: descriptor(3) || root(32) || pub_seed(32).
    # byte 0 = (signature type << 4) | hash function, byte 1 = (address format
    # << 4) | (tree height / 2). The descriptor carries the budget; the address
    # is never consulted.
    if len(public_key) == 67 and (public_key[0] >> 4) in (0, 1):
        signature_type = public_key[0] >> 4
        height = (public_key[1] & 0x0F) << 1
        if height == 0:
            raise ValueError('Unsupported public key: XMSS tree height is zero')
        if signature_type == 1:
            return KeyProfile('xmss_mt', 1 << height)
        hash_function = {0: 'sha2_256', 1: 'shake128', 2: 'shake256'}.get(public_key[0] & 0x0F)
        return KeyProfile(hash_function or 'xmss', 1 << height)
    raise ValueError('Unsupported public key: no known signature scheme')


def reserved_keys(reserved: int = None) -> int:
    if reserved is None:
        return int(config.RESERVED_OTS_KEYS)
    return max(0, int(reserved))


def usable_keys(profile: KeyProfile, reserved: int = None) -> int:
    """Signatures that can be spent on ordinary transactions."""
    if not profile.bounded:
        return 0
    return max(0, int(profile.num_signatures) - reserved_keys(reserved))


def count_used_keys(ots_bitfield, budget: int, ots_counter: int = 0) -> int:
    """Count spent one-time keys, capped at ``budget``.

    The bitfield is authoritative while it tracks the key range. When no
    bitfield is available, the on-chain counter is the only record of progress.
    """
    budget = max(0, int(budget))
    if budget == 0:
        return 0
    used = 0
    for byte in ots_bitfield or []:
        value = byte[0] if isinstance(byte, (bytes, bytearray)) else int(byte)
        used += bin(int(value) & 0xFF).count('1')
    if not used and ots_counter:
        used = int(ots_counter) + 1
    return max(0, min(used, budget))


def ots_status(profile: KeyProfile, ots_bitfield=(), ots_counter: int = 0,
               reserved: int = None, warn_fraction: float = DEFAULT_WARN_FRACTION) -> dict:
    """Report the remaining signature budget and a lifecycle state."""
    base = {'scheme': profile.scheme, 'address': profile.address.hex()}
    if not profile.bounded:
        base.update({'bounded': False, 'budget': None, 'reserved': None, 'usable': None,
                     'used': 0, 'remaining': None, 'remaining_fraction': None,
                     'status': UNBOUNDED})
        return base

    budget = int(profile.num_signatures)
    reserve = reserved_keys(reserved)
    usable = usable_keys(profile, reserve)
    used = count_used_keys(ots_bitfield, budget, ots_counter)
    remaining = max(0, usable - used)
    warn_at = max(1, int(round(usable * warn_fraction))) if usable else 1

    if used >= budget:
        status = EXHAUSTED
    elif remaining <= 0:
        status = RESERVE_ONLY
    elif remaining <= warn_at:
        status = ROTATE
    else:
        status = OK

    base.update({'bounded': True, 'budget': budget, 'reserved': reserve,
                 'usable': usable, 'used': used, 'remaining': remaining,
                 'remaining_fraction': round(remaining / usable, 4) if usable else 0.0,
                 'status': status})
    return base


def rotation_plan(status: dict, has_slave: bool = False) -> dict:
    """Return a deterministic rotation plan for a status produced by ots_status."""
    state = status.get('status')
    if state == UNBOUNDED:
        return {'recommended': False, 'urgent': False,
                'steps': ['Stateless key: no signature budget to exhaust; rotate only '
                          'on suspicion of compromise.']}
    if state == OK:
        return {'recommended': False, 'urgent': False,
                'steps': ['No action: {} of {} usable signatures remain.'.format(
                    status.get('remaining'), status.get('usable'))]}

    steps = [
        'Create a replacement address with `wallet_gen`; the lifecycle does not '
        'depend on either address using the same signature scheme.',
        'Sweep the balance with `tx_transfer_all --src <old> --dst <new>`; the sweep '
        'consumes one reserved one-time key.',
        'Move validator/staking identity: unstake, then stake from the new address.',
    ]
    if has_slave:
        steps.append('Re-create the slave/recovery delegation (SlaveTransaction) that '
                     'pointed at the old address.')
    if state == EXHAUSTED:
        steps.insert(0, 'Ordinary signing is impossible: only a pre-signed sweep or a '
                        'previously delegated slave key can still move the funds.')
    return {'recommended': True, 'urgent': state == EXHAUSTED, 'steps': steps}


def recovery_plan(status: dict, has_slave: bool = False, sweep_signed: bool = False) -> dict:
    """Return the recovery options for an address that may be out of signatures."""
    state = status.get('status')
    if state == UNBOUNDED:
        return {'blocked': False,
                'steps': ['Restore by re-importing the secret key, or recover through a '
                          'multisig/guardian policy; there is no one-time-key state to '
                          'restore but every backup of the secret key is equally powerful.']}
    if state not in (RESERVE_ONLY, EXHAUSTED):
        return {'blocked': False,
                'steps': ['Recovery is not needed yet; keep an offline backup of the '
                          'secret key and re-check before the reserved keys are spent.']}

    steps = []
    if sweep_signed:
        steps.append('Broadcast the pre-signed sweep transaction; it already holds a '
                     'valid signature and needs no further one-time key.')
    else:
        steps.append('Create and sign a sweep to a fresh address while a reserved key '
                     'remains unused.')
    if has_slave:
        steps.append('Have the delegated slave key sign the sweep if the owner key is gone.')
    blocked = state == EXHAUSTED and not sweep_signed and not has_slave
    if blocked:
        steps.append('No usable key remains: the balance is unrecoverable unless a sweep '
                     'was pre-signed or a slave key was delegated beforehand.')
    return {'blocked': blocked, 'steps': steps}
