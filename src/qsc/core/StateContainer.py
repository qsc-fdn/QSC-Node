from qsc.core.config import DevConfig
from qsc.core.delegation import DELEGATION_BOOK_ADDRESS, book_from_value
from qsc.core.formulas import block_reward
from qsc.core.Indexer import Indexer
from qsc.core.PaginatedData import PaginatedData
from qsc.core.PaginatedBitfield import PaginatedBitfield
from qsc.core.misc import db, logger
from qsc.core.policy import POLICY_ADDRESS, policy_from_value
from qsc.core import timelock
from qsc.core.policy import empty_record as policy_record_empty
from qsc.core.policy import value_at as policy_value_at
from qsc.core.validator_registry import POS_REGISTRY_ADDRESS, registry_from_value
from qsc.generated import qsc_pb2


class StateContainer:
    def __init__(self,
                 addresses_state: dict,
                 tokens: Indexer,
                 slaves: Indexer,
                 lattice_pk: Indexer,
                 multi_sig_spend_txs: dict,
                 votes_stats: dict,
                 block_number: int,
                 total_coin_supply: int,
                 current_dev_config: DevConfig,
                 write_access: bool,
                 my_db: db,
                 batch):
        self.delete_keys = set()
        self.paginated_bitfield = PaginatedBitfield(write_access, my_db)
        self.paginated_tx_hash = PaginatedData(b'p_tx_hash', write_access, my_db)
        self.paginated_tokens_hash = PaginatedData(b'p_tokens', write_access, my_db)
        self.paginated_slaves_hash = PaginatedData(b'p_slaves', write_access, my_db)
        self.paginated_lattice_pk = PaginatedData(b'p_lattice_pk', write_access, my_db)
        self.paginated_multisig_address = PaginatedData(b'p_multisig_address', write_access, my_db)
        self.paginated_multi_sig_spend = PaginatedData(b'p_multi_sig_spend', write_access, my_db)
        self.paginated_inbox_message = PaginatedData(b'p_inbox_message', write_access, my_db)

        self.addresses_state = addresses_state

        self.tokens = tokens
        self.slaves = slaves
        self.lattice_pk = lattice_pk
        self.multi_sig_spend_txs = multi_sig_spend_txs
        self.votes_stats = votes_stats
        self.block_number = block_number  # Block number that is being processed
        if block_number == 0:
            # The genesis coinbase is the initial allocation, not an emission
            # reward. Debiting it from the max-supply account leaves exactly the
            # emission reserve for the following blocks.
            self.block_reward = int(current_dev_config.supplied_coins)
        else:
            self.block_reward = int(block_reward(block_number, current_dev_config))
        self.batch = batch
        self.db = my_db
        self.current_dev_config = current_dev_config

        # Keeps track of last update so that it can be reverted
        self.last_addresses_state = dict()
        self.last_tokens = Indexer(b'token', self.db)
        self.last_slaves = Indexer(b'slave', self.db)
        self.last_lattice_pk = Indexer(b'lattice_pk', self.db)
        self.last_multi_sig_spend_txs = dict()
        self.last_votes_stats = dict()

        self._total_coin_supply = total_coin_supply  # TODO: Coinbase transaction of current block is not included

        self.validator_registry = self._load_validator_registry(my_db)
        self.delegation_book = self._load_delegation_book(my_db)
        self.timelock_set = self._load_timelock_set(my_db)
        # The parent's ids, so a commit can write only the locks this block
        # added or settled instead of every outstanding lock.
        self.timelock_ids_at_load = timelock.record_ids(self.timelock_set)

        # Governance policy (design §3). The record is read from the committed
        # leaf; an absent record means the compiled defaults are in force.
        self.policy_record = self._load_policy_record(my_db)
        # Approval weight must come from the parent state root, not from the
        # live DB: ChainManager injects a reader here so a fork is judged against
        # its own parent.
        self.stake_lookup = None
        # The block this container is applied on top of. Liveness accounting is
        # defined over the parent's chain, so a liveness penalty has to be judged
        # against this hash and not against whatever is canonical right now.
        self.parent_headerhash = b''
        # ChainManager injects ``address -> missed proposals in the window ending
        # at parent_headerhash`` here; a transaction cannot walk the chain itself.
        self.liveness_lookup = None

    def _load_policy_record(self, my_db) -> qsc_pb2.PolicyRecord:
        try:
            return policy_from_value(bytes(my_db.get_raw(POLICY_ADDRESS)))
        except KeyError:
            return policy_record_empty()
        except Exception:
            return policy_record_empty()

    def policy_value_at(self, namespace: str, key: str, height: int, default: bytes = None):
        return policy_value_at(self.policy_record, namespace, key, height, default)

    def _load_timelock_set(self, my_db) -> qsc_pb2.TimelockSet:
        pbdata = qsc_pb2.TimelockSet()
        try:
            for _, value in my_db.db.iterator(prefix=timelock.DB_PREFIX):
                record = timelock.entry_from_value(value)
                if record is not None:
                    pbdata.records.add().CopyFrom(record)
        except Exception:
            return qsc_pb2.TimelockSet()
        return pbdata

    def _load_delegation_book(self, my_db) -> qsc_pb2.DelegationBook:
        try:
            return book_from_value(bytes(my_db.get_raw(DELEGATION_BOOK_ADDRESS)))
        except KeyError:
            return qsc_pb2.DelegationBook()
        except Exception:
            return qsc_pb2.DelegationBook()

    def _load_validator_registry(self, my_db) -> qsc_pb2.ValidatorRegistry:
        try:
            data = my_db.get_raw(POS_REGISTRY_ADDRESS)
            return registry_from_value(bytes(data))
        except KeyError:
            return qsc_pb2.ValidatorRegistry()
        except Exception:
            return qsc_pb2.ValidatorRegistry()

    @property
    def total_coin_supply(self):
        return self._total_coin_supply

    @staticmethod
    def _copy_key_value(src: dict, dst: dict) -> bool:
        for key in src:
            if key in dst:
                StateContainer._revert_copy_key_value(src, dst, False)
                return False
            dst[key] = src[key]

        return True

    @staticmethod
    def _revert_copy_key_value(src: dict, dst: dict, error_if_key_not_found: bool) -> bool:
        for key in src:
            if key in dst:
                del dst[key]
            elif error_if_key_not_found:
                logger.error("Key %s not found while reverting key from state_container", key)
                return False

        return True

    def update(self,
               addresses_state: dict,
               tokens: Indexer,
               slaves: Indexer,
               lattice_pk: Indexer,
               multi_sig_spend_txs: dict,
               votes_stats: dict) -> bool:

        self.last_addresses_state = addresses_state
        self.last_tokens = tokens
        self.last_slaves = slaves
        self.last_lattice_pk = lattice_pk
        self.last_multi_sig_spend_txs = multi_sig_spend_txs
        self.last_votes_stats = votes_stats

        if not self._copy_key_value(addresses_state, self.addresses_state):
            logger.error("Error updating addresses_state in state_container")
            return False

        if not self._copy_key_value(tokens.data, self.tokens.data):
            logger.error("Error updating tokens in state_container")
            return False

        if not self._copy_key_value(slaves.data, self.slaves.data):
            logger.error("Error updating slaves in state_container")
            return False

        if not self._copy_key_value(lattice_pk.data, self.lattice_pk.data):
            logger.error("Error updating lattice_pk in state_container")
            return False

        if not self._copy_key_value(multi_sig_spend_txs, self.multi_sig_spend_txs):
            logger.error("Error updating multi_sig_spend_txs in state_container")
            return False

        if not self._copy_key_value(votes_stats, self.votes_stats):
            logger.error("Error updating votes_stats in state_container")
            return False

        return True

    def revert_update(self) -> bool:
        if not self._revert_copy_key_value(self.last_addresses_state, self.addresses_state, True):
            logger.error("Error reverting last_addresses_state from state_container")
            return False
        self.last_addresses_state = dict()

        if not self._revert_copy_key_value(self.last_tokens.data, self.tokens.data, True):
            logger.error("Error reverting last_tokens from state_container")
            return False
        self.last_tokens = Indexer(b'token', self.db)

        if not self._revert_copy_key_value(self.last_slaves.data, self.slaves.data, True):
            logger.error("Error reverting last_slaves from state_container")
            return False
        self.last_slaves = Indexer(b'slave', self.db)

        if not self._revert_copy_key_value(self.last_lattice_pk.data, self.lattice_pk.data, True):
            logger.error("Error reverting last_lattice_pk from state_container")
            return False
        self.last_lattice_pk = Indexer(b'lattice_pk', self.db)

        if not self._revert_copy_key_value(self.last_multi_sig_spend_txs, self.multi_sig_spend_txs, True):
            logger.error("Error reverting last_multi_sig_spend_txs from state_container")
            return False
        self.last_multi_sig_spend_txs = dict()

        if not self._revert_copy_key_value(self.last_votes_stats, self.votes_stats, True):
            logger.error("Error reverting last_votes_stats from state_container")
            return False
        self.last_votes_stats = dict()

        return True
