# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

# leveldb code for maintaining account state data
import os
import weakref

import plyvel

from qsc.core import config
from qsc.core.misc import logger

__author__ = 'pete'


_OPEN_DBS = weakref.WeakSet()


def close_open_dbs_under(path):
    """Close every open database whose directory is inside ``path``."""
    root = os.path.abspath(path)
    prefix = root + os.sep
    for handle in list(_OPEN_DBS):
        db_dir = os.path.abspath(getattr(handle, 'db_dir', root))
        if db_dir == root or db_dir.startswith(prefix):
            handle.close()


class DB:
    def __init__(self, db_dir=None):
        self.db_dir = os.path.join(config.user.data_dir, config.dev.db_name)
        if db_dir:
            self.db_dir = db_dir
        logger.info('DB path: %s', self.db_dir)

        os.makedirs(self.db_dir, exist_ok=True)

        options = dict(max_open_files=getattr(config.user, 'db_max_open_files', 4096),
                       lru_cache_size=getattr(config.user, 'db_cache_size', 64 * 1024 * 1024),
                       write_buffer_size=getattr(config.user, 'db_write_buffer_size',
                                                  32 * 1024 * 1024),
                       compression='snappy')
        try:
            self.db = plyvel.DB(self.db_dir, **options)
        except Exception:
            self.db = plyvel.DB(self.db_dir, create_if_missing=True, **options)
            self.db.put(b'state_version', str(config.dev.state_version).encode())
        _OPEN_DBS.add(self)

    def close(self):
        handle = getattr(self, 'db', None)
        if handle is not None:
            self.db = None
            handle.close()
        _OPEN_DBS.discard(self)

    def open(self, db_dir=None):
        if db_dir:
            self.db_dir = db_dir
        self.db = plyvel.DB(self.db_dir,
                            max_open_files=getattr(config.user, 'db_max_open_files', 4096),
                            lru_cache_size=getattr(config.user, 'db_cache_size',
                                                   64 * 1024 * 1024),
                            write_buffer_size=getattr(config.user, 'db_write_buffer_size',
                                                      32 * 1024 * 1024),
                            compression='snappy')
        _OPEN_DBS.add(self)

    def RangeIter(self, key_obj_start, key_obj_end):
        if not isinstance(key_obj_start, bytes):
            key_obj_start = key_obj_start.encode()

        if not isinstance(key_obj_end, bytes):
            key_obj_end = key_obj_end.encode()

        return self.db.RangeIter(key_obj_start, key_obj_end)

    def get_db_keys(self, include_value: bool):
        return self.db.RangeIter(include_value=include_value)

    def delete(self, key_obj: bytes, batch=None):
        if batch:
            batch.delete(key_obj)
        else:
            self.db.delete(key_obj)

    def put_raw(self, key, value, batch=None):
        if batch:
            batch.put(key, value)
        else:
            self.db.put(key, value)

    def get_raw(self, key):
        if isinstance(key, str):
            key = bytes(key, 'utf-8')
        value = self.db.get(key)
        if value is None:
            raise KeyError
        return value

    def get_optional(self, key):
        """Value for ``key``, or ``None`` when the key is absent.

        ``get_raw`` raises ``KeyError`` for a missing key. Callers that treat
        absence as normal flow use this instead, so an expected miss does not
        cost an exception (P-06).
        """
        if isinstance(key, str):
            key = bytes(key, 'utf-8')
        return self.db.get(key)

    def get_batch(self):
        return self.db.write_batch()

    def compact(self):
        self.db.compact_range()

    def write_batch(self, batch, sync=False):
        batch.write()
        if sync:
            self.db.put(b'__qsc_sync_marker__', b'', sync=True)
            self.db.delete(b'__qsc_sync_marker__')