# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import delegation
from qsc.core.validator_registry import registered_stake_floor
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2

UNSTAKE_DOMAIN = b'QSC-UNSTAKE-V1'


class UnstakeTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(UnstakeTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def amount(self):
        return self._data.unstake.amount

    def get_data_bytes(self, chain_id=None):
        return (UNSTAKE_DOMAIN + self._signing_chain_id(chain_id) + self.master_addr +
                self.amount.to_bytes(8, 'big') + self.fee.to_bytes(8, 'big'))

    def _payload_hash(self, chain_id=None):
        return self._hash_for_version(self.get_data_bytes(chain_id))

    @staticmethod
    def create(public_key, amount: int, fee: int, master_addr: bytes = None):
        transaction = UnstakeTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.unstake.amount = int(amount)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.amount <= 0:
            logger.warning('[UnstakeTransaction] amount must be positive')
            return False
        if self.fee < 0:
            logger.warning('[UnstakeTransaction] negative fee')
            return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < state_container.current_dev_config.stake_activation_height:
            logger.warning('[UnstakeTransaction] staking not activated')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if address_state.staked_balance < self.amount:
            logger.warning('[UnstakeTransaction] insufficient staked balance')
            return False
        # Delegated coin is staked on this account but promised to a validator,
        # so it cannot leave through a plain unstake: that would let a delegator
        # keep the weight it gave away while moving the coin out. Undelegating
        # first is the only way to release it.
        if delegation.delegated_out(state_container.delegation_book, self.addr_from) > \
                address_state.staked_balance - self.amount:
            logger.warning('[UnstakeTransaction] stake is delegated to a validator')
            return False
        if address_state.unbonding_balance != 0:
            logger.warning('[UnstakeTransaction] an unbonding request is already pending')
            return False
        if address_state.balance < self.fee:
            logger.warning('[UnstakeTransaction] insufficient balance for fee')
            return False
        floor = registered_stake_floor(state_container, self.addr_from,
                                       int(state_container.block_number))
        if floor and address_state.staked_balance - self.amount < floor:
            logger.warning('[UnstakeTransaction] deregister the validator key '
                           'before unstaking below the required stake')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        self._save_unbonding_height(state_container)
        address_state.update_balance(state_container, self.fee, subtract=True)
        address_state.update_staked_balance(self.amount, subtract=True)
        address_state.update_unbonding_balance(self.amount)
        # The unbonding period is a consensus value. Read it from the committed
        # dev config for this block, never from the local node's config file:
        # otherwise two nodes could disagree about when a withdrawal matures.
        address_state.set_unbonding_height(
            state_container.block_number +
            int(state_container.current_dev_config.stake_unbonding_blocks))
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_balance(state_container, self.fee)
        address_state.update_staked_balance(self.amount)
        address_state.update_unbonding_balance(self.amount, subtract=True)
        previous_height = self._prior_unbonding_height(state_container)
        address_state.set_unbonding_height(int(previous_height) if previous_height is not None else 0)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
