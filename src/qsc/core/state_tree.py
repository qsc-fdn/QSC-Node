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
from functools import lru_cache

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


@lru_cache(maxsize=131072)
def address_key(address: bytes) -> bytes:
    if not isinstance(address, (bytes, bytearray)) or not address:
        raise ValueError('address must be non-empty bytes')
    return hashlib.sha256(KEY_DOMAIN + bytes(address)).digest()


def leaf_hash(key: bytes, value: bytes = None) -> bytes:
    if value is None:
        return EMPTY[0]
    return _hash(LEAF_DOMAIN, bytes(key), bytes(value))


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(NODE_DOMAIN + left + right).digest()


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


_MISSING = object()
NODE_PREFIX = b'SMT'
VALUE_PREFIX = b'SMTV'


def node_key(level: int, prefix: int) -> bytes:
    return NODE_PREFIX + int(level).to_bytes(2, 'big') + int(prefix).to_bytes(32, 'big')


def value_key(key: bytes) -> bytes:
    return VALUE_PREFIX + bytes(key)


class PersistentStateTree:
    """SMT nodes/values stored in the node's LevelDB (lazy, journaled).

    ``begin``/``rollback`` restore the in-memory cache; the caller must also
    discard the LevelDB batch used for the rejected block.
    """

    def __init__(self, db, batch=None):
        self._db = db
        self._batch = batch
        self._nodes = {}
        self._values = {}
        self._journal = None

    def set_batch(self, batch):
        self._batch = batch

    def begin(self):
        self._journal = []

    def commit(self):
        self._journal = None

    def rollback(self):
        if self._journal is None:
            return
        for kind, key, old in reversed(self._journal):
            cache = self._nodes if kind == 'node' else self._values
            if old is _MISSING:
                cache.pop(key, None)
            else:
                cache[key] = old
        self._journal = None

    def _record(self, kind, key, cache):
        if self._journal is not None:
            self._journal.append((kind, key, cache.get(key, _MISSING)))

    def _read_node(self, level: int, prefix: int) -> bytes:
        cache_key = (level, prefix)
        if cache_key in self._nodes:
            return self._nodes[cache_key]
        value = self._db.get_optional(node_key(level, prefix))
        if value is None:
            value = EMPTY[DEPTH - level]
        else:
            value = bytes(value)
        self._nodes[cache_key] = value
        return value

    def _write_node(self, level: int, prefix: int, value: bytes):
        cache_key = (level, prefix)
        self._record('node', cache_key, self._nodes)
        self._nodes[cache_key] = value
        if value == EMPTY[DEPTH - level]:
            self._db.delete(node_key(level, prefix), self._batch)
        else:
            self._db.put_raw(node_key(level, prefix), value, self._batch)

    def get_value(self, key: bytes):
        key = bytes(key)
        if key in self._values:
            return self._values[key]
        value = self._db.get_optional(value_key(key))
        if value is not None:
            value = bytes(value)
        self._values[key] = value
        return value

    def _write_value(self, key: bytes, value: bytes = None):
        key = bytes(key)
        self._record('value', key, self._values)
        self._values[key] = value
        if value is None:
            self._db.delete(value_key(key), self._batch)
        else:
            self._db.put_raw(value_key(key), value, self._batch)

    def update(self, key: bytes, value: bytes = None):
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key = bytes(key)
        key_int = int.from_bytes(key, 'big')
        self._write_value(key, value)

        leaf = leaf_hash(key, value)
        if leaf == EMPTY[0]:
            self._write_node(DEPTH, key_int, EMPTY[0])
        else:
            self._write_node(DEPTH, key_int, leaf)

        for level in range(DEPTH - 1, -1, -1):
            prefix = key_int >> (DEPTH - level)
            left = self._read_node(level + 1, prefix << 1)
            right = self._read_node(level + 1, (prefix << 1) | 1)
            self._write_node(level, prefix, node_hash(left, right))

    def update_many(self, items):
        for key, value in items:
            self.update(key, value)

    @property
    def root(self) -> bytes:
        return self._read_node(0, 0)

    def prove(self, key: bytes) -> dict:
        key = bytes(key)
        if len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key_int = int.from_bytes(key, 'big')
        siblings = []
        for level in range(DEPTH - 1, -1, -1):
            child_prefix = key_int >> (DEPTH - 1 - level)
            siblings.append(self._read_node(level + 1, child_prefix ^ 1))
        return {'key': key, 'value': self.get_value(key), 'siblings': siblings}


NODE_TABLE = b'SMTN'
LEAF_TABLE = b'SMTL'


class ContentAddressedStateTree:
    """Immutable, content-addressed SMT nodes; enables historical proofs.

    Nodes are stored as ``node_hash -> left || right`` and leaves as
    ``leaf_hash -> value``. Old nodes are never deleted, so any retained root can
    still produce inclusion/non-inclusion proofs. A block's writes go to the
    supplied LevelDB batch; a rejected block discards the batch and rolls the
    in-memory root/caches back.
    """

    # Node cache bound. A cached node is immutable (its key is its hash), so it
    # stays valid across blocks; only the entries written by a rejected block
    # are dropped. Without this the cache was emptied on every block boundary
    # and each stake read paid one database lookup per tree level (P-01).
    CACHE_LIMIT = 65536

    def __init__(self, db, batch=None, root: bytes = None):
        self._db = db
        self._batch = batch
        self._root = bytes(root) if root is not None else EMPTY[DEPTH]
        self._start_root = self._root
        self._nodes = {}
        self._leaves = {}
        self._pending_writes = []

    def set_batch(self, batch):
        self._batch = batch

    def begin(self):
        self._start_root = self._root
        self._pending_writes = []

    def commit(self):
        # Keep the cache: the nodes are now in the batch that the caller writes.
        self._pending_writes = []

    def rollback(self):
        self._root = self._start_root
        for kind, key in reversed(self._pending_writes):
            cache = self._nodes if kind == 'node' else self._leaves
            cache.pop(key, None)
        self._pending_writes = []

    def _trim_cache(self):
        while len(self._nodes) > self.CACHE_LIMIT:
            self._nodes.pop(next(iter(self._nodes)), None)
        while len(self._leaves) > self.CACHE_LIMIT:
            self._leaves.pop(next(iter(self._leaves)), None)

    @property
    def root(self) -> bytes:
        return self._root

    def set_current_root(self, root: bytes):
        self._root = bytes(root)
        self._nodes.clear()
        self._leaves.clear()

    def check_root(self, root: bytes = None):
        root = bytes(root if root is not None else self._root)
        if root != EMPTY[DEPTH]:
            self._read_node(root)
        return True

    def _read_node(self, node_hash: bytes):
        cached = self._nodes.get(node_hash)
        if cached is not None:
            return cached
        data = self._db.get_raw(NODE_TABLE + node_hash)
        if len(data) != 64:
            raise ValueError('Invalid SMT node')
        children = (bytes(data[:32]), bytes(data[32:]))
        self._nodes[node_hash] = children
        self._trim_cache()
        return children

    def _read_leaf(self, leaf: bytes):
        if leaf in self._leaves:
            return self._leaves[leaf]
        value = self._db.get_optional(LEAF_TABLE + leaf)
        if value is not None:
            value = bytes(value)
        self._leaves[leaf] = value
        self._trim_cache()
        return value

    def _write_node(self, node_hash: bytes, left: bytes, right: bytes):
        if node_hash in self._nodes:
            return
        self._nodes[node_hash] = (left, right)
        self._pending_writes.append(('node', node_hash))
        self._db.put_raw(NODE_TABLE + node_hash, left + right, self._batch)
        self._trim_cache()

    def _write_leaf(self, leaf: bytes, value: bytes):
        if value is None or leaf in self._leaves:
            return
        self._leaves[leaf] = value
        self._pending_writes.append(('leaf', leaf))
        self._db.put_raw(LEAF_TABLE + leaf, value, self._batch)
        self._trim_cache()

    def update(self, key: bytes, value: bytes = None):
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key = bytes(key)
        key_int = int.from_bytes(key, 'big')

        siblings = []
        node = self._root
        for level in range(DEPTH):
            height = DEPTH - level
            if node == EMPTY[height]:
                left = right = EMPTY[height - 1]
            else:
                left, right = self._read_node(node)
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            if bit == 0:
                sibling, child = right, left
            else:
                sibling, child = left, right
            siblings.append(sibling)
            node = child

        leaf = leaf_hash(key, value)
        self._write_leaf(leaf, value)
        child = leaf
        for level in range(DEPTH - 1, -1, -1):
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            sibling = siblings[level]
            if bit == 0:
                left, right = child, sibling
            else:
                left, right = sibling, child
            node = node_hash(left, right)
            height = DEPTH - level
            if node != EMPTY[height]:
                self._write_node(node, left, right)
            child = node
        self._root = child

    def update_many(self, items):
        for key, value in items:
            self.update(key, value)

    def prove_at(self, root: bytes, key: bytes) -> dict:
        key = bytes(key)
        if len(key) != 32:
            raise ValueError('SMT key must be 32 bytes')
        key_int = int.from_bytes(key, 'big')
        siblings = []
        node = bytes(root)
        for level in range(DEPTH):
            height = DEPTH - level
            if node == EMPTY[height]:
                left = right = EMPTY[height - 1]
            else:
                left, right = self._read_node(node)
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            if bit == 0:
                sibling, child = right, left
            else:
                sibling, child = left, right
            siblings.append(sibling)
            node = child
        value = self._read_leaf(node) if node != EMPTY[0] else None
        return {'key': key, 'value': value, 'siblings': list(reversed(siblings))}

    def prove(self, key: bytes) -> dict:
        return self.prove_at(self._root, key)

    def prune(self, retained_roots, batch=None) -> int:
        """Delete nodes/leaves not reachable from any retained root."""
        marked_nodes = set()
        marked_leaves = set()
        stack = [(bytes(root), DEPTH) for root in retained_roots]
        while stack:
            node, height = stack.pop()
            if node == EMPTY[height]:
                continue
            if height == 0:
                marked_leaves.add(node)
                continue
            if node in marked_nodes:
                continue
            marked_nodes.add(node)
            left, right = self._read_node(node)
            stack.append((left, height - 1))
            stack.append((right, height - 1))

        deleted = 0
        # Iterate keys only; materializing every key/value pair here can
        # allocate hundreds of MB during pruning. Deletion is deferred so the
        # LevelDB iterator remains valid.
        stale_nodes = [key for key in self._db.db.iterator(prefix=NODE_TABLE, include_value=False)
                       if bytes(key[len(NODE_TABLE):]) not in marked_nodes]
        for key in stale_nodes:
            self._db.delete(key, batch)
        deleted += len(stale_nodes)
        stale_leaves = [key for key in self._db.db.iterator(prefix=LEAF_TABLE, include_value=False)
                        if bytes(key[len(LEAF_TABLE):]) not in marked_leaves]
        for key in stale_leaves:
            self._db.delete(key, batch)
        deleted += len(stale_leaves)
        self._nodes.clear()
        self._leaves.clear()
        self._pending_writes = []
        return deleted
