# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Voluntary exit from the validator set.

A registered proposer key signs this transaction and the entry stops being a
proposer and finality signer ``pos.EXIT_DELAY_BLOCKS`` later. The delay lives in
the protocol, not in the transaction, so an operator cannot choose when the set
shrinks and every node derives the same effective height from the same block.

Two consequences are deliberate:

* The key is **not** re-usable. The entry stays committed with its tombstone, so
  rejoining requires a new proposer key. Reusing a key after it has left would
  make the historical proposer set ambiguous and, for legacy keys, invites
  one-time-key reuse.
* Staked funds are untouched. The exit changes consensus membership only;
  unbonding stays on the normal ``Unstake``/``WithdrawStake`` path so the exit
  cannot be used to skip the unbonding delay.
"""
from qsc.core import pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import find_by_address, mark_deregistered
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsclegacy_pb2

DEREGISTER_VALIDATOR_DOMAIN = b'QSC-DEREGISTER-VALIDATOR-V1'


class DeregisterValidatorTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(DeregisterValidatorTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    def get_data_bytes(self):
        # Fee and key only. The exit height is not signable because the sender
        # does not choose it: it is block_number + pos.EXIT_DELAY_BLOCKS at the
        # height the transaction is applied.
        return (DEREGISTER_VALIDATOR_DOMAIN + bytes(self.PK) +
                self.fee.to_bytes(8, 'big'))

    @staticmethod
    def create(public_key, fee: int = 0, master_addr: bytes = None):
        transaction = DeregisterValidatorTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.deregister_validator.SetInParent()
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if not self.PK:
            logger.warning('[DeregisterValidatorTransaction] empty public key')
            return False
        # Registration is free because the key is self-authenticating and the
        # bond comes out of the staked balance; the exit mirrors that so the
        # transaction never depends on spendable balance.
        if self.fee != 0:
            logger.warning('[DeregisterValidatorTransaction] non-zero fee')
            return False
        # The registered validator signs its own exit. A slave can act for the
        # account elsewhere, but consensus membership belongs to the key holder.
        if bytes(self.addr_from) != address_from_pk(self.PK):
            logger.warning('[DeregisterValidatorTransaction] key does not belong to sender')
            return False
        return True

    def _validate_extended(self, state_container):
        if int(state_container.block_number) < pos.DEREGISTRATION_ACTIVATION_HEIGHT:
            logger.warning('[DeregisterValidatorTransaction] exits not activated')
            return False
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        if entry is None:
            logger.warning('[DeregisterValidatorTransaction] address is not registered')
            return False
        if bool(getattr(entry, 'slashed', False)):
            logger.warning('[DeregisterValidatorTransaction] entry is slashed')
            return False
        if int(getattr(entry, 'deregistered_height', 0)) > 0:
            logger.warning('[DeregisterValidatorTransaction] already deregistered')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        effective_height = int(state_container.block_number) + int(pos.EXIT_DELAY_BLOCKS)
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        deposit = 0
        if entry is not None and not bool(getattr(entry, 'deposit_refunded', False)):
            deposit = int(getattr(entry, 'deposit', 0) or 0)
        if not mark_deregistered(state_container.validator_registry, self.addr_from,
                                 effective_height):
            logger.warning('[DeregisterValidatorTransaction] registry rejected the exit')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if deposit:
            # The attester deposit is not stake, so it comes back at the exit
            # rather than through the unbonding path. The amount stays on the
            # entry, flag set, so a reverted exit can take it back.
            address_state.update_balance(state_container, deposit)
            entry.deposit_refunded = True
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        address_state = state_container.addresses_state[self.addr_from]
        if entry is not None:
            entry.deregistered_height = 0
            if bool(getattr(entry, 'deposit_refunded', False)):
                deposit = int(getattr(entry, 'deposit', 0) or 0)
                if deposit:
                    address_state.update_balance(state_container, deposit, subtract=True)
                entry.deposit_refunded = False
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
