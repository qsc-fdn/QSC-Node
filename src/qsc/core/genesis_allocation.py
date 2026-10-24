# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Parsing/validation for externally supplied genesis allocations.

Founders/investors generate their own keys and provide an address (or a public
key, from which the address is derived); the genesis tool never needs their
secret keys. The treasury key must be supplied as a full key file because it
signs the founders' transfer.
"""
import json

from qsc.crypto import slhdsa
from qsc.crypto.address import address_is_well_formed
from qsc.crypto.misc import address_from_pk

SHOR_PER_QRL = 10 ** 9


class GenesisAllocationError(Exception):
    pass


def _decode_address(value: str) -> bytes:
    value = value.strip()
    if value[:1].lower() == 'q':
        value = value[1:]
    try:
        address = bytes.fromhex(value)
    except ValueError:
        raise GenesisAllocationError('invalid address hex: %r' % value)
    if not address_is_well_formed(address):
        raise GenesisAllocationError('invalid address: %r' % value)
    return address


def _decode_public_key(value: str) -> bytes:
    try:
        public_key = bytes.fromhex(value.strip())
    except ValueError:
        raise GenesisAllocationError('invalid public key hex')
    if slhdsa.scheme_from_public_key(public_key) is None and len(public_key) != 67:
        raise GenesisAllocationError('unsupported public key length: %d' % len(public_key))
    return public_key


def _decode_amount(value) -> int:
    try:
        amount = int(value)
    except (TypeError, ValueError):
        raise GenesisAllocationError('invalid amount: %r' % (value,))
    if amount < 0:
        raise GenesisAllocationError('amount must be non-negative')
    return amount * SHOR_PER_QRL


def _parse_entry(value) -> dict:
    address = None
    public_key = None
    amount = None

    if isinstance(value, str):
        parts = value.replace(',', ' ').split()
        if not 1 <= len(parts) <= 2:
            raise GenesisAllocationError('expected "<address-or-pk> [amount]"')
        raw = parts[0]
        if len(parts) == 2:
            amount = _decode_amount(parts[1])
        if raw.lower().startswith('pk:'):
            public_key = _decode_public_key(raw[3:])
        elif raw.lower().startswith('address:'):
            address = _decode_address(raw[8:])
        else:
            # 128 hex characters are ambiguous (64-byte address or SLH-DSA pk);
            # default to an address. Use "pk:<hex>" for a public key.
            address = _decode_address(raw)
    elif isinstance(value, dict):
        if 'amount' in value:
            amount = _decode_amount(value['amount'])
        if 'pk' in value:
            public_key = _decode_public_key(value['pk'])
        if 'address' in value:
            address = _decode_address(value['address'])
        if address is None and public_key is None:
            raise GenesisAllocationError('entry needs an address or pk')
    else:
        raise GenesisAllocationError('founder entry must be a string or object')

    if public_key is not None:
        derived = address_from_pk(public_key)
        if address is None:
            address = derived
        elif address != derived:
            raise GenesisAllocationError('address does not match the public key')
    return {'address': address, 'pk': public_key, 'amount': amount}


def _read_entries(path: str) -> list:
    with open(path) as f:
        text = f.read()
    stripped = text.lstrip()
    if stripped.startswith('[') or stripped.startswith('{'):
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get('founders')
        if not isinstance(data, list):
            raise GenesisAllocationError('JSON founders file must be a list')
        return data
    entries = []
    for line in text.splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            entries.append(line)
    return entries


def load_founders(path: str, total_amount: int, expected_count: int = 10) -> list:
    """Return ``[{'address', 'qaddress', 'pk', 'amount'}]`` for the founders."""
    entries = _read_entries(path)
    if expected_count is not None and len(entries) != expected_count:
        raise GenesisAllocationError('expected %d founders, got %d' %
                                     (expected_count, len(entries)))
    if not entries:
        raise GenesisAllocationError('no founder entries')

    founders = []
    for entry in entries:
        parsed = _parse_entry(entry)
        parsed['qaddress'] = 'Q' + parsed['address'].hex()
        founders.append(parsed)

    addresses = [founder['address'] for founder in founders]
    if len(set(addresses)) != len(addresses):
        raise GenesisAllocationError('duplicate founder addresses')

    explicit = [founder['amount'] for founder in founders if founder['amount'] is not None]
    if explicit:
        if len(explicit) != len(founders):
            raise GenesisAllocationError('specify an amount for every founder, or none')
        if sum(explicit) != total_amount:
            raise GenesisAllocationError('founder amounts must total %d shor (got %d)' %
                                         (total_amount, sum(explicit)))
    else:
        if total_amount % len(founders) != 0:
            raise GenesisAllocationError('founder total does not divide evenly over %d founders' %
                                         len(founders))
        share = total_amount // len(founders)
        for founder in founders:
            founder['amount'] = share
    return founders


def load_treasury_key(path: str, allowed_schemes=None):
    """Load a stateless PQ treasury key file (key_id/algorithm/public_key/secret_key)."""
    with open(path) as f:
        data = json.load(f)
    scheme = data.get('algorithm') or data.get('hash_function')
    if scheme not in slhdsa.SCHEMES:
        raise GenesisAllocationError('treasury algorithm must be a stateless PQ scheme')
    if allowed_schemes is not None and scheme not in allowed_schemes:
        raise GenesisAllocationError('treasury scheme %s is not allowed (expected %s)' %
                                     (scheme, ', '.join(allowed_schemes)))
    try:
        public_key = bytes.fromhex(data['public_key'])
        secret_key = bytes.fromhex(data['secret_key'])
    except (KeyError, TypeError, ValueError):
        raise GenesisAllocationError('treasury file needs hex public_key and secret_key')
    if slhdsa.scheme_from_public_key(public_key) != scheme:
        raise GenesisAllocationError('treasury public key does not match its algorithm')
    if len(secret_key) != slhdsa.SCHEMES[scheme].SECRET_KEY_SIZE:
        raise GenesisAllocationError('treasury secret key has the wrong length')
    return slhdsa.KeyPair.from_keys(public_key, secret_key, scheme)
