# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import delegation, pos
from qsc.core.validator_registry import registered_stake_floor
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

UNDELEGATE_DOMAIN = b'QSC-UNDELEGATE-V1'


class UndelegateTransaction(Transaction):
    """Withdraw stake delegated to a validator.

    The amount leaves the delegator's staked balance through the same unbonding
    path as a self-unstake (one pending request, ``stake_unbonding_blocks``
    delay), so delegation cannot be used to move stake faster than staking can.
    """

    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(UndelegateTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10346)

    @property
    def validator(self):
        return bytes(self._data.undelegate.validator)

    @property
    def amount(self):
        return self._data.undelegate.amount

    def get_data_bytes(self, chain_id=None):
        return (UNDELEGATE_DOMAIN + self._signing_chain_id(chain_id) + self.master_addr +
                self.validator + self.amount.to_bytes(8, 'big') +
                self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        return self._hash_for_version(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, validator, amount: int, fee: int, master_addr: bytes = None):
        transaction = UndelegateTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.undelegate.validator = bytes(validator)
        transaction._data.undelegate.amount = int(amount)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[UndelegateTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[UndelegateTransaction] negative fee')
            return False
        if not self.validator:
            logger.warning('[UndelegateTransaction] empty validator address')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < pos.DELEGATION_ACTIVATION_HEIGHT:
            logger.warning('[UndelegateTransaction] delegation not activated')
            return False
        book = state_container.delegation_book
        delegated = delegation.amount_of(book, self.addr_from, self.validator)
        if delegated < self.amount:
            logger.warning('[UndelegateTransaction] insufficient delegated stake')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.staked_balance < self.amount:
            logger.warning('[UndelegateTransaction] insufficient staked balance')
            return False
        if address_state.unbonding_balance != 0:
            # One unbonding request at a time, exactly as for a self-unstake:
            # the maturity height is a single field per account.
            logger.warning('[UndelegateTransaction] an unbonding request is already pending')
            return False
        if address_state.balance < self.fee:
            logger.warning('[UndelegateTransaction] insufficient balance for fee')
            return False
        floor = registered_stake_floor(state_container, self.addr_from,
                                       int(state_container.block_number))
        if floor and address_state.staked_balance - self.amount < floor:
            logger.warning('[UndelegateTransaction] deregister the validator key '
                           'before undelegating below the required stake')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        self._save_unbonding_height(state_container)
        if not delegation.subtract(state_container.delegation_book, self.addr_from,
                                   self.validator, self.amount):
            logger.warning('[UndelegateTransaction] failed to remove the delegation')
            return False
        address_state.update_balance(state_container, self.fee, subtract=True)
        address_state.update_staked_balance(self.amount, subtract=True)
        address_state.update_unbonding_balance(self.amount)
        address_state.set_unbonding_height(
            state_container.block_number +
            int(state_container.current_dev_config.stake_unbonding_blocks))
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        previous_height = self._prior_unbonding_height(state_container)
        address_state.set_unbonding_height(int(previous_height) if previous_height is not None else 0)
        address_state.update_unbonding_balance(self.amount, subtract=True)
        address_state.update_staked_balance(self.amount)
        address_state.update_balance(state_container, self.fee)
        if not delegation.add(state_container.delegation_book, self.addr_from,
                              self.validator, self.amount):
            logger.warning('[UndelegateTransaction] cannot revert the delegation removal')
            return False
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
