# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

STAKE_DOMAIN = b'QSC-STAKE-V1'


class StakeTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(StakeTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def amount(self):
        return self._data.stake.amount

    @property
    def pending_flush(self):
        return self._data.stake.pending_flush

    def get_data_bytes(self, chain_id=None):
        return (STAKE_DOMAIN + self._signing_chain_id(chain_id) + self.master_addr +
                self.amount.to_bytes(8, 'big') + self.fee.to_bytes(8, 'big') +
                int(self.pending_flush).to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        from qsc.crypto.misc import sha256
        return sha256(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, amount: int, fee: int, master_addr: bytes = None, pending_flush: int = 0):
        transaction = StakeTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.stake.amount = int(amount)
        transaction._data.stake.pending_flush = int(pending_flush)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[StakeTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[StakeTransaction] negative fee')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < state_container.current_dev_config.stake_activation_height:
            logger.warning('[StakeTransaction] staking not activated')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.balance < self.amount + self.fee:
            logger.warning('[StakeTransaction] insufficient balance')
            return False
        if self.pending_flush > address_state.pending_reward:
            logger.warning('[StakeTransaction] pending_flush exceeds pending_reward')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_balance(state_container, self.amount + self.fee, subtract=True)
        address_state.update_staked_balance(self.amount)
        if self.pending_flush:
            address_state.update_balance(state_container, self.pending_flush)
            address_state.update_pending_reward(self.pending_flush, subtract=True)
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        if self.pending_flush:
            address_state.update_pending_reward(self.pending_flush)
            address_state.update_balance(state_container, self.pending_flush, subtract=True)
        address_state.update_balance(state_container, self.amount + self.fee)
        address_state.update_staked_balance(self.amount, subtract=True)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
