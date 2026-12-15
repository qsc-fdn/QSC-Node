# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

WITHDRAW_DOMAIN = b'QSC-WITHDRAW-STAKE-V1'


class WithdrawStakeTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(WithdrawStakeTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def amount(self):
        return self._data.withdraw_stake.amount

    def get_data_bytes(self, chain_id=None):
        return (WITHDRAW_DOMAIN + self._signing_chain_id(chain_id) + self.master_addr +
                self.amount.to_bytes(8, 'big') + self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        from qsc.crypto.misc import sha256
        return sha256(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, amount: int, fee: int, master_addr: bytes = None):
        transaction = WithdrawStakeTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.withdraw_stake.amount = int(amount)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[WithdrawStakeTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[WithdrawStakeTransaction] negative fee')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < state_container.current_dev_config.stake_activation_height:
            logger.warning('[WithdrawStakeTransaction] staking not activated')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.unbonding_height > state_container.block_number:
            logger.warning('[WithdrawStakeTransaction] unbonding period has not elapsed')
            return False
        if address_state.unbonding_balance < self.amount + self.fee:
            logger.warning('[WithdrawStakeTransaction] insufficient unbonding balance')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_unbonding_balance(self.amount + self.fee, subtract=True)
        address_state.update_balance(state_container, self.amount)
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_unbonding_balance(self.amount + self.fee)
        address_state.update_balance(state_container, self.amount, subtract=True)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
