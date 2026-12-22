# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

import hashlib
from functools import lru_cache

from qsc.crypto.qrllib_compat import sha2_256, hstr2bin, sha2_256_n
from qsc.crypto.address import address_from_pk as _slhdsa_address_from_pk
from qsc.crypto.address import keccak_512

ADDRESS_DESCRIPTOR_SIZE = 3
ADDRESS_HASH_SIZE = 32
ADDRESS_CHECKSUM_SIZE = 4
ADDRESS_SIZE = ADDRESS_DESCRIPTOR_SIZE + ADDRESS_HASH_SIZE + ADDRESS_CHECKSUM_SIZE
ADDRESS_FORMAT_SHA256_2X = 0
ADDRESS_FORMAT_SHA512 = 1
ADDRESS_HASH_SIZE_SHA512 = 64
ADDRESS_SIZE_SHA512 = ADDRESS_DESCRIPTOR_SIZE + ADDRESS_HASH_SIZE_SHA512 + ADDRESS_CHECKSUM_SIZE



CERTIFICATE_DIGEST_DOMAIN = b'QSC-POS-CERT-V1'


# Height at which consensus data switches from SHA-256 to legacy Keccak-512.
# Kept in the crypto layer so hash rules do not import core code.
KECCAK512_ACTIVATION_HEIGHT = 3200

# Legacy Keccak-512 hash used for consensus data at and after the migration
# fork. Pre-fork data keeps SHA-256 through the height helpers below.
def keccak512(message: bytes) -> bytes:
    """Legacy Keccak-512 (64-byte) digest of ``message``."""
    return keccak_512(bytes(message))


def hash_for_height(data: bytes, height) -> bytes:
    """Hash consensus data with the rule active at ``height``.

    ``None`` means pre-fork (SHA-256), so historical calls keep their old
    values unless they pass a height at or above the fork.
    """
    if height is not None and int(height) >= KECCAK512_ACTIVATION_HEIGHT:
        return keccak512(data)
    return sha256(data)


def hash_at(data: bytes, height) -> bytes:
    """Alias for :func:`hash_for_height`."""
    return hash_for_height(data, height)


def hash_for_version(data: bytes, version: int, new_version: int) -> bytes:
    if int(version) >= int(new_version):
        return keccak512(data)
    return sha256(data)


def certificate_digest(certificate: bytes, height=None) -> bytes:
    """The 32 bytes a block header commits for a finality certificate.

    A header hashes these bytes whether it carries the certificate itself or
    only the digest (the certificate living in the block body), so both forms
    produce the same header hash. That is what lets a node drop old certificate
    bytes without invalidating a header hash a peer already has.
    """
    return hash_for_height(CERTIFICATE_DIGEST_DOMAIN + bytes(certificate), height)


@lru_cache(maxsize=8192)
def address_from_pk(pk: bytes) -> bytes:
    """
    Derive a QRL address from an extended public key.

    Stateless PQ keys (SLH-DSA / ML-DSA) map to a 64-byte Keccak-512 address.
    Legacy descriptor-bearing keys are derived
    in-house as descriptor || H(extended_pk) || checksum, using SHA-512 for the
    SHA-512 address format and SHA-256 otherwise.
    """
    pk = bytes(pk)
    if len(pk) in (64, 1312, 1952, 2592):
        # Stateless PQ public key (SLH-DSA / ML-DSA) -> 64-byte Keccak-512 address
        return _slhdsa_address_from_pk(pk)
    if len(pk) >= ADDRESS_DESCRIPTOR_SIZE and (pk[0] >> 4) == 1:
        descr = pk[:ADDRESS_DESCRIPTOR_SIZE]
        if (descr[1] >> 4) == ADDRESS_FORMAT_SHA512:
            body = descr + hashlib.sha512(pk).digest()
            return body + hashlib.sha512(body).digest()[-ADDRESS_CHECKSUM_SIZE:]
        body = descr + bytes(sha2_256(pk))
        return body + bytes(sha2_256(body))[-ADDRESS_CHECKSUM_SIZE:]
    raise ValueError('unsupported public key type for address derivation: %d bytes' % len(pk))

#: Descriptor of a multisig address (``MultiSigAddressState``): the only
#: 39-byte form this chain can spend from.
MULTISIG_ADDRESS_DESCRIPTOR = b'\x11\x00\x00'


def address_is_well_formed(address: bytes) -> bool:
    """Consensus rule for an address that can receive and spend coins.

    Exactly two forms are accepted:

    * a 64-byte stateless account address -- the tail of Keccak-512 over the
      public key, with no descriptor and no in-band checksum;
    * a 39-byte multisig address: descriptor ``11 00 00``, a 32-byte hash and
      the last 4 bytes of SHA2-256 over the first 35.

    Legacy 39- and 71-byte descriptor addresses are
    refused. No scheme on this chain can produce their signatures -- a
    transaction whose public key is not a supported stateless key is invalid
    (``Transaction.validate_or_raise``) -- so accepting one would let consensus
    burn coins into an account that nothing can ever spend.

    >>> address_is_well_formed(bytes(64))
    True
    >>> address_is_well_formed(bytes(hstr2bin('0c0d00e3acde5fa627b3c0f2d723108c265f16b9667a19d811b3c99ac329028ec8abf52fc5cca6')))
    False
    >>> address_is_well_formed(b'')
    False
    """
    if not isinstance(address, (bytes, bytearray)):
        return False
    address = bytes(address)
    if len(address) == 64:
        return True
    if address[:ADDRESS_DESCRIPTOR_SIZE] != MULTISIG_ADDRESS_DESCRIPTOR:
        return False
    if len(address) == ADDRESS_SIZE:
        payload = address[:ADDRESS_DESCRIPTOR_SIZE + ADDRESS_HASH_SIZE]
        return hashlib.sha256(payload).digest()[-ADDRESS_CHECKSUM_SIZE:] == address[-ADDRESS_CHECKSUM_SIZE:]
    if len(address) == ADDRESS_DESCRIPTOR_SIZE + ADDRESS_HASH_SIZE_SHA512 + ADDRESS_CHECKSUM_SIZE:
        payload = address[:ADDRESS_DESCRIPTOR_SIZE + ADDRESS_HASH_SIZE_SHA512]
        return keccak512(payload)[-ADDRESS_CHECKSUM_SIZE:] == address[-ADDRESS_CHECKSUM_SIZE:]
    return False


def sha256(message: bytes) -> bytes:
    """
    :param message:
    :type message: Union[str, unicode]
    :return:
    :rtype: str

    >>> bin2hstr(sha256(b"test"))
    '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08'
    >>> bin2hstr(sha256(b"another string"))
    '81e7826a5821395470e5a2fed0277b6a40c26257512319875e1d70106dcb1ca0'
    """
    return bytes(sha2_256(message))


def sha256_n(message: bytes, count) -> bytes:
    """
    Calculate hash n times on the same data

    >>> bin2hstr(sha256_n(b"test", 1))
    '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08'
    >>> bin2hstr(sha256(sha256(b"test")))
    '954d5a49fd70d9b8bcdb35d252267829957f7ef7fa6c74f88419bdc5e82209f4'
    >>> bin2hstr(sha256_n(b"test", 2))
    '954d5a49fd70d9b8bcdb35d252267829957f7ef7fa6c74f88419bdc5e82209f4'
    """
    if count == 0:
        return message
    return bytes(sha2_256_n(message, count))


# Domain separation for the transaction tree: a leaf commits a transaction id, a
# node commits two child hashes, and the root commits the number of leaves.
# Without the leaf/node tags an internal node could be presented as a leaf, and
# without the leaf count a promoted odd node would let two different transaction
# lists share a root (the CVE-2012-2459 class).
TX_LEAF_DOMAIN = b'QSC-TX-LEAF'
TX_NODE_DOMAIN = b'QSC-TX-NODE'
TX_ROOT_DOMAIN = b'QSC-TX-ROOT'


def merkle_tx_hash(hashes, height=None):
    """Root of a block's transaction tree.

    Every leaf is ``H(QSC-TX-LEAF || txhash)``, every internal node
    ``H(QSC-TX-NODE || left || right)``, and the root adds the leaf count, so the
    root is a function of the ordered transaction list and nothing else.

    >>> bin2hstr(merkle_tx_hash([b'0', b'1']))
    '329b7ec517fbc2fa05d9ba75dbfe91fd5f9cca0ee3075318e92057a0885f5e9e'
    >>> bin2hstr(merkle_tx_hash([b'0', b'1', b'2']))
    '2be9b816798f3cfcf6a06187c3c81b2a2303783862e1988f76cd014dd2c1dcbc'
    >>> bin2hstr(merkle_tx_hash([b'0', b'1', b'2', b'3']))
    '603faebe423c20622f0416de4557f866fd35d890d544ea759c3c195b36265179'
    >>> merkle_tx_hash([b'0', b'1', b'2']) == merkle_tx_hash([b'0', b'1', b'2', b'2'])
    False
    >>> merkle_tx_hash('938db8c9f82c8cb58d3f3ef4fd250036a48d26a712753d2fde5abd03a85cabf4')
    '938db8c9f82c8cb58d3f3ef4fd250036a48d26a712753d2fde5abd03a85cabf4'
    """
    if isinstance(hashes, str):
        # A single hash in hex rather than a list of hashes.
        return hstr2bin(hashes)

    def _h(data):
        return hash_for_height(data, height)

    leaves = [_h(TX_LEAF_DOMAIN + bytes(txhash)) for txhash in hashes]
    count = len(leaves)
    if count == 0:
        return _h(TX_ROOT_DOMAIN + (0).to_bytes(4, 'big'))

    level = leaves
    while len(level) > 1:
        if len(level) % 2:
            level = level + [level[-1]]
        level = [_h(TX_NODE_DOMAIN + level[i] + level[i + 1])
                 for i in range(0, len(level), 2)]

    return _h(TX_ROOT_DOMAIN + count.to_bytes(4, 'big') + level[0])
