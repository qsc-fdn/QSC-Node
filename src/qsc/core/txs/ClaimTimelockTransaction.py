# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import pos, timelock
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

CLAIM_TIMELOCK_DOMAIN = b'QSC-CLAIM-TIMELOCK-V1'


class ClaimTimelockTransaction(Transaction):
    """Beneficiary releases a lock at or after its unlock height.

    The claim is signed by the beneficiary, so a third party cannot force the
    settlement earlier or later than the beneficiary wants; the height rule
    bounds when it is possible at all.
    """

    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(ClaimTimelockTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10362)

    @property
    def timelock_id(self):
        return bytes(self._data.claim_timelock.timelock)

    @property
    def secret(self):
        return bytes(self._data.claim_timelock.secret)

    @property
    def record(self):
        return self._data.claim_timelock.record

    def get_data_bytes(self, chain_id=None):
        return (CLAIM_TIMELOCK_DOMAIN + self._signing_chain_id(chain_id) +
                self.master_addr + self.timelock_id + self.secret +
                bytes(self.record.SerializeToString(deterministic=True)) +
                self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        return self._hash_for_version(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, timelock_id, record, secret: bytes = b'', fee: int = 0,
               master_addr: bytes = None):
        transaction = ClaimTimelockTransaction()
        if master_addr:
            transaction._data.master_addr = bytes(master_addr)
        transaction._data.public_key = bytes(public_key)
        transaction._data.claim_timelock.timelock = bytes(timelock_id)
        transaction._data.claim_timelock.secret = bytes(secret or b'')
        transaction._data.claim_timelock.record.CopyFrom(record)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def set_affected_address(self, addresses_set: set):
        super(ClaimTimelockTransaction, self).set_affected_address(addresses_set)
        # The escrow balance is moved to the beneficiary, so it must be loaded.
        if self.record.escrow:
            addresses_set.add(bytes(self.record.escrow))

    def _validate_custom(self):
        if not self.validate_size():
            return False
        expected_lock_len = 64 if self.version >= 2 else 32
        if len(self.timelock_id) != expected_lock_len:
            logger.warning('[ClaimTimelockTransaction] malformed lock id')
            return False
        if self.fee < 0:
            logger.warning('[ClaimTimelockTransaction] negative fee')
            return False
        if bytes(self.record.timelock) != self.timelock_id or int(self.record.amount) <= 0:
            logger.warning('[ClaimTimelockTransaction] carried record is incomplete')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < pos.TIMELOCK_ACTIVATION_HEIGHT:
            logger.warning('[ClaimTimelockTransaction] timelocks not activated')
            return False
        record = timelock.find(state_container.timelock_set, self.timelock_id)
        if record is None:
            logger.warning('[ClaimTimelockTransaction] lock does not exist')
            return False
        if record.SerializeToString(deterministic=True) != \
                self.record.SerializeToString(deterministic=True):
            # The claim must state the lock it is settling, so a revert can put
            # back exactly what it removed.
            logger.warning('[ClaimTimelockTransaction] carried record does not match the lock')
            return False
        if bytes(self.addr_from) != bytes(record.beneficiary):
            logger.warning('[ClaimTimelockTransaction] only the beneficiary may claim')
            return False
        if state_container.block_number < int(record.unlock_height):
            logger.warning('[ClaimTimelockTransaction] lock is not unlocked yet')
            return False
        if state_container.block_number >= int(record.refund_height):
            # The sender's refund window has opened; the claim is no longer the
            # only possible spend, so it is refused rather than raced.
            logger.warning('[ClaimTimelockTransaction] the refund window has opened')
            return False
        if record.secret_hash:
            # Verify by the record's digest length, not the claim's version:
            # 32 bytes is SHA-256, 64 bytes is Keccak-512. A 32-byte digest
            # in a version-2 claim is only accepted from
            # SHA256_TIMELOCK_ACTIVATION_HEIGHT -- below it such a lock could
            # not have been created (a version-2 create required 64 bytes),
            # and old nodes compute the Keccak-512 digest here and reject, so
            # accepting it would fork. A version-1 claim keeps the pre-fork
            # rule and may always claim a 32-byte (SHA-256) lock. A digest of
            # any other length never verifies.
            digest = bytes(record.secret_hash)
            if (len(digest) == 32 and self.version >= 2 and
                    state_container.block_number < pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT):
                logger.warning('[ClaimTimelockTransaction] SHA-256 secret hash '
                               'not activated until height %d',
                               pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT)
                return False
            if not timelock.verify_secret(self.secret, digest):
                logger.warning('[ClaimTimelockTransaction] wrong or missing secret')
                return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.balance < self.fee:
            logger.warning('[ClaimTimelockTransaction] insufficient balance for fee')
            return False
        escrow_state = state_container.addresses_state[bytes(record.escrow)]
        if int(state_container.block_number) >= int(pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT):
            if escrow_state.balance < int(record.amount):
                # The escrow account has no key, so this can only be a state bug or a
                # corrupted set; either way the claim must not proceed on a guess.
                logger.warning('[ClaimTimelockTransaction] escrow balance is below the lock')
                return False
        elif escrow_state.balance != int(record.amount):
            # Before the follow-up height the escrow must hold the exact lock.
            logger.warning('[ClaimTimelockTransaction] escrow balance does not match the lock')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        record = self.record
        address_state = state_container.addresses_state[self.addr_from]
        escrow_state = state_container.addresses_state[bytes(record.escrow)]
        # From the follow-up height settlement sweeps the whole escrow account,
        # so any overpayment above record.amount leaves with the beneficiary
        # instead of staying locked forever. Before that height only the lock
        # amount moves, matching the earlier build.
        if int(getattr(state_container, 'block_number', 0) or 0) >= int(
                pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT):
            settled = int(escrow_state.balance)
        else:
            settled = int(record.amount)
        address_state.update_balance(state_container, self.fee, subtract=True)
        escrow_state.update_balance(state_container, settled, subtract=True)
        address_state.update_balance(state_container, settled)
        saved = getattr(state_container, 'timelock_settled_amounts', None)
        if not isinstance(saved, dict):
            saved = {}
            state_container.timelock_settled_amounts = saved
        saved[bytes(self.txhash)] = settled
        if not timelock.remove(state_container.timelock_set, self.timelock_id):
            logger.warning('[ClaimTimelockTransaction] failed to settle the lock')
            return False
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        record = self.record
        address_state = state_container.addresses_state[self.addr_from]
        escrow_state = state_container.addresses_state[bytes(record.escrow)]
        if int(getattr(state_container, 'block_number', 0) or 0) >= int(
                pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT):
            saved = getattr(state_container, 'timelock_settled_amounts', None)
            settled = saved.get(bytes(self.txhash)) if isinstance(saved, dict) else None
            if settled is None:
                settled = timelock.read_settled_amount(state, self.txhash)
            if settled is not None and int(settled) < int(record.amount):
                settled = None
            if settled is None:
                settled = int(record.amount)
                chain_manager = getattr(state_container, 'chain_manager', None)
                parent_hash = bytes(getattr(state_container, 'parent_headerhash', b'') or b'')
                if chain_manager is not None and parent_hash:
                    try:
                        parent_state = chain_manager.committed_account_at_parent(
                            parent_hash, bytes(record.escrow))
                        if parent_state is not None and int(parent_state.balance) >= int(record.amount):
                            settled = int(parent_state.balance)
                    except Exception:
                        pass
        else:
            settled = int(record.amount)
        timelock.remove_settled_amount(
            state, self.txhash, getattr(state_container, 'batch', None))
        address_state.update_balance(state_container, settled, subtract=True)
        escrow_state.update_balance(state_container, settled)
        address_state.update_balance(state_container, self.fee)
        if not timelock.restore(state_container.timelock_set, record):
            logger.warning('[ClaimTimelockTransaction] failed to restore the lock')
            return False
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
