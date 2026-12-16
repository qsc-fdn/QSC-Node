from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core.config import DevConfig
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction


class CoinBase(Transaction):
    """
    CoinBase is the type of transaction to credit the block_reward to
    the stake selector who created the block.
    """

    def __init__(self, protobuf_transaction=None):
        super(CoinBase, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        # CoinBase carries no public key; widen the limit for the larger
        # address formats and for multi-recipient PoS rewards.
        base = 133 + 16 + max(0, min(len(self.addr_to), 71) - 39)
        if self.version >= 2:
            base += 32
        return base + sum(len(address) + 24 for address, _, _, _ in self.rewards)

    @property
    def addr_to(self):
        return self._data.coinbase.addr_to

    @property
    def amount(self):
        return self._data.coinbase.amount

    @property
    def proposer_payout(self):
        return self._data.coinbase.proposer_payout

    @property
    def proposer_stake(self):
        return self._data.coinbase.proposer_stake

    @property
    def rewards(self):
        return [(bytes(item.address), int(item.amount), int(item.payout), int(item.stake))
                for item in self._data.coinbase.rewards]

    def get_data_bytes(self):
        data = (self.master_addr +
                self.addr_to +
                self.nonce.to_bytes(8, byteorder='big', signed=False) +
                self.amount.to_bytes(8, byteorder='big', signed=False))
        for address, reward, _, _ in self.rewards:
            data += (address +
                     int(reward).to_bytes(8, byteorder='big', signed=False))
        # Multi-recipient (PoS) coinbases also carry a payout/stake split that
        # changes balances, so commit it to the transaction hash. Single-
        # recipient coinbases keep the historical encoding: the pre-mined
        # genesis block's hash is fixed on chain and must stay reproducible.
        if self.rewards:
            data += (int(self.proposer_payout).to_bytes(8, byteorder='big', signed=False) +
                     int(self.proposer_stake).to_bytes(8, byteorder='big', signed=False))
            for _, _, payout, stake in self.rewards:
                data += (int(payout).to_bytes(8, byteorder='big', signed=False) +
                         int(stake).to_bytes(8, byteorder='big', signed=False))
        return data

    @staticmethod
    def create(dev_config: DevConfig, amount, miner_address, block_number, rewards=None,
               proposer_payout=None, proposer_stake=None):
        transaction = CoinBase()
        from qsc.core.txs.Transaction import tx_version_at
        transaction._data.version = tx_version_at(block_number)
        transaction._data.master_addr = dev_config.coinbase_address
        transaction._data.coinbase.addr_to = miner_address
        transaction._data.coinbase.amount = amount
        transaction._data.nonce = block_number + 1
        reward_list = list(rewards or [])
        proposer_credit = int(amount) - sum(int(reward) for _, reward, _, _ in reward_list)
        if proposer_payout is None:
            proposer_payout = proposer_credit
        if proposer_stake is None:
            proposer_stake = 0
        transaction._data.coinbase.proposer_payout = int(proposer_payout)
        transaction._data.coinbase.proposer_stake = int(proposer_stake)
        for address, reward, payout, stake in reward_list:
            entry = transaction._data.coinbase.rewards.add()
            entry.address = bytes(address)
            entry.amount = int(reward)
            entry.payout = int(payout)
            entry.stake = int(stake)
        # Coinbase stores get_data_hash() directly as its transaction_hash.
        transaction._data.transaction_hash = transaction.get_data_hash()

        transaction.validate_or_raise(verify_signature=False)

        return transaction

    def update_mining_address(self, mining_address: bytes):
        self._data.coinbase.addr_to = mining_address
        self._data.transaction_hash = self.get_data_hash()

    def _coinbase_filter(self):
        pass

    def _get_allowed_access_types(self):
        # FIXME: 0 and 1 are not clear..
        return [0, 1]

    def _get_master_address(self):
        return self.addr_to

    def _validate_custom(self):
        self._data.fee = 0
        self._data.public_key = b''
        self._data.signature = b''

        if not self.validate_size():
            return False

        if self.fee != 0:
            logger.warning('Fee for coinbase transaction should be 0')
            return False

        if self.txhash != self.get_data_hash():
            logger.warning('Invalid coinbase transaction hash')
            logger.warning('Expected %s', bin2hstr(self.get_data_hash()))
            logger.warning('Found    %s', bin2hstr(self.txhash))
            return False

        return True

    # noinspection PyBroadException
    # Never change this function name to _validate_extended, to keep difference between other txns &
    # Coinbase txn, will hit unimplemented error in case called for an coinbase txn.
    def _validate_extended(self, state_container: StateContainer):
        dev_config = state_container.current_dev_config
        block_number = state_container.block_number

        if self.master_addr != dev_config.coinbase_address:
            logger.warning('Master address doesnt match with coinbase_address')
            logger.warning('%s %s', bin2hstr(self.master_addr), bin2hstr(dev_config.coinbase_address))
            return False

        if not OptimizedAddressState.address_is_valid(self.addr_to):
            logger.warning('Invalid address addr_from: %s addr_to: %s',
                           bin2hstr(self.master_addr), bin2hstr(self.addr_to))
            return False
        total_rewards = sum(reward for _, reward, _, _ in self.rewards)
        if total_rewards > self.amount:
            logger.warning('Coinbase rewards exceed the block reward')
            return False
        proposer_credit = int(self.amount) - total_rewards
        # Payout can only spend this block's credit; stake may also claim the
        # accumulated pending pool, which is how Mode 2 auto-stakes in full when
        # the pool reaches MIN_STAKE. Without that second source the promotion
        # block is rejected and the chain stops at the threshold.
        proposer_pending = self._pending_reward(state_container, self.addr_to)
        if int(self.proposer_payout) > proposer_credit:
            logger.warning('Coinbase proposer payout exceeds the proposer credit')
            return False
        if int(self.proposer_payout) + int(self.proposer_stake) > proposer_credit + proposer_pending:
            logger.warning('Coinbase proposer payout exceeds the proposer credit '
                           '(credit=%s pending=%s payout=%s stake=%s)',
                           proposer_credit, proposer_pending, self.proposer_payout,
                           self.proposer_stake)
            return False
        if int(self.proposer_payout) < 0 or int(self.proposer_stake) < 0:
            return False
        for address, reward, payout, stake in self.rewards:
            if not OptimizedAddressState.address_is_valid(address):
                logger.warning('Invalid coinbase reward address')
                return False
            pending = self._pending_reward(state_container, address)
            if payout < 0 or stake < 0 or payout > reward or payout + stake > reward + pending:
                logger.warning('Coinbase reward payout exceeds the reward')
                return False

        if self.nonce != block_number + 1:
            logger.warning('Nonce %s doesnt match with block_number %s',
                           self.nonce, block_number)
            return False

        return self._validate_custom()

    @staticmethod
    def _pending_reward(state_container, address) -> int:
        """Accumulated Mode 2 pool for ``address`` before this coinbase applies.

        A coinbase validated without a loaded state container (unit tests, or a
        caller that only checks totals) has no pool to read; treat it as empty
        rather than failing the block.
        """
        try:
            accounts = state_container.addresses_state
            state = accounts.get(bytes(address)) if accounts is not None else None
        except Exception:
            return 0
        return int(getattr(state, 'pending_reward', 0) or 0)


    def set_affected_address(self, addresses_set: set):
        addresses_set.add(self.master_addr)
        addresses_set.add(self.addr_to)
        for address, _, _, _ in self.rewards:
            addresses_set.add(address)

    def apply(self,
              state: State,
              state_container: StateContainer) -> bool:
        proposer_credit = self.amount - sum(reward for _, reward, _, _ in self.rewards)

        # Proposer reward: credit to pending, flush payout to balance and stake
        # the auto-staked portion.
        proposer_state = state_container.addresses_state[self.addr_to]
        proposer_state.update_pending_reward(proposer_credit)
        if self.proposer_payout:
            proposer_state.update_balance(state_container, self.proposer_payout)
            proposer_state.update_pending_reward(self.proposer_payout, subtract=True)
        if self.proposer_stake:
            proposer_state.update_staked_balance(self.proposer_stake)
            proposer_state.update_pending_reward(self.proposer_stake, subtract=True)
        state_container.paginated_tx_hash.insert(proposer_state, self.txhash)

        for address, reward, payout, stake in self.rewards:
            reward_state = state_container.addresses_state[address]
            reward_state.update_pending_reward(reward)
            if payout:
                reward_state.update_balance(state_container, payout)
                reward_state.update_pending_reward(payout, subtract=True)
            if stake:
                reward_state.update_staked_balance(stake)
                reward_state.update_pending_reward(stake, subtract=True)
            state_container.paginated_tx_hash.insert(reward_state, self.txhash)

        address_state = state_container.addresses_state[self.master_addr]
        address_state.update_balance(state_container, state_container.block_reward, subtract=True)
        address_state.increase_nonce()
        state_container.paginated_tx_hash.insert(address_state, self.txhash)

        return True

    def revert(self,
               state: State,
               state_container: StateContainer) -> bool:
        proposer_credit = self.amount - sum(reward for _, reward, _, _ in self.rewards)

        proposer_state = state_container.addresses_state[self.addr_to]
        if self.proposer_stake:
            proposer_state.update_pending_reward(self.proposer_stake)
            proposer_state.update_staked_balance(self.proposer_stake, subtract=True)
        if self.proposer_payout:
            proposer_state.update_pending_reward(self.proposer_payout)
            proposer_state.update_balance(state_container, self.proposer_payout, subtract=True)
        proposer_state.update_pending_reward(proposer_credit, subtract=True)
        state_container.paginated_tx_hash.remove(proposer_state, self.txhash)

        for address, reward, payout, stake in self.rewards:
            reward_state = state_container.addresses_state[address]
            if stake:
                reward_state.update_pending_reward(stake)
                reward_state.update_staked_balance(stake, subtract=True)
            if payout:
                reward_state.update_pending_reward(payout)
                reward_state.update_balance(state_container, payout, subtract=True)
            reward_state.update_pending_reward(reward, subtract=True)
            state_container.paginated_tx_hash.remove(reward_state, self.txhash)

        address_state = state_container.addresses_state[self.master_addr]
        address_state.update_balance(state_container, state_container.block_reward)
        address_state.decrease_nonce()
        state_container.paginated_tx_hash.remove(address_state, self.txhash)

        return True
