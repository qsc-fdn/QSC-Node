# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""
Sparse Merkle tree (SMT) used for QSC's state commitment.

Keys are hashes (``address_key``): 32 bytes with SHA-256 below the migration
fork, 64 bytes with legacy Keccak-512 at and above it. Values are canonical
account bytes or ``None`` for absence. The tree is depth 256 and uses the first
256 bits of the key for the path, so every path is unique and non-inclusion
proofs are possible. Hash functions are domain-separated, which keeps the
commitment independent of the signature scheme.

The first implementation is in-memory; a persistent backend can store the same
``(level, prefix) -> hash`` nodes in LevelDB without changing the proof format.
"""
import hashlib
from functools import lru_cache

from qsc.crypto.address import keccak_512

DEPTH = 256
ZERO = b'\x00' * 32
ZERO_KECCAK = b'\x00' * 64

KEY_DOMAIN = b'QSC-STATE-KEY'
LEAF_DOMAIN = b'QSC-SMT-LEAF'
NODE_DOMAIN = b'QSC-SMT-NODE'
EMPTY_DOMAIN = b'QSC-SMT-EMPTY'


def _hash_parts(parts, keccak: bool = False) -> bytes:
    data = b''.join(parts)
    if keccak:
        return keccak_512(data)
    return hashlib.sha256(data).digest()


def _use_keccak(height=None) -> bool:
    if height is None:
        return False
    from qsc.core import pos
    return int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT)


# EMPTY[h] (SHA-256) and EMPTY_KECCAK[h] (Keccak-512) are the roots of an
# empty subtree of height h; index 0 is an empty leaf.
EMPTY = [_hash_parts((EMPTY_DOMAIN,), False)]
EMPTY_KECCAK = [_hash_parts((EMPTY_DOMAIN,), True)]
for _ in range(DEPTH):
    EMPTY.append(_hash_parts((NODE_DOMAIN, EMPTY[-1], EMPTY[-1]), False))
    EMPTY_KECCAK.append(_hash_parts((NODE_DOMAIN, EMPTY_KECCAK[-1], EMPTY_KECCAK[-1]), True))


def _empty_table(keccak: bool):
    return EMPTY_KECCAK if keccak else EMPTY


def _is_new_key(key: bytes) -> bool:
    return len(key) == 64


def _path_int(key: bytes) -> int:
    """First 256 bits of the key select the SMT path."""
    return int.from_bytes(bytes(key[:32]), 'big')


@lru_cache(maxsize=131072)
def _address_key_cached(address: bytes, keccak: bool) -> bytes:
    return _hash_parts((KEY_DOMAIN, address), keccak)


def address_key(address: bytes, height=None, keccak: bool = None) -> bytes:
    if not isinstance(address, (bytes, bytearray)) or not address:
        raise ValueError('address must be non-empty bytes')
    if keccak is None:
        keccak = _use_keccak(height)
    return _address_key_cached(bytes(address), bool(keccak))


def leaf_hash(key: bytes, value: bytes = None, keccak: bool = None) -> bytes:
    if keccak is None:
        keccak = _is_new_key(bytes(key))
    empty = EMPTY_KECCAK[0] if keccak else EMPTY[0]
    if value is None:
        return empty
    return _hash_parts((LEAF_DOMAIN, bytes(key), bytes(value)), bool(keccak))


def node_hash(left: bytes, right: bytes, keccak: bool = None) -> bytes:
    if keccak is None:
        keccak = _is_new_key(bytes(left))
    return _hash_parts((NODE_DOMAIN, bytes(left), bytes(right)), bool(keccak))


class SparseMerkleTree:
    def __init__(self, height=None, keccak: bool = None):
        # (level, prefix) -> hash. Absent entries are the default empty subtree.
        self.keccak = _use_keccak(height) if keccak is None else bool(keccak)
        self._empty = _empty_table(self.keccak)
        self._key_len = 64 if self.keccak else 32
        self._nodes = {}
        self._values = {}

    def _key_int(self, key) -> int:
        if not isinstance(key, (bytes, bytearray)) or len(key) != self._key_len:
            raise ValueError('SMT key must be %d bytes' % self._key_len)
        return _path_int(bytes(key))

    def __len__(self):
        return len(self._values)

    def get(self, key: bytes):
        return self._values.get(bytes(key))

    def _get(self, level: int, prefix: int) -> bytes:
        return self._nodes.get((level, prefix), self._empty[DEPTH - level])

    def update(self, key: bytes, value: bytes = None):
        key = bytes(key)
        key_int = self._key_int(key)

        leaf = leaf_hash(key, value, self.keccak)
        if leaf == self._empty[0]:
            self._nodes.pop((DEPTH, key_int), None)
            self._values.pop(key, None)
        else:
            self._nodes[(DEPTH, key_int)] = leaf
            self._values[key] = bytes(value)

        for level in range(DEPTH - 1, -1, -1):
            prefix = key_int >> (DEPTH - level)
            left = self._get(level + 1, prefix << 1)
            right = self._get(level + 1, (prefix << 1) | 1)
            node = node_hash(left, right, self.keccak)
            if node == self._empty[DEPTH - level]:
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
        key_int = self._key_int(key)
        siblings = []
        for level in range(DEPTH - 1, -1, -1):
            child_prefix = key_int >> (DEPTH - 1 - level)
            siblings.append(self._get(level + 1, child_prefix ^ 1))
        return {'key': key, 'value': self._values.get(key), 'siblings': siblings}

    @staticmethod
    def verify_proof(key: bytes, value: bytes, siblings: list, root: bytes) -> bool:
        if not isinstance(key, (bytes, bytearray)):
            return False
        root = bytes(root)
        keccak = len(root) == 64 or len(bytes(key)) == 64
        key_len = 64 if keccak else 32
        hash_len = 64 if keccak else 32
        if len(key) != key_len:
            return False
        if not isinstance(siblings, list) or len(siblings) != DEPTH:
            return False
        key_int = _path_int(bytes(key))
        node = leaf_hash(bytes(key), value, keccak)
        for index, sibling in enumerate(siblings):
            if not isinstance(sibling, (bytes, bytearray)) or len(sibling) != hash_len:
                return False
            bit = (key_int >> index) & 1
            if bit == 0:
                node = node_hash(node, bytes(sibling), keccak)
            else:
                node = node_hash(bytes(sibling), node, keccak)
        return node == root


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

    CACHE_LIMIT = 65536

    def __init__(self, db, batch=None, height=None, keccak: bool = None):
        self._db = db
        self._batch = batch
        self.keccak = _use_keccak(height) if keccak is None else bool(keccak)
        self._empty = _empty_table(self.keccak)
        self._key_len = 64 if self.keccak else 32
        self._nodes = {}
        self._values = {}
        self._journal = None

    def set_batch(self, batch):
        self._batch = batch

    def begin(self):
        self._journal = []

    def commit(self):
        self._journal = None
        self._trim_cache()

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
        self._trim_cache()

    def _trim_cache(self):
        if self._journal is not None:
            return
        while len(self._nodes) > self.CACHE_LIMIT:
            self._nodes.pop(next(iter(self._nodes)), None)
        while len(self._values) > self.CACHE_LIMIT:
            self._values.pop(next(iter(self._values)), None)

    def _record(self, kind, key, cache):
        if self._journal is not None:
            self._journal.append((kind, key, cache.get(key, _MISSING)))

    def _read_node(self, level: int, prefix: int) -> bytes:
        cache_key = (level, prefix)
        if cache_key in self._nodes:
            return self._nodes[cache_key]
        value = self._db.get_optional(node_key(level, prefix))
        if value is None:
            value = self._empty[DEPTH - level]
        else:
            value = bytes(value)
        self._nodes[cache_key] = value
        self._trim_cache()
        return value

    def _write_node(self, level: int, prefix: int, value: bytes):
        cache_key = (level, prefix)
        self._record('node', cache_key, self._nodes)
        self._nodes[cache_key] = value
        if value == self._empty[DEPTH - level]:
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
        self._trim_cache()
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
        if not isinstance(key, (bytes, bytearray)) or len(key) != self._key_len:
            raise ValueError('SMT key must be %d bytes' % self._key_len)
        key = bytes(key)
        key_int = _path_int(key)
        self._write_value(key, value)

        leaf = leaf_hash(key, value, self.keccak)
        if leaf == self._empty[0]:
            self._write_node(DEPTH, key_int, self._empty[0])
        else:
            self._write_node(DEPTH, key_int, leaf)

        for level in range(DEPTH - 1, -1, -1):
            prefix = key_int >> (DEPTH - level)
            left = self._read_node(level + 1, prefix << 1)
            right = self._read_node(level + 1, (prefix << 1) | 1)
            self._write_node(level, prefix, node_hash(left, right, self.keccak))

    def update_many(self, items):
        for key, value in items:
            self.update(key, value)

    @property
    def root(self) -> bytes:
        return self._read_node(0, 0)

    def prove(self, key: bytes) -> dict:
        key = bytes(key)
        if len(key) != self._key_len:
            raise ValueError('SMT key must be %d bytes' % self._key_len)
        key_int = _path_int(key)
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

    def __init__(self, db, batch=None, root: bytes = None, height=None, keccak: bool = None,
                 write_log=None):
        self._db = db
        self._batch = batch
        self._write_log = write_log
        if keccak is None:
            keccak = (len(bytes(root)) == 64) if root is not None else _use_keccak(height)
        self.keccak = bool(keccak)
        self._empty = _empty_table(self.keccak)
        self._key_len = 64 if self.keccak else 32
        self._root = bytes(root) if root is not None else self._empty[DEPTH]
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
        empty = _empty_table(len(root) == 64)
        if root != empty[DEPTH]:
            self._read_node(root)
        return True

    def _read_node(self, node_hash: bytes):
        cached = self._nodes.get(node_hash)
        if cached is not None:
            return cached
        data = self._db.get_raw(NODE_TABLE + node_hash)
        child_len = 64 if len(node_hash) == 64 else 32
        if len(data) != child_len * 2:
            raise ValueError('Invalid SMT node')
        children = (bytes(data[:child_len]), bytes(data[child_len:]))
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

    def _log_new_key(self, key: bytes):
        if self._write_log is not None and self._db.get_optional(key) is None:
            self._write_log(key)

    def _write_node(self, node_hash: bytes, left: bytes, right: bytes):
        if node_hash in self._nodes:
            return
        self._nodes[node_hash] = (left, right)
        self._pending_writes.append(('node', node_hash))
        key = NODE_TABLE + node_hash
        self._log_new_key(key)
        self._db.put_raw(key, left + right, self._batch)
        self._trim_cache()

    def _write_leaf(self, leaf: bytes, value: bytes):
        if value is None or leaf in self._leaves:
            return
        self._leaves[leaf] = value
        self._pending_writes.append(('leaf', leaf))
        key = LEAF_TABLE + leaf
        self._log_new_key(key)
        self._db.put_raw(key, value, self._batch)
        self._trim_cache()

    def update(self, key: bytes, value: bytes = None):
        if not isinstance(key, (bytes, bytearray)) or len(key) != self._key_len:
            raise ValueError('SMT key must be %d bytes' % self._key_len)
        key = bytes(key)
        key_int = _path_int(key)

        siblings = []
        node = self._root
        for level in range(DEPTH):
            height = DEPTH - level
            if node == self._empty[height]:
                left = right = self._empty[height - 1]
            else:
                left, right = self._read_node(node)
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            if bit == 0:
                sibling, child = right, left
            else:
                sibling, child = left, right
            siblings.append(sibling)
            node = child

        leaf = leaf_hash(key, value, self.keccak)
        self._write_leaf(leaf, value)
        child = leaf
        for level in range(DEPTH - 1, -1, -1):
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            sibling = siblings[level]
            if bit == 0:
                left, right = child, sibling
            else:
                left, right = sibling, child
            node = node_hash(left, right, self.keccak)
            height = DEPTH - level
            if node != self._empty[height]:
                self._write_node(node, left, right)
            child = node
        self._root = child

    def update_many(self, items):
        for key, value in items:
            self.update(key, value)

    def prove_at(self, root: bytes, key: bytes) -> dict:
        key = bytes(key)
        root = bytes(root)
        keccak = len(root) == 64
        key_len = 64 if keccak else 32
        if len(key) != key_len:
            raise ValueError('SMT key must be %d bytes for this root' % key_len)
        empty = _empty_table(keccak)
        key_int = _path_int(key)
        siblings = []
        node = root
        for level in range(DEPTH):
            height = DEPTH - level
            if node == empty[height]:
                left = right = empty[height - 1]
            else:
                left, right = self._read_node(node)
            bit = (key_int >> (DEPTH - 1 - level)) & 1
            if bit == 0:
                sibling, child = right, left
            else:
                sibling, child = left, right
            siblings.append(sibling)
            node = child
        value = self._read_leaf(node) if node != empty[0] else None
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
            empty = _empty_table(len(node) == 64)
            if node == empty[height]:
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
