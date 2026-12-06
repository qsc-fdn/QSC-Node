# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from typing import Optional

from qsc.core import config
from qsc.core.misc import logger, db
from qsc.core.delegation import DELEGATION_BOOK_ADDRESS, book_from_value
from qsc.core import timelock
from qsc.core.policy import POLICY_ADDRESS, empty_record, policy_from_value, policy_value
from qsc.core.validator_registry import POS_REGISTRY_ADDRESS
from qsc.generated import qsc_pb2, qscstateinfo_pb2


class State:
    def __init__(self, my_db=None):
        self._db = my_db
        if not my_db:
            self._db = db.DB()  # generate db object here
        self._tmp_state = None  # Temporary State file which needs to be fetched during migration to new db
        # Change State Version, each time any change made to leveldb structure
        self._state_version = config.dev.state_version

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._db is not None:
            if self._db.db is not None:
                del self._db.db
            del self._db
            self._db = None

    @property
    def state_version(self):
        return self._state_version

    @property
    def batch(self):
        return self._db.get_batch()

    @property
    def total_coin_supply(self):
        try:
            return int.from_bytes(self._db.get_raw(b'total_coin_supply'), byteorder='big', signed=False)
        except KeyError:
            return 0

    def get_state_version(self) -> int:
        try:
            version = self._db.get_raw(b'state_version')
            return int(version.decode())
        except KeyError:
            return 0
        except Exception:
            raise Exception("Exception while retrieving version")

    def put_state_version(self):
        try:
            self._db.put_raw(b'state_version', str(self._state_version).encode())
        except Exception:
            raise Exception("Exception while Setting version")

    def is_older_state_version(self):
        current_state_version = self.get_state_version()
        if current_state_version < self._state_version:
            return True
        return False

    def is_state_compatible(self) -> bool:
        current_state_version = self.get_state_version()
        if current_state_version > self._state_version:
            logger.warning("You have a state with Version %s", current_state_version)
            logger.warning("This node only supports State Version %s", self._state_version)
            return False
        elif self.is_older_state_version():
            logger.warning("Old State Version Found %s", current_state_version)

        return True

    def get_mainchain_height(self) -> int:
        try:
            return int.from_bytes(self._db.get_raw(b'blockheight'), byteorder='big', signed=False)
        except KeyError:
            pass
        except Exception as e:
            logger.error('get_blockheight Exception %s', e)

        return -1

    def update_mainchain_height(self, height, batch):
        self._db.put_raw(b'blockheight', height.to_bytes(8, byteorder='big', signed=False), batch)

    def get_re_org_limit(self) -> int:
        try:
            return int.from_bytes(self._db.get_raw(b'reorg_limit'), byteorder='big', signed=False)
        except KeyError:
            return 0
        except Exception as e:
            logger.error('get_re_org_limit Exception %s', e)

        return -1

    def update_re_org_limit(self, height, batch):
        reorg_limit = height - config.dev.reorg_limit
        if reorg_limit <= 0:
            return
        current_reorg_limit = self.get_re_org_limit()
        if reorg_limit <= current_reorg_limit:
            return
        self._db.put_raw(b'reorg_limit', reorg_limit.to_bytes(8, byteorder='big', signed=False), batch)

    def get_address_is_used(self, address: bytes) -> bool:
        # FIXME: Probably obsolete
        try:
            return self._db.get_raw(address)
        except KeyError:
            return False
        except Exception as e:
            # FIXME: Review
            logger.error('Exception in address_used')
            logger.exception(e)
            raise

    def write_batch(self, batch, sync=False):
        self._db.write_batch(batch, sync)

    def compact(self):
        self._db.compact()

    #########################################
    #########################################
    #########################################
    #########################################
    #########################################

    def _update_total_coin_supply(self, balance, batch):
        self._db.put_raw(b'total_coin_supply',
                         (self.total_coin_supply + balance).to_bytes(8, byteorder='big', signed=False),
                         batch)

    def _delete(self, key, batch):
        self._db.delete(key, batch)

    def put_dev_config_state(self, dev_config, batch):
        self._db.put_raw(dev_config.current_state_key, dev_config.SerializeToString(), batch)

    def get_dev_config_state(self, dev_config_state_key: bytes):
        try:
            data = self._db.get_raw(dev_config_state_key)
            pbdata = qsc_pb2.DevConfig()
            pbdata.ParseFromString(bytes(data))
            return pbdata
        except KeyError:
            logger.debug('[get_dev_config_state] Dev Config not found')
        except Exception as e:
            logger.error('[get_dev_config_state] %s', e)

        return None

    def get_dev_config_current_state_key(self):
        try:
            return self._db.get_raw(b'dev_config_current_state_key')
        except KeyError:
            logger.debug('[get_dev_config_current_state_key] Dev Config not found')
        except Exception as e:
            logger.error('[get_dev_config_current_state_key] %s', e)

        return None

    def put_dev_config_current_state_key(self, dev_config_state_key: bytes, batch):
        self._db.put_raw(b'dev_config_current_state_key', dev_config_state_key, batch)

    def put_fork_state(self, fork_state: qscstateinfo_pb2.ForkState, batch=None):
        self._db.put_raw(b'fork_state', fork_state.SerializeToString(), batch)

    def get_validator_registry(self) -> qsc_pb2.ValidatorRegistry:
        try:
            data = self._db.get_raw(POS_REGISTRY_ADDRESS)
            pbdata = qsc_pb2.ValidatorRegistry()
            pbdata.ParseFromString(bytes(data))
            return pbdata
        except KeyError:
            return qsc_pb2.ValidatorRegistry()
        except Exception as e:
            logger.error('Exception in get_validator_registry')
            logger.exception(e)
            return qsc_pb2.ValidatorRegistry()

    def put_validator_registry(self, pbdata: qsc_pb2.ValidatorRegistry, batch=None):
        if pbdata is None or len(pbdata.entries) == 0:
            self._db.delete(POS_REGISTRY_ADDRESS, batch)
        else:
            self._db.put_raw(POS_REGISTRY_ADDRESS,
                             pbdata.SerializeToString(deterministic=True), batch)

    def get_delegation_book(self) -> qsc_pb2.DelegationBook:
        try:
            return book_from_value(bytes(self._db.get_raw(DELEGATION_BOOK_ADDRESS)))
        except KeyError:
            return qsc_pb2.DelegationBook()
        except Exception as e:
            logger.error('Exception in get_delegation_book')
            logger.exception(e)
            return qsc_pb2.DelegationBook()

    def put_delegation_book(self, pbdata: qsc_pb2.DelegationBook, batch=None):
        if pbdata is None or len(pbdata.entries) == 0:
            self._db.delete(DELEGATION_BOOK_ADDRESS, batch)
        else:
            self._db.put_raw(DELEGATION_BOOK_ADDRESS,
                             pbdata.SerializeToString(deterministic=True), batch)

    def get_timelock_set(self) -> qsc_pb2.TimelockSet:
        """Outstanding locks, assembled from their own state-DB rows.

        The rows are a local index over the committed per-entry leaves; the
        state root does not depend on them.
        """
        pbdata = qsc_pb2.TimelockSet()
        try:
            for key, value in self._db.db.iterator(prefix=timelock.DB_PREFIX):
                record = timelock.entry_from_value(value)
                if record is not None:
                    pbdata.records.add().CopyFrom(record)
        except Exception as e:
            logger.error('Exception in get_timelock_set')
            logger.exception(e)
            return qsc_pb2.TimelockSet()
        return pbdata

    def put_timelock_set(self, pbdata: qsc_pb2.TimelockSet, batch=None,
                         changed_ids=None, removed_ids=None):
        """Write the rows for a block's lock changes.

        ``changed_ids`` and ``removed_ids`` let the apply path touch exactly the
        locks the block changed. Without them every record is written and every
        row that is no longer in the set is dropped, which is what a snapshot
        import needs.
        """
        records = {bytes(record.timelock): record
                   for record in (pbdata.records if pbdata is not None else [])}
        if changed_ids is None:
            changed_ids = set(records)
            removed_ids = set()
            for key, _ in self._db.db.iterator(prefix=timelock.DB_PREFIX):
                lock_id = bytes(key)[len(timelock.DB_PREFIX):]
                if lock_id not in records:
                    removed_ids.add(lock_id)
        for lock_id in changed_ids:
            record = records.get(bytes(lock_id))
            if record is None:
                continue
            self._db.put_raw(timelock.entry_db_key(lock_id),
                             timelock.entry_value(record), batch)
        for lock_id in (removed_ids or ()):
            self._db.delete(timelock.entry_db_key(lock_id), batch)

    def get_policy(self) -> qsc_pb2.PolicyRecord:
        """The committed policy record, or an empty one when none was ever written."""
        try:
            return policy_from_value(bytes(self._db.get_raw(POLICY_ADDRESS)))
        except KeyError:
            return empty_record()
        except Exception as e:
            logger.error('Exception in get_policy')
            logger.exception(e)
            return empty_record()

    def put_policy(self, record, batch=None):
        if record is None or not (record.revision or len(record.active) or len(record.scheduled)):
            self._db.delete(POLICY_ADDRESS, batch)
        else:
            self._db.put_raw(POLICY_ADDRESS, policy_value(record), batch)

    # Undo journal for policy updates: the previous record bytes, keyed by the
    # updating transaction. Non-consensus auxiliary state (it is never committed
    # to the tree), written in the same batch as the update so a reorg can restore
    # the exact prior record.
    @staticmethod
    def policy_undo_key(tx_hash: bytes) -> bytes:
        return b'policy_undo_' + bytes(tx_hash)

    def get_policy_undo(self, tx_hash: bytes) -> Optional[bytes]:
        try:
            return bytes(self._db.get_raw(self.policy_undo_key(tx_hash)))
        except KeyError:
            return None

    def put_policy_undo(self, tx_hash: bytes, raw: Optional[bytes], batch=None):
        key = self.policy_undo_key(tx_hash)
        if raw:
            self._db.put_raw(key, bytes(raw), batch)
        else:
            self._db.delete(key, batch)

    def delete_policy_undo(self, tx_hash: bytes, batch=None):
        self._db.delete(self.policy_undo_key(tx_hash), batch)

    def get_fork_state(self) -> Optional[qscstateinfo_pb2.ForkState]:
        try:
            data = self._db.get_raw(b'fork_state')
            fork_state = qscstateinfo_pb2.ForkState()
            fork_state.ParseFromString(bytes(data))
            return fork_state
        except KeyError:
            return None
        except Exception as e:
            logger.error('Exception in get_fork_state')
            logger.exception(e)
            raise

    def delete_fork_state(self, batch=None):
        self._db.delete(b'fork_state', batch)

    @staticmethod
    def generate_token_key(address, token_txhash) -> bytes:
        return b'token_' + address + b'_' + token_txhash

    @staticmethod
    def generate_slave_key(address, slave_pk) -> bytes:
        return b'slave_' + address + b'_' + slave_pk

    def get_slave_pk_access_type(self, address: bytes, slave_pk: bytes) -> qsc_pb2.SlaveMetadata:
        slave_key = self.generate_slave_key(address, slave_pk)
        try:
            slave_metadata = qsc_pb2.SlaveMetadata()
            slave_metadata.ParseFromString(self._db.get_raw(slave_key))
            return slave_metadata
        except KeyError:
            pass
        except Exception as e:
            logger.error('[get_slave_pk_access_type] %s', e)

        return None

    def get_token(self, address: bytes, token_txhash: bytes) -> qsc_pb2.TokenBalance:
        try:
            token_balance = qsc_pb2.TokenBalance()
            token_balance.ParseFromString(self._db.get_raw(self.generate_token_key(address, token_txhash)))
            return token_balance
        except KeyError:
            pass
        except Exception as e:
            logger.error('[get_token] %s', e)

        return None