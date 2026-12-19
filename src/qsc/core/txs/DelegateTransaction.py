# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import delegation, pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import entry_is_active, find_by_address
from qsc.generated import qsclegacy_pb2

DELEGATE_DOMAIN = b'QSC-DELEGATE-V1'


class DelegateTransaction(Transaction):
    """Delegate spendable balance to a registered validator's weight.

    The coin stays staked on the delegator's account; only the attribution is
    recorded in the delegation book. That keeps the supply invariant and the
    slashing rules unchanged, while making the validator's consensus weight and
    reward share depend on the stake backing it.
    """

    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(DelegateTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10346)

    @property
    def validator(self):
        return bytes(self._data.delegate.validator)

    @property
    def amount(self):
        return self._data.delegate.amount

    def get_data_bytes(self, chain_id=None):
        return (DELEGATE_DOMAIN + self._signing_chain_id(chain_id) + self.master_addr +
                self.validator + self.amount.to_bytes(8, 'big') +
                self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        return self._hash_for_version(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, validator, amount: int, fee: int, master_addr: bytes = None):
        transaction = DelegateTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.delegate.validator = bytes(validator)
        transaction._data.delegate.amount = int(amount)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[DelegateTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[DelegateTransaction] negative fee')
            return False
        if len(self.validator) != len(bytes(self.addr_from)) or not self.validator:
            logger.warning('[DelegateTransaction] malformed validator address')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < pos.DELEGATION_ACTIVATION_HEIGHT:
            logger.warning('[DelegateTransaction] delegation not activated')
            return False
        if (int(state_container.block_number) >= int(pos.MIN_DELEGATION_ACTIVATION_HEIGHT)
                and self.amount < int(pos.min_delegation_at(state_container.block_number))):
            # The book holds 1,024 entries for the whole chain, and each entry
            # can become a coinbase recipient. A floor makes a book full of
            # dust cost real coin instead of one unit per slot.
            logger.warning('[DelegateTransaction] amount is below the minimum delegation')
            return False
        if self.validator == bytes(self.addr_from):
            # Delegating to yourself is just staking, and counting it twice
            # would inflate the validator's weight for free.
            logger.warning('[DelegateTransaction] cannot delegate to self')
            return False
        entry = find_by_address(state_container.validator_registry, self.validator)
        if entry is None:
            logger.warning('[DelegateTransaction] validator is not registered')
            return False
        if not entry_is_active(entry, state_container.block_number):
            logger.warning('[DelegateTransaction] validator is not active')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.balance < self.amount + self.fee:
            logger.warning('[DelegateTransaction] insufficient balance')
            return False
        book = state_container.delegation_book
        if delegation.amount_of(book, self.addr_from, self.validator) == 0 and \
                len(book.entries) >= delegation.MAX_DELEGATIONS:
            logger.warning('[DelegateTransaction] delegation book is full')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_balance(state_container, self.amount + self.fee, subtract=True)
        address_state.update_staked_balance(self.amount)
        if not delegation.add(state_container.delegation_book, self.addr_from,
                              self.validator, self.amount):
            logger.warning('[DelegateTransaction] failed to record the delegation')
            return False
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        if not delegation.subtract(state_container.delegation_book, self.addr_from,
                                   self.validator, self.amount):
            logger.warning('[DelegateTransaction] cannot revert a missing delegation')
            return False
        address_state.update_staked_balance(self.amount, subtract=True)
        address_state.update_balance(state_container, self.amount + self.fee)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
