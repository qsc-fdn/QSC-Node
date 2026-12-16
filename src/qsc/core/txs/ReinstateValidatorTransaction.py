# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Reinstatement of a slashed validator key.

A slashed validator may ask to rejoin after the protocol cooldown. The
validator key signs the request. The transaction clears the slashed flag and
keeps the registry entry, but it restores no coin or delegation: the stake was
burned by the slash, so the validator must bond stake again before it holds
any consensus weight.

The first slash at or above ``pos.REINSTATEMENT_ACTIVATION_HEIGHT`` records
the block height on the registry entry. Reinstatement waits
``pos.SLASH_REINSTATEMENT_DELAY_BLOCKS`` from that height. Keys slashed before
the activation height have no stored slash height and may rejoin from the
activation height on. The reinstatement height becomes the cutoff below which
old slash evidence cannot slash the same key again.
"""
from qsc.core import pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import find_by_address, mark_reinstated
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsclegacy_pb2

REINSTATE_VALIDATOR_DOMAIN = b'QSC-REINSTATE-VALIDATOR-V1'


class ReinstateValidatorTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(ReinstateValidatorTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def prior_slashed_height(self) -> int:
        return int(self._data.reinstate_validator.prior_slashed_height)

    def get_data_bytes(self):
        return (REINSTATE_VALIDATOR_DOMAIN + bytes(self.PK) +
                int(self.prior_slashed_height).to_bytes(8, 'big') +
                self.fee.to_bytes(8, 'big'))

    @staticmethod
    def create(public_key, prior_slashed_height: int = 0, fee: int = 0,
               master_addr: bytes = None):
        transaction = ReinstateValidatorTransaction()
        if master_addr:
            transaction._data.master_addr = bytes(master_addr)
        transaction._data.public_key = bytes(public_key)
        transaction._data.reinstate_validator.prior_slashed_height = int(prior_slashed_height)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if not self.PK:
            logger.warning('[ReinstateValidatorTransaction] empty public key')
            return False
        if self.prior_slashed_height < 0:
            logger.warning('[ReinstateValidatorTransaction] negative slashed height')
            return False
        if self.fee != 0:
            logger.warning('[ReinstateValidatorTransaction] non-zero fee')
            return False
        if bytes(self.addr_from) != address_from_pk(self.PK):
            logger.warning('[ReinstateValidatorTransaction] key does not belong to sender')
            return False
        return True

    def _validate_extended(self, state_container):
        if int(state_container.block_number) < int(pos.REINSTATEMENT_ACTIVATION_HEIGHT):
            logger.warning('[ReinstateValidatorTransaction] reinstatement not activated')
            return False
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        if entry is None:
            logger.warning('[ReinstateValidatorTransaction] address is not registered')
            return False
        if not bool(getattr(entry, 'slashed', False)):
            logger.warning('[ReinstateValidatorTransaction] entry is not slashed')
            return False
        if bytes(entry.public_key) != bytes(self.PK):
            logger.warning('[ReinstateValidatorTransaction] key does not match registry entry')
            return False
        slashed_height = int(getattr(entry, 'slashed_height', 0) or 0)
        if self.prior_slashed_height != slashed_height:
            logger.warning('[ReinstateValidatorTransaction] stale slashed height')
            return False
        # Slashes before the activation height stored no height. They are old
        # enough to rejoin from the activation height on.
        if slashed_height > 0:
            earliest = slashed_height + int(pos.SLASH_REINSTATEMENT_DELAY_BLOCKS)
            if int(state_container.block_number) < earliest:
                logger.warning('[ReinstateValidatorTransaction] cooldown has not ended')
                return False
        return True

    def apply(self, state, state_container) -> bool:
        if not mark_reinstated(state_container.validator_registry, self.addr_from,
                               state_container.block_number):
            logger.warning('[ReinstateValidatorTransaction] registry rejected reinstatement')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        if entry is not None:
            entry.slashed = True
            entry.slashed_height = int(self.prior_slashed_height)
        address_state = state_container.addresses_state[self.addr_from]
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
