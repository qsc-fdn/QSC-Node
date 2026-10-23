# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
QRL 2.0 address format: a 64-byte Keccak-512 hash.

    address = Keccak-512("QRL-ADDR-v1" || public_key)[-64:]

The address carries no descriptor or in-band checksum (SLH-DSA is stateless, so
there is no tree height/signature scheme to encode). The string form is ``Q``
followed by 128 hex characters; the mixed-case (QIP-55) casing is a SHAKE-256
display checksum only and is not part of the address bytes.
"""
import hashlib

from Crypto.Hash import keccak

ADDRESS_DOMAIN = b'QRL-ADDR-v1'
ADDRESS_LENGTH = 64
ADDRESS_PREFIX = 'Q'


def keccak_512(data: bytes) -> bytes:
    """Legacy Keccak-512 (the pre-standard padding used by QRL 2.0)."""
    hasher = keccak.new(digest_bits=512)
    hasher.update(bytes(data))
    return hasher.digest()


def address_from_pk(public_key: bytes) -> bytes:
    return keccak_512(ADDRESS_DOMAIN + bytes(public_key))[-ADDRESS_LENGTH:]


def address_is_well_formed(address) -> bool:
    return isinstance(address, (bytes, bytearray)) and len(address) == ADDRESS_LENGTH


def address_to_string(address: bytes) -> str:
    """Return the QIP-55 mixed-case ``Q...`` representation."""
    hex_address = bytes(address).hex()
    checksum = hashlib.shake_256(hex_address.encode('ascii')).digest(ADDRESS_LENGTH)
    out = list(hex_address)
    for i, char in enumerate(out):
        if 'a' <= char <= 'f':
            nibble = (checksum[i // 2] >> 4) if i % 2 == 0 else (checksum[i // 2] & 0x0F)
            if nibble >= 8:
                out[i] = char.upper()
    return ADDRESS_PREFIX + ''.join(out)


def address_from_string(value: str) -> bytes:
    if not isinstance(value, str) or not value.startswith(ADDRESS_PREFIX):
        raise ValueError('Invalid address')
    if len(value) != 1 + 2 * ADDRESS_LENGTH:
        raise ValueError('Invalid address length')
    try:
        address = bytes.fromhex(value[1:])
    except ValueError:
        raise ValueError('Invalid address')
    if not address_is_well_formed(address):
        raise ValueError('Invalid address')
    return address


def address_is_valid_string(value: str) -> bool:
    try:
        address_from_string(value)
        return True
    except (ValueError, TypeError):
        return False
