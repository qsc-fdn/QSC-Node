# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

from abc import ABCMeta, abstractmethod
from math import log, floor

from google.protobuf.json_format import MessageToJson, Parse
from pyqrllib.pyqrllib import bin2hstr, QRLHelper
from qsc.crypto.misc import address_from_pk
from qsc.crypto.slhdsa import is_slhdsa_pk, validate_signature as slhdsa_validate_signature, SIGNATURE_SIZE as SLHDSA_SIGNATURE_SIZE

from qsc.core import config
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs import build_tx as main_build_tx
from qsc.crypto.misc import sha256
from qsc.generated import qsc_pb2
from qsc.crypto.xmss import XMSS

CODEMAP = {
    'transfer': 1,
    'coinbase': 2,
    'latticePK': 3,
    'message': 4,
    'token': 5,
    'transfer_token': 6,
    'slave': 7,
    'multi_sig_create': 8,
    'multi_sig_spend': 9,
    'multi_sig_vote': 10,
    'stake': 11,
    'unstake': 12,
    'withdraw_stake': 13,
    'slash': 14,
}


class Transaction(object, metaclass=ABCMeta):
    """
    Abstract Base class to be derived by all other transactions
    """

    def __init__(self, protobuf_transaction=None):
        self._data = protobuf_transaction  # This object cointains persistable data
        if protobuf_transaction is None:
            self._data = qsc_pb2.Transaction()
        self._data_hash_key = None
        self._data_hash_value = None
        self._txhash_key = None
        self._txhash_value = None

    def __lt__(self, tx):
        if self.fee < tx.fee:
            return True
        return False

    def __gt__(self, tx):
        if self.fee > tx.fee:
            return True
        return False

    @property
    def size(self):
        return self._data.ByteSize()

    # Largest XMSS signature the per-type limits were sized for (height 30).
    XMSS_MAX_SIGNATURE_SIZE = 3140
    # Headroom over the XMSS^MT 20/2 signature (4,966 bytes).
    XMSSMT_MAX_SIGNATURE_SIZE = 8192

    def _max_size_limit(self, base_limit: int) -> int:
        """Per-type size limit, widened for the larger modern signature schemes."""
        pk = self.PK
        if is_slhdsa_pk(pk):
            return base_limit - self.XMSS_MAX_SIGNATURE_SIZE + SLHDSA_SIGNATURE_SIZE
        if pk and len(pk) == 67 and (pk[0] >> 4) == 1:  # XMSS^MT descriptor
            return base_limit - self.XMSS_MAX_SIGNATURE_SIZE + self.XMSSMT_MAX_SIGNATURE_SIZE
        return base_limit

    @property
    def max_size_limit(self):
        raise NotImplementedError

    @property
    def pbdata(self):
        """
        Returns a protobuf object that contains persistable data representing this object
        :return: A protobuf Transaction object
        :rtype: qsc_pb2.Transaction
        """
        return self._data

    @property
    def type(self):
        return self._data.WhichOneof('transactionType')

    @property
    def fee(self):
        return self._data.fee

    @property
    def nonce(self):
        return self._data.nonce

    @property
    def master_addr(self):
        return self._data.master_addr

    @property
    def addr_from(self):
        if self.master_addr:
            return self.master_addr

        return address_from_pk(self.PK)

    @property
    def ots_key(self):
        # SLH-DSA is stateless: there is no one-time-signature index.
        if is_slhdsa_pk(self.PK):
            return None
        return self.get_ots_from_signature(self.signature)

    @staticmethod
    def get_ots_from_signature(signature):
        try:
            return int(bin2hstr(signature[0:4]), 16)
        except ValueError:
            raise ValueError('OTS Key Index: First 4 bytes of signature are invalid')

    @staticmethod
    def calc_allowed_decimals(value):
        if not isinstance(value, int):
            raise ValueError('value should be of integer type')
        if value == 0:
            return 19

        # floor value could be negative, so return 0 when the floor value is negative
        return max(floor(19 - log(value, 10)), 0)

    @property
    def PK(self):
        return self._data.public_key

    @property
    def signature(self):
        return self._data.signature

    @staticmethod
    def from_pbdata(pbdata: qsc_pb2.Transaction):
        return main_build_tx(pbdata.WhichOneof('transactionType'), pbdata)

    @staticmethod
    def from_json(json_data):
        pbdata = qsc_pb2.Transaction()
        Parse(json_data, pbdata)
        return Transaction.from_pbdata(pbdata)

    @staticmethod
    def get_slave(tx):
        addr_from_pk = address_from_pk(tx.PK)
        if addr_from_pk != tx.addr_from:
            return addr_from_pk
        return None

    @property
    def txhash(self) -> bytes:
        return self._data.transaction_hash

    def validate_size(self) -> bool:
        return self.size <= self.max_size_limit

    def update_txhash(self):
        self._data.transaction_hash = self.generate_txhash()

    def generate_txhash(self):
        key = (self.get_data_hash(), bytes(self.signature), bytes(self.PK))
        if key != self._txhash_key:
            self._txhash_key = key
            self._txhash_value = sha256(key[0] + key[1] + key[2])
        return self._txhash_value

    def get_data_bytes(self) -> bytes:
        """
        This method returns the essential bytes that represent the transaction and will be later signed
        :return:
        """
        raise NotImplementedError

    def get_data_hash(self) -> bytes:
        """
        This method returns the hashes of the transaction data.
        :return:
        """
        data = self.get_data_bytes()
        if data != self._data_hash_key:
            self._data_hash_key = data
            self._data_hash_value = sha256(data)
        return self._data_hash_value

    def sign(self, object_with_sign_method):
        self._data.signature = object_with_sign_method.sign(self.get_data_hash())
        self.update_txhash()

    def set_affected_address(self, addresses_set: set):
        addresses_set.add(self.addr_from)
        addresses_set.add(address_from_pk(self.PK))

    @abstractmethod
    def _validate_custom(self) -> bool:
        """
        This is an extension point for derived classes validation
        If derived classes need additional field validation they should override this member
        """
        raise NotImplementedError

    @abstractmethod
    def _validate_extended(self, state_container: StateContainer) -> bool:
        raise NotImplementedError

    @abstractmethod
    def apply(self,
              state: State,
              state_container: StateContainer) -> bool:
        raise NotImplementedError

    @abstractmethod
    def revert(self,
               state: State,
               state_container: StateContainer) -> bool:
        raise NotImplementedError

    def validate_transaction_pool(self, transaction_pool):
        if is_slhdsa_pk(self.PK):
            return True
        for tx_set in transaction_pool:
            txn = tx_set[1].transaction
            if txn.txhash == self.txhash:
                continue

            if self.PK != txn.PK:
                continue

            if txn.ots_key == self.ots_key:
                logger.info('State validation failed for %s because: OTS Public key re-use detected',
                            bin2hstr(self.txhash))
                logger.info('Subtype %s', self.type)
                return False

        return True

    def validate(self, verify_signature=True) -> bool:
        """
        This method calls validate_or_raise, logs any failure and returns True or False accordingly
        The main purpose is to avoid exceptions and accommodate legacy code
        :return: True is the transaction is valid
        :rtype: bool
        """
        try:
            self.validate_or_raise(verify_signature)
        except ValueError as e:
            logger.info('[%s] failed validate_tx', bin2hstr(self.txhash))
            logger.warning(str(e))
            return False
        except Exception as e:
            logger.exception(e)
            return False
        return True

    def validate_all(self, state_container: StateContainer, check_nonce=True) -> bool:
        if state_container.block_number >= state_container.current_dev_config.hard_fork_heights[2]:
            for banned_address in state_container.current_dev_config.banned_address:
                tx_type = self.pbdata.WhichOneof('transactionType')
                addr_from_pk = None
                if tx_type != 'coinbase':
                    addr_from_pk = address_from_pk(self.PK)

                if addr_from_pk == banned_address or self.master_addr == banned_address:
                    logger.warning("Banned QRL Address found in master_addr or pk")
                    return False
                if tx_type == 'coinbase':
                    if self.pbdata.coinbase.addr_to == banned_address:
                        logger.warning("Banned QRL Address found in coinbase.addr_to")
                        return False
                elif tx_type == 'message':
                    if self.pbdata.message.addr_to == banned_address:
                        logger.warning("Banned QRL Address found in message.addr_to")
                        return False
                elif tx_type == 'transfer':
                    for addr_to in self.pbdata.transfer.addrs_to:
                        if banned_address == addr_to:
                            logger.warning("Banned QRL Address found in transfer.addr_to")
                            return False

        if self.pbdata.WhichOneof('transactionType') == 'coinbase':
            if not self._validate_extended(state_container):
                return False
            return True

        if not self.validate(True):  # It also calls _validate_custom
            return False
        if not self.validate_slave(state_container):
            return False
        if not self._validate_extended(state_container):
            return False

        addr_from_pk = address_from_pk(self.PK)
        addr_from_pk_state = state_container.addresses_state[addr_from_pk]

        expected_nonce = addr_from_pk_state.nonce + 1

        if check_nonce and self.nonce != expected_nonce:
            logger.warning('nonce incorrect, invalid tx')
            logger.warning('subtype: %s', self.type)
            logger.warning('%s actual: %s expected: %s',
                           OptimizedAddressState.bin_to_qaddress(addr_from_pk),
                           self.nonce,
                           expected_nonce)
            return False

        if not is_slhdsa_pk(self.PK):
            if state_container.paginated_bitfield.load_bitfield_and_ots_key_reuse(addr_from_pk_state.address,
                                                                                  self.ots_key):
                logger.warning('pubkey reuse detected: invalid tx %s', bin2hstr(self.txhash))
                logger.warning('subtype: %s', self.type)
                return False

            # The top config.RESERVED_OTS_KEYS OTS keys of every tree are kept in
            # reserve for the final "transfer all" sweep. A reserved key may only
            # be used by a transaction that drains the spending account.
            reserved_from = (2 ** OptimizedAddressState.get_height_from_address(addr_from_pk)) - config.RESERVED_OTS_KEYS
            if self.ots_key >= reserved_from and not self._is_final_sweep(state_container):
                logger.warning('reserved OTS key used by a non-sweeping transaction: invalid tx %s',
                               bin2hstr(self.txhash))
                logger.warning('subtype: %s', self.type)
                return False

        return True

    def _is_final_sweep(self, state_container: StateContainer) -> bool:
        """
        True if this transaction spends the entire balance of the spending
        account (a "transfer all"). Only such transactions may use a reserved
        OTS key.
        """
        if self.pbdata.WhichOneof('transactionType') != 'transfer':
            return False

        addr_from_state = state_container.addresses_state.get(self.addr_from)
        if addr_from_state is None:
            return False

        # Only outputs that leave the account reduce its balance. A transfer back
        # to the sender must not be counted as "draining" it, otherwise a
        # self-send would be accepted as a sweep, burn the reserved key and
        # leave the remaining coins locked.
        addr_from = self.addr_from
        outgoing = sum(amount
                       for addr_to, amount in zip(self.pbdata.transfer.addrs_to,
                                                  self.pbdata.transfer.amounts)
                       if addr_to != addr_from)
        return addr_from_state.balance > 0 and outgoing + self.fee == addr_from_state.balance

    # TODO: will need state_container
    def _coinbase_filter(self):
        if config.dev.coinbase_address in [address_from_pk(self.PK), self.master_addr]:
            raise ValueError('Coinbase Address only allowed to do Coinbase Transaction')

    def _get_allowed_access_types(self):
        return [0]

    def _get_master_address(self):
        return self.addr_from

    # TODO: will need state_container
    def validate_or_raise(self, verify_signature=True) -> bool:
        """
        This method will validate a transaction and raise exception if problems are found
        :return: True if the exception is valid, exceptions otherwise
        :rtype: bool
        """
        if not self._validate_custom():
            raise ValueError("Custom validation failed")

        self._coinbase_filter()

        expected_transaction_hash = self.generate_txhash()
        if verify_signature and self.txhash != expected_transaction_hash:
            logger.warning('Invalid Transaction hash')
            logger.warning('Expected Transaction hash %s', bin2hstr(expected_transaction_hash))
            logger.warning('Found Transaction hash %s', bin2hstr(self.txhash))
            raise ValueError("Invalid Transaction Hash")

        if verify_signature:
            if is_slhdsa_pk(self.PK):
                valid = slhdsa_validate_signature(self.get_data_hash(), self.signature, self.PK)
            else:
                valid = XMSS.validate_signature(self.get_data_hash(), self.signature, self.PK)
            if not valid:
                raise ValueError("Invalid signature")

        return True

    def validate_slave(self, state_container: StateContainer) -> bool:
        addr_from_pk = address_from_pk(self.PK)

        master_address = self._get_master_address()
        allowed_access_types = self._get_allowed_access_types()

        if self.master_addr == addr_from_pk:
            logger.warning('Matching master_addr field and address from PK')
            return False

        if addr_from_pk != master_address:
            if (self.addr_from, self.PK) not in state_container.slaves.data:
                logger.warning("Public key and address doesn't match")
                return False

            slave_access_type = state_container.slaves.data[(self.addr_from, self.PK)].access_type
            if slave_access_type not in allowed_access_types:
                logger.warning('Access Type %s', slave_access_type)
                logger.warning('Slave Address doesnt have sufficient permission')
                return False

        return True

    def get_message_hash(self):
        # FIXME: refactor, review that things are not recalculated too often, cache, etc.
        return self.txhash

    def to_json(self):
        # FIXME: Remove once we move completely to protobuf
        return MessageToJson(self._data, sort_keys=True)

    def serialize(self) -> str:
        return self._data.SerializeToString()

    @staticmethod
    def deserialize(data):
        pbdata = qsc_pb2.Transaction()
        pbdata.ParseFromString(bytes(data))
        tx = Transaction(pbdata)
        return tx

    def _apply_state_changes_for_PK(self,
                                    state_container: StateContainer) -> bool:
        addr_from_pk = address_from_pk(self.PK)
        address_state = state_container.addresses_state[addr_from_pk]
        if self.addr_from != addr_from_pk:
            state_container.paginated_tx_hash.insert(address_state, self.txhash)
        address_state.increase_nonce()
        if not is_slhdsa_pk(self.PK):
            state_container.paginated_bitfield.set_ots_key(state_container.addresses_state, addr_from_pk, self.ots_key)

        return True

    def _revert_state_changes_for_PK(self,
                                     state_container: StateContainer) -> bool:
        addr_from_pk = address_from_pk(self.PK)
        address_state = state_container.addresses_state[addr_from_pk]
        if self.addr_from != addr_from_pk:
            state_container.paginated_tx_hash.remove(address_state, self.txhash)
        address_state.decrease_nonce()
        if not is_slhdsa_pk(self.PK):
            state_container.paginated_bitfield.unset_ots_key(state_container.addresses_state, addr_from_pk, self.ots_key)

        return True
