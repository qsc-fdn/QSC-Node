# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Sparse Merkle tree (SMT) used for QSC's state commitment.

Keys are 32-byte hashes (``address_key``); values are canonical account bytes or
``None`` for absence. The tree is depth 256, so every key has a unique path and
non-inclusion proofs are possible. Hash functions are domain-separated SHA-256,
which keeps the commitment independent of the signature scheme.

The first implementation is in-memory; a persistent backend can store the same
``(level, prefix) -> hash`` nodes in LevelDB without changing the proof format.
"""
import hashlib

DEPTH = 256
ZERO = b'\x00' * 32

KEY_DOMAIN = b'QSC-STATE-KEY'
LEAF_DOMAIN = b'QSC-SMT-LEAF'
NODE_DOMAIN = b'QSC-SMT-NODE'
EMPTY_DOMAIN = b'QSC-SMT-EMPTY'


def _hash(*parts: bytes) -> bytes:
    return hashlib.sha256(b''.join(parts)).digest()


# EMPTY[h] is the root of an empty subtree of height h (EMPTY[0] is an empty leaf).
EMPTY = [_hash(EMPTY_DOMAIN)]
for _ in range(DEPTH):
    EMPTY.append(_hash(NODE_DOMAIN, EMPTY[-1], EMPTY[-1]))


def address_key(address: bytes) -> bytes:
    if not isinstance(address, (bytes, bytearray)) or not address:
        raise ValueError('address must be non-empty bytes')
    return _hash(KEY_DOMAIN, bytes(address))


def leaf_hash(key: bytes, value: bytes = None) -> bytes:
    if value is None:
        return EMPTY[0]
    return _hash(LEAF_DOMAIN, bytes(key), bytes(value))


def node_hash(left: bytes, right: bytes) -> bytes:
    return _hash(NODE_DOMAIN, left, right)


class SparseMerkleTree:
    def __init__(self):
        # (level, prefix) -> hash. Absent entries are the default empty subtree.
        self._nodes = {}
        self._values = {}

    def __len__(self):
        return len(self._values)

    def get(self, key: bytes):
        return self._values.get(bytes(key))

    def _get(self, level: int, prefix: int) -> bytes:
        return self._nodes.get((level, prefix), EMPTY[DEPTH - level])

    def update(self, key: bytes, value: bytes = None):
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key = bytes(key)
        key_int = int.from_bytes(key, 'big')

        leaf = leaf_hash(key, value)
        if leaf == EMPTY[0]:
            self._nodes.pop((DEPTH, key_int), None)
            self._values.pop(key, None)
        else:
            self._nodes[(DEPTH, key_int)] = leaf
            self._values[key] = bytes(value)

        for level in range(DEPTH - 1, -1, -1):
            prefix = key_int >> (DEPTH - level)
            left = self._get(level + 1, prefix << 1)
            right = self._get(level + 1, (prefix << 1) | 1)
            node = node_hash(left, right)
            if node == EMPTY[DEPTH - level]:
                self._nodes.pop((level, prefix), None)
            else:
                self._nodes[(level, prefix)] = node

    def update_many(self, items):
        for key, value in items:
            self.update(key, value)

    @property
    def root(self) -> bytes:
        return self._get(0, 0)

    def prove(self, key: bytes) -> dict:
        key = bytes(key)
        if len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key_int = int.from_bytes(key, 'big')
        siblings = []
        for level in range(DEPTH - 1, -1, -1):
            child_prefix = key_int >> (DEPTH - 1 - level)
            siblings.append(self._get(level + 1, child_prefix ^ 1))
        return {'key': key, 'value': self._values.get(key), 'siblings': siblings}

    @staticmethod
    def verify_proof(key: bytes, value: bytes, siblings: list, root: bytes) -> bool:
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            return False
        if not isinstance(siblings, list) or len(siblings) != DEPTH:
            return False
        key_int = int.from_bytes(bytes(key), 'big')
        node = leaf_hash(bytes(key), value)
        for index, sibling in enumerate(siblings):
            if not isinstance(sibling, (bytes, bytearray)) or len(sibling) != 32:
                return False
            bit = (key_int >> index) & 1
            if bit == 0:
                node = node_hash(node, bytes(sibling))
            else:
                node = node_hash(bytes(sibling), node)
        return node == bytes(root)
