# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import pos, timelock
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

CREATE_TIMELOCK_DOMAIN = b'QSC-CREATE-TIMELOCK-V1'


class CreateTimelockTransaction(Transaction):
    """Lock a payment until a height, and optionally until a secret is revealed.

    The coin leaves the sender's balance for an escrow account derived from this
    transaction's hash. No key controls that account, so the only way out is a
    claim by the beneficiary in the release window or a refund by the sender
    after it.
    """

    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(CreateTimelockTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10394)

    @property
    def beneficiary(self):
        return bytes(self._data.create_timelock.beneficiary)

    @property
    def amount(self):
        return int(self._data.create_timelock.amount)

    @property
    def unlock_height(self):
        return int(self._data.create_timelock.unlock_height)

    @property
    def refund_height(self):
        return int(self._data.create_timelock.refund_height)

    @property
    def secret_hash(self):
        return bytes(self._data.create_timelock.secret_hash)

    @property
    def escrow(self):
        height = pos.KECCAK512_ACTIVATION_HEIGHT if self.version >= 2 else None
        return timelock.escrow_address(self.txhash, height=height)

    def get_data_bytes(self, chain_id=None):
        return (CREATE_TIMELOCK_DOMAIN + self._signing_chain_id(chain_id) +
                self.master_addr + self.beneficiary +
                self.amount.to_bytes(8, 'big') +
                self.unlock_height.to_bytes(8, 'big') +
                self.refund_height.to_bytes(8, 'big') +
                self.secret_hash + self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        return self._hash_for_version(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, beneficiary, amount: int, unlock_height: int,
               refund_height: int, secret_hash: bytes = b'', fee: int = 0,
               master_addr: bytes = None):
        transaction = CreateTimelockTransaction()
        if master_addr:
            transaction._data.master_addr = bytes(master_addr)
        transaction._data.public_key = bytes(public_key)
        data = transaction._data.create_timelock
        data.beneficiary = bytes(beneficiary)
        data.amount = int(amount)
        data.unlock_height = int(unlock_height)
        data.refund_height = int(refund_height)
        data.secret_hash = bytes(secret_hash or b'')
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def set_affected_address(self, addresses_set: set):
        super(CreateTimelockTransaction, self).set_affected_address(addresses_set)
        # The escrow account holds the coin, so its state has to be loaded for
        # both the apply and the revert.
        if self.txhash:
            addresses_set.add(self.escrow)

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[CreateTimelockTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[CreateTimelockTransaction] negative fee')
            return False
        if not OptimizedAddressState.address_is_valid(self.beneficiary):
            logger.warning('[CreateTimelockTransaction] invalid beneficiary address')
            return False
        if self.unlock_height <= 0:
            logger.warning('[CreateTimelockTransaction] unlock height must be positive')
            return False
        # The beneficiary must have a window in which the claim is the only
        # possible spend; otherwise the sender could refund before it opens.
        if self.refund_height <= self.unlock_height:
            logger.warning('[CreateTimelockTransaction] refund must follow the unlock')
            return False
        # The digest is length-tagged: 32 bytes is SHA-256, 64 bytes is
        # Keccak-512. A version-1 lock only ever carries the 32-byte form.
        # A version-2 lock may carry either length here, but _validate_custom
        # has no block height, so it cannot apply the SHA-256 activation
        # gate: _validate_extended (the consensus gate, which knows the
        # height) rejects a 32-byte version-2 digest below
        # SHA256_TIMELOCK_ACTIVATION_HEIGHT. Mempool admission that only runs
        # this check may therefore hold a SHA-256 lock that cannot be mined
        # until activation; it can never enter a block early.
        allowed_secret_lens = (32, 64) if self.version >= 2 else (32,)
        if self.secret_hash and len(self.secret_hash) not in allowed_secret_lens:
            logger.warning('[CreateTimelockTransaction] secret hash must be %s bytes',
                           ' or '.join(str(n) for n in allowed_secret_lens))
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < pos.TIMELOCK_ACTIVATION_HEIGHT:
            logger.warning('[CreateTimelockTransaction] timelocks not activated')
            return False
        if (self.version >= 2 and len(self.secret_hash) == 32 and
                state_container.block_number < pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT):
            # Before activation a version-2 lock's secret_hash must be the
            # 64-byte Keccak-512 digest; the 32-byte SHA-256 form (for
            # cross-chain HTLCs) is only valid from the activation height.
            # This is the consensus gate for the length _validate_custom
            # deliberately lets through without a height.
            logger.warning('[CreateTimelockTransaction] SHA-256 secret hash '
                           'not activated until height %d',
                           pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT)
            return False
        if self.unlock_height <= state_container.block_number:
            # A lock that can be released in the block that creates it is just a
            # transfer with extra steps; refusing it keeps the intent explicit.
            logger.warning('[CreateTimelockTransaction] unlock height is not in the future')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.balance < self.amount + self.fee:
            logger.warning('[CreateTimelockTransaction] insufficient balance')
            return False
        locks = state_container.timelock_set
        if len(locks.records) >= timelock.MAX_TIMELOCKS:
            logger.warning('[CreateTimelockTransaction] too many outstanding timelocks')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        escrow_state = state_container.addresses_state[self.escrow]
        address_state.update_balance(state_container, self.amount + self.fee, subtract=True)
        escrow_state.update_balance(state_container, self.amount)
        if not timelock.add(state_container.timelock_set, self.txhash, self.addr_from,
                            self.beneficiary, self.escrow, self.amount,
                            self.unlock_height, self.refund_height, self.secret_hash):
            logger.warning('[CreateTimelockTransaction] failed to record the lock')
            return False
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        escrow_state = state_container.addresses_state[self.escrow]
        if not timelock.remove(state_container.timelock_set, self.txhash):
            logger.warning('[CreateTimelockTransaction] lock is missing on revert')
            return False
        escrow_state.update_balance(state_container, self.amount, subtract=True)
        address_state.update_balance(state_container, self.amount + self.fee)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
