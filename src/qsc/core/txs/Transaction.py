# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

from abc import ABCMeta, abstractmethod
from math import log, floor

from google.protobuf.json_format import MessageToJson, Parse
from qsc.crypto.qrllib_compat import bin2hstr
from qsc.crypto.misc import address_from_pk
from qsc.crypto.slhdsa import (SCHEMES, is_slhdsa_pk, resolve_scheme,
                               scheme_active, scheme_from_id,
                               scheme_from_public_key, scheme_id,
                               validate_signature as slhdsa_validate_signature)

from qsc.core import chainid, config, key_rotation
from qsc.core.State import State
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.StateContainer import StateContainer
from qsc.core.misc import logger
from qsc.core.txs import build_tx as main_build_tx
from qsc.crypto.misc import sha256, hash_for_version
from qsc.generated import qsc_pb2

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
    'register_validator': 15,
    'policy_update': 16,
    'deregister_validator': 17,
    'delegate': 18,
    'undelegate': 19,
    'penalize_liveness': 20,
    'create_timelock': 21,
    'claim_timelock': 22,
    'refund_timelock': 23,
    'reinstate_validator': 24,
}


TX_SIGNING_DOMAIN = b'QSC-TX-V2'

# The chain started before every transaction payload had its final shape: the
# registration bytes gained the attester flag, the claimed IP and the voucher
# after the first blocks were mined. Blocks below this height are checked
# against those older payload forms too (see ``_legacy_payload_hashes``), so a
# node can still replay the chain from block 1. New transactions always carry
# the current form, and the old forms are not accepted at or above this height.
LEGACY_PAYLOAD_FORK_HEIGHT = 1200

# Envelope version every transaction this node builds carries. It is committed
# by the signature and the transaction hash, so a future envelope is a new
# version number rather than another activation-height gate.
TX_VERSION = 1
# Keccak-512 (64-byte) envelope introduced at the hash migration fork.
TX_VERSION_KECCAK512 = 2


def tx_version_at(height) -> int:
    """Transaction envelope version that applies at ``height``."""
    from qsc.core import pos
    if height is not None and int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT):
        return TX_VERSION_KECCAK512
    return TX_VERSION


def scheme_tag_activation_height() -> int:
    """Height from which a transaction must name its signature scheme.

    Read lazily because pos imports the address helpers, which reach Block and
    so this module; importing it at module scope here is a cycle.
    """
    from qsc.core import pos
    return pos.SCHEME_TAG_ACTIVATION_HEIGHT


class Transaction(object, metaclass=ABCMeta):
    """
    Abstract Base class to be derived by all other transactions
    """

    def __init__(self, protobuf_transaction=None):
        self._data = protobuf_transaction  # This object cointains persistable data
        if protobuf_transaction is None:
            self._data = qsc_pb2.Transaction()
            # A locally built transaction is always the current envelope. A
            # parsed one keeps whatever version arrived, so validation rejects an
            # old envelope instead of silently upgrading it.
            self._data.version = TX_VERSION
        self._data_hash_key = None
        self._data_hash_value = None
        self._txhash_key = None
        self._txhash_value = None
        self._signable_key = None
        self._signable_value = None
        # Human-readable reason for the most recent validation failure, set by
        # _validation_fail(). Admission paths (PushTransaction) surface it so a
        # rejected sender learns why instead of a generic label. It is local
        # diagnostics only: never serialized, never part of block validity.
        self.validation_error = None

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

    # Largest legacy signature the per-type limits were sized for (height 30).
    LEGACY_MAX_SIGNATURE_SIZE = 3140
    # Legacy public key descriptor size the per-type limits were sized for.
    LEGACY_MAX_PUBLIC_KEY_SIZE = 67
    # Headroom over the legacy 20/2 signature (4,966 bytes).
    LEGACY_MT_MAX_SIGNATURE_SIZE = 8192

    def _max_size_limit(self, base_limit: int) -> int:
        """Per-type size limit, widened for the larger modern signature schemes."""
        pk = self.PK
        scheme = scheme_from_public_key(pk)
        if scheme is not None:
            module = SCHEMES[scheme]
            pk_growth = max(0, len(pk) - self.LEGACY_MAX_PUBLIC_KEY_SIZE)
            return (base_limit - self.LEGACY_MAX_SIGNATURE_SIZE
                    + module.SIGNATURE_SIZE + pk_growth)
        if pk and len(pk) == 67 and (pk[0] >> 4) == 1:  # legacy descriptor
            return base_limit - self.LEGACY_MAX_SIGNATURE_SIZE + self.LEGACY_MT_MAX_SIGNATURE_SIZE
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
        # The signature starts with the OTS index: 4 bytes for legacy keys and
        # 3 for 20/2 keys. Read the width from the key descriptor, not
        # from the address, so the rule works for any address format.
        index_bytes = 3 if len(self.PK) == 67 and (self.PK[0] >> 4) == 1 else 4
        return self.get_ots_from_signature(self.signature, index_bytes)

    @staticmethod
    def get_ots_from_signature(signature, index_bytes=4):
        try:
            return int(bin2hstr(signature[0:index_bytes]), 16)
        except ValueError:
            raise ValueError('OTS Key Index: the first {} bytes of the signature are '
                             'invalid'.format(index_bytes))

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

    @property
    def version(self) -> int:
        return int(self._data.version)

    @property
    def signature_scheme(self) -> int:
        """Scheme id the sender named, or 0 for an unnamed (legacy) signature."""
        return int(self._data.signature_scheme)

    @signature_scheme.setter
    def signature_scheme(self, value: int):
        self._data.signature_scheme = int(value)

    def _scheme_tag(self) -> bytes:
        """The scheme id as signed bytes, or b'' when the transaction names none.

        Binding the id makes the declaration part of what is signed, so a
        signature cannot be lifted out of a tagged transaction and re-read
        under another scheme by flipping the field.
        """
        scheme = self.signature_scheme
        return scheme.to_bytes(4, byteorder='big') if scheme else b''

    def _scheme_gate_height(self, height=None) -> int:
        if height is not None:
            return int(height)
        return chainid.next_block_height()

    def _apply_scheme_gate(self, height=None):
        """Enforce the naming rule that starts at the scheme-tag height.

        Below it a tag is rejected so the encoding is unique: every transaction
        a pre-activation node can build is still untagged, and an untagged
        transaction is the only form such a node accepts. From it a tag is
        required and must agree with the public key.
        """
        scheme = self.signature_scheme
        activation_height = scheme_tag_activation_height()
        if self._scheme_gate_height(height) < activation_height:
            if scheme:
                raise ValueError("Signature scheme tag before activation height")
            return None
        if not scheme:
            raise ValueError("Transaction must name a signature scheme from height %d"
                             % activation_height)
        declared = scheme_from_id(scheme)
        if declared is None:
            raise ValueError("Unknown signature scheme: %d" % scheme)
        if declared != scheme_from_public_key(self.PK):
            raise ValueError("Signature scheme does not match public key")
        return declared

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

    def _hash_for_version(self, data: bytes) -> bytes:
        return hash_for_version(bytes(data), self.version, TX_VERSION_KECCAK512)

    def _payload_hash(self, chain_id=None) -> bytes:
        """Payload hash under a given signing chain ID.

        Only the staking transactions bind the chain discriminator into their
        payload; every other payload is chain-independent.
        """
        return self.get_data_hash()

    def _legacy_payload_hashes(self) -> tuple:
        """Payload digests of the forms older blocks signed, if any."""
        return ()

    def _txhash_for_payload(self, payload_hash: bytes) -> bytes:
        """Transaction hash over one payload digest, current envelope form."""
        key = (payload_hash, bytes(self.signature), bytes(self.PK),
               self.nonce.to_bytes(8, byteorder='big', signed=False),
               self._scheme_tag(), self._version_tag())
        return self._hash_for_version(b''.join(key))

    def _signable_hash_for_payload(self, payload_hash: bytes, chain_id) -> bytes:
        """Signature digest over one payload digest, current envelope form."""
        tx_type = CODEMAP.get(self.type or '', 0)
        return self._hash_for_version(
            TX_SIGNING_DOMAIN + bytes(chain_id) + bytes([tx_type]) +
            self._version_tag() +
            self.nonce.to_bytes(8, byteorder='big', signed=False) +
            payload_hash + self._scheme_tag())

    def _version_tag(self) -> bytes:
        """The envelope version as hashed bytes, or b'' for an unversioned one."""
        version = self.version
        return version.to_bytes(4, byteorder='big', signed=False) if version else b''

    def generate_txhash(self, chain_id=None):
        # An unnamed scheme and an unversioned envelope contribute no bytes, so a
        # transaction built before either existed hashes exactly as it always
        # has. Otherwise the domain form is used even with the legacy switch off:
        # the version and the scheme id have to be committed, and a local switch
        # must not be able to decide that for the network.
        tag = self._scheme_tag()
        version = self._version_tag()
        if tag or version or getattr(config.user, 'tx_signing_domain_enabled', True):
            nonce = self.nonce.to_bytes(8, byteorder='big', signed=False)
            key = (self._payload_hash(chain_id), bytes(self.signature), bytes(self.PK),
                   nonce, tag, version)
            if key != self._txhash_key:
                self._txhash_key = key
                self._txhash_value = self._hash_for_version(b''.join(key))
            return self._txhash_value
        key = (self._payload_hash(chain_id), bytes(self.signature), bytes(self.PK), tag)
        if key != self._txhash_key:
            self._txhash_key = key
            self._txhash_value = self._hash_for_version(b''.join(key))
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
        cache_key = (data, self.version)
        if cache_key != self._data_hash_key:
            self._data_hash_key = cache_key
            self._data_hash_value = self._hash_for_version(data)
        return self._data_hash_value

    def _signing_chain_id(self, chain_id=None) -> bytes:
        if chain_id is not None:
            return bytes(chain_id)
        return chainid.signing_chain_id(chainid.next_block_height())

    def get_signable_bytes(self, chain_id=None) -> bytes:
        """Bytes covered by the transaction signature.

        Chain ID, transaction type and nonce are outside the historical
        get_data_bytes() payload, so bind them here. This prevents signature
        replay across networks/transaction types and nonce mutation. The chain
        ID is derived from the genesis block (see qsc.core.chainid).
        """
        # Commit the payload hash rather than rebuilding the variable-size
        # payload on every verification. get_data_hash() is cached per object.
        chain_id = self._signing_chain_id(chain_id)
        payload_hash = self._payload_hash(chain_id)
        tx_type = CODEMAP.get(self.type or '', 0)
        # Each part before the variable-width tags is fixed width, so appending
        # the 4-byte version and scheme id cannot collide with a payload that
        # merely ends in the same bytes.
        return (TX_SIGNING_DOMAIN + chain_id + bytes([tx_type]) + self._version_tag() +
                self.nonce.to_bytes(8, byteorder='big', signed=False) + payload_hash +
                self._scheme_tag())

    def get_signable_hash(self, chain_id=None) -> bytes:
        if (not self._scheme_tag() and not self._version_tag() and
                not getattr(config.user, 'tx_signing_domain_enabled', True)):
            return self._payload_hash(chain_id)
        data = self.get_signable_bytes(chain_id)
        cache_key = (data, self.version)
        if cache_key != self._signable_key:
            self._signable_key = cache_key
            self._signable_value = self._hash_for_version(data)
        return self._signable_value

    def sign(self, object_with_sign_method, height=None, chain_id=None):
        # Signing happens off-chain. Wallets pass the node's next block height so
        # the envelope version, scheme tag and chain ID all match where the
        # transaction will land. Without a height, use the local chain height.
        signing_height = (int(height) if height is not None
                          else chainid.next_block_height())
        scheme = getattr(object_with_sign_method, 'scheme', None)
        if scheme is None:
            scheme = scheme_from_public_key(self.PK)
        if scheme is None:
            raise ValueError("Unsupported public key for signing")
        self.signature_scheme = (scheme_id(scheme) if
                                 signing_height >= scheme_tag_activation_height()
                                 else 0)
        self._data.version = tx_version_at(signing_height)
        self._txhash_key = None
        self._txhash_value = None
        self._signable_key = None
        self._signable_value = None
        signing_chain_id = (bytes(chain_id) if chain_id is not None
                            else chainid.signing_chain_id(signing_height))
        self._data.signature = object_with_sign_method.sign(
            self.get_signable_hash(signing_chain_id))
        self.update_txhash()

    def set_affected_address(self, addresses_set: set):
        addresses_set.add(self.addr_from)
        addresses_set.add(address_from_pk(self.PK))

    def _validation_fail(self, reason: str) -> bool:
        """Record why validation failed and return False for the caller.

        The reason is safe to return to the transaction's sender: it describes
        their own transaction against public chain state, nothing internal.
        """
        self.validation_error = reason
        logger.warning('[%s] %s', type(self).__name__, reason)
        return False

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

    def validate(self, verify_signature=True, height=None) -> bool:
        """
        This method calls validate_or_raise, logs any failure and returns True or False accordingly
        The main purpose is to avoid exceptions and accommodate legacy code
        :param height: block height the signature is evaluated for (defaults to the next block)
        :return: True is the transaction is valid
        :rtype: bool
        """
        try:
            self.validate_or_raise(verify_signature, height)
        except ValueError as e:
            self.validation_error = str(e)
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

        if not self.validate(True, state_container.block_number):  # It also calls _validate_custom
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
            #
            # The tree budget is a property of the signing key, so it is read
            # from the public key's descriptor, never from the address bytes.
            # The two agree for legacy keys (the address is derived from the
            # key), and this keeps the rule correct for any future address
            # format that does not encode the scheme.
            profile = key_rotation.profile_from_public_key(self.PK)
            reserved_from = profile.num_signatures - config.RESERVED_OTS_KEYS
            if self.ots_key >= reserved_from and not self._is_final_sweep(state_container):
                logger.warning('reserved OTS key used by a non-sweeping transaction: invalid tx %s',
                               bin2hstr(self.txhash))
                logger.warning('subtype: %s', self.type)
                return False

        if not self._scheme_allowed(state_container):
            return False

        return True

    def _scheme_allowed(self, state_container: StateContainer) -> bool:
        """False when the transaction's scheme is disabled at this height (§5).

        Checked here rather than in ``validate_or_raise`` because the lookup needs
        the block height and the parent-root record, which only ``validate_all``
        has. Historical blocks keep validating forever: the value is read at the
        height being validated.
        """
        scheme = scheme_from_public_key(self.PK)
        if scheme is None:
            return True
        height = getattr(state_container, 'block_number', None)
        # A scheme shipped ahead of its activation height is not usable yet, even
        # though this binary can verify it.
        if not scheme_active(scheme, height):
            logger.warning('signature scheme %s is not active at height %s',
                           scheme, height)
            logger.warning('invalid tx %s', bin2hstr(self.txhash))
            return False
        record = getattr(state_container, 'policy_record', None)
        if record is None:
            return True
        from qsc.core import policy
        if policy.is_scheme_disabled(record, scheme, state_container.block_number):
            logger.warning('signature scheme %s is disabled at height %s',
                           scheme, state_container.block_number)
            logger.warning('invalid tx %s', bin2hstr(self.txhash))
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
    def validate_or_raise(self, verify_signature=True, height=None) -> bool:
        """
        This method will validate a transaction and raise exception if problems are found
        :param height: block height the signature is evaluated for; below the
                       chain-ID fork height the legacy chain ID is still accepted
        :return: True if the exception is valid, exceptions otherwise
        :rtype: bool
        """
        expected_version = (tx_version_at(height) if height is not None
                            else None)
        if expected_version is not None:
            if self.version != expected_version:
                raise ValueError("Unsupported transaction version: %d" % self.version)
        elif self.version not in (TX_VERSION, TX_VERSION_KECCAK512):
            raise ValueError("Unsupported transaction version: %d" % self.version)

        if not self._validate_custom():
            raise ValueError(self.validation_error or "Custom validation failed")

        self._coinbase_filter()

        if verify_signature:
            declared_scheme = self._apply_scheme_gate(height)

            chain_ids = chainid.verification_chain_ids(height)
            expected_hashes = {self.generate_txhash(chain_id) for chain_id in chain_ids}
            # A block from before the payload fork may hold a transaction whose
            # payload was signed in an older shape. Its hash and its signature
            # must agree on the same shape, and only below the fork height.
            candidates = []
            if self.txhash in expected_hashes:
                candidates = [(chain_id, None) for chain_id in chain_ids]
            elif height is not None and int(height) < LEGACY_PAYLOAD_FORK_HEIGHT:
                for chain_id in chain_ids:
                    for payload_hash in self._legacy_payload_hashes():
                        if self.txhash == self._txhash_for_payload(payload_hash):
                            candidates.append((chain_id, payload_hash))
            if not candidates:
                logger.warning('Invalid Transaction hash')
                logger.warning('Expected Transaction hash %s',
                               bin2hstr(self.generate_txhash(chain_ids[0])))
                logger.warning('Found Transaction hash %s', bin2hstr(self.txhash))
                raise ValueError("Invalid Transaction Hash")

            for chain_id, payload_hash in candidates:
                if payload_hash is None:
                    signable_hash = self.get_signable_hash(chain_id)
                else:
                    signable_hash = self._signable_hash_for_payload(payload_hash, chain_id)
                if not is_slhdsa_pk(self.PK):
                    valid = False
                elif resolve_scheme(self.PK, self.signature_scheme) is None:
                    # An unknown id, or one the key does not belong to, is not
                    # a signature we can check: refusing is the only safe answer.
                    valid = False
                else:
                    valid = slhdsa_validate_signature(signable_hash, self.signature,
                                                      self.PK, scheme=declared_scheme)
                if valid:
                    return True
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

    def _save_unbonding_height(self, state_container) -> None:
        saved = getattr(state_container, 'prior_unbonding_heights', None)
        if not isinstance(saved, dict):
            saved = {}
            state_container.prior_unbonding_heights = saved
        try:
            previous = int(getattr(
                state_container.addresses_state[self.addr_from], 'unbonding_height', 0))
        except (TypeError, ValueError):
            previous = 0
        saved[bytes(self.txhash)] = previous

    def _prior_unbonding_height(self, state_container):
        saved = getattr(state_container, 'prior_unbonding_heights', None)
        if isinstance(saved, dict) and bytes(self.txhash) in saved:
            return int(saved[bytes(self.txhash)])
        legacy = getattr(state_container, 'withdraw_prior_unbonding_height', None)
        if isinstance(legacy, dict) and bytes(self.addr_from) in legacy:
            return int(legacy[bytes(self.addr_from)])
        chain_manager = getattr(state_container, 'chain_manager', None)
        parent_hash = bytes(getattr(state_container, 'parent_headerhash', b'') or b'')
        if chain_manager is not None and parent_hash:
            try:
                parent_state = chain_manager.committed_account_at_parent(
                    parent_hash, self.addr_from)
                if parent_state is not None:
                    return int(parent_state.unbonding_height)
            except Exception:
                pass
        return None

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
