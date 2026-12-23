# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""SLH-DSA-SHA2-256s key generation from a 96-byte seed.

This is the SPHINCS+-SHA2-256s-simple key generation rule that the bundled
pqcrypto library uses.  Windows pqcrypto wheels do not export the seeded
keygen symbol, so this module is the portable fallback.  The hashes use the
same seeded SHA-256/SHA-512 state as the simple tweak: the public seed fills
one raw compression block, padded with zeros to the block size.

The result must stay byte-for-byte equal to PQClean's
``crypto_sign_seed_keypair``.  Do not change it.
"""
import hashlib

N = 32
WOTS_W = 16
WOTS_LEN = 67
TREE_HEIGHT = 8
LAYERS = 8
SEED_SIZE = 96

TYPE_WOTS = 0
TYPE_WOTSPK = 1
TYPE_HASHTREE = 2
TYPE_WOTSPRF = 5

OFFSET_LAYER = 0
OFFSET_TREE = 1
OFFSET_TYPE = 9
OFFSET_KP_ADDR1 = 13
OFFSET_CHAIN_ADDR = 17
OFFSET_HASH_ADDR = 21
OFFSET_TREE_HGT = 17
OFFSET_TREE_INDEX = 18
# SHA2 thash and prf hash only the 22 address bytes that can be non-zero.
ADDR_BYTES = 22


def _address(layer=0, tree=0, kind=0, keypair=0, chain=0, hash_=0,
             tree_height=0, tree_index=0):
    addr = bytearray(32)
    addr[OFFSET_LAYER] = layer
    addr[OFFSET_TREE:OFFSET_TREE + 8] = int(tree).to_bytes(8, 'big')
    addr[OFFSET_TYPE] = kind
    addr[OFFSET_KP_ADDR1] = keypair & 0xFF
    if kind in (TYPE_WOTS, TYPE_WOTSPRF):
        addr[OFFSET_CHAIN_ADDR] = chain & 0xFF
        addr[OFFSET_HASH_ADDR] = hash_ & 0xFF
    elif kind == TYPE_HASHTREE:
        addr[OFFSET_TREE_HGT] = tree_height & 0xFF
        addr[OFFSET_TREE_INDEX:OFFSET_TREE_INDEX + 4] = (
            int(tree_index).to_bytes(4, 'big'))
    return bytes(addr)


def _thash(prefix256, prefix512, addr, blocks):
    addr = addr[:ADDR_BYTES]
    if len(blocks) == 1:
        return hashlib.sha256(prefix256 + addr + blocks[0]).digest()
    return hashlib.sha512(prefix512 + addr + b''.join(blocks)).digest()[:N]


def _wots_leaf(sk_seed, p256, p512, layer, leaf_idx):
    pk_parts = []
    for chain in range(WOTS_LEN):
        addr = _address(layer=layer, kind=TYPE_WOTSPRF, keypair=leaf_idx,
                        chain=chain)
        value = hashlib.sha256(p256 + addr[:ADDR_BYTES] + sk_seed).digest()
        for step in range(WOTS_W - 1):
            addr = _address(layer=layer, kind=TYPE_WOTS, keypair=leaf_idx,
                            chain=chain, hash_=step)
            value = _thash(p256, p512, addr, [value])
        pk_parts.append(value)
    pk_addr = _address(layer=layer, kind=TYPE_WOTSPK, keypair=leaf_idx)
    return _thash(p256, p512, pk_addr, pk_parts)


def _merkle_root(sk_seed, p256, p512, layer):
    nodes = [_wots_leaf(sk_seed, p256, p512, layer, idx)
             for idx in range(1 << TREE_HEIGHT)]
    height = 0
    while len(nodes) > 1:
        parents = []
        for index in range(0, len(nodes), 2):
            addr = _address(layer=layer, kind=TYPE_HASHTREE,
                            tree_height=height + 1, tree_index=index // 2)
            parents.append(_thash(p256, p512, addr,
                                  [nodes[index], nodes[index + 1]]))
        nodes = parents
        height += 1
    return nodes[0]


def keygen_from_seed(seed: bytes):
    """Return ``(public_key, secret_key)`` for a 96-byte SLH-DSA seed."""
    seed = bytes(seed)
    if len(seed) != SEED_SIZE:
        raise ValueError("SLH-DSA key generation seed must be 96 bytes")
    sk_seed = seed[:N]
    pk_seed = seed[2 * N:3 * N]
    p256 = pk_seed + b'\x00' * (64 - N)
    p512 = pk_seed + b'\x00' * (128 - N)
    root = _merkle_root(sk_seed, p256, p512, LAYERS - 1)
    pk = pk_seed + root
    sk = seed + root
    return pk, sk
