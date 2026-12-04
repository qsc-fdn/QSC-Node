# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core.finality import verify_vote_signature
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk, sha256
from qsc.generated import qsclegacy_pb2

SLASH_DOMAIN = b'QSC-SLASH-V1'


class SlashTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(SlashTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return 100000

    @property
    def height(self):
        return self._data.slash.height

    def get_data_bytes(self):
        slash = self._data.slash
        return (SLASH_DOMAIN + slash.public_key + slash.algorithm.encode() +
                bytes(self.master_addr) +
                slash.height.to_bytes(8, 'big') + slash.hash_a + slash.signature_a +
                slash.hash_b + slash.signature_b +
                slash.staked_amount.to_bytes(8, 'big') +
                slash.unbonding_amount.to_bytes(8, 'big') +
                slash.unbonding_height.to_bytes(8, 'big') +
                self.fee.to_bytes(8, 'big'))

    def generate_txhash(self, chain_id=None):
        # Slash evidence is chain-independent: the votes it carries are bound to
        # the chain ID by verify_evidence().
        return sha256(self.get_data_bytes())

    @staticmethod
    def create(public_key, algorithm, height, hash_a, signature_a, hash_b, signature_b,
               staked_amount, unbonding_amount, unbonding_height=0, fee=0):
        transaction = SlashTransaction()
        slash = transaction._data.slash
        slash.public_key = bytes(public_key)
        transaction._data.public_key = bytes(public_key)
        slash.algorithm = algorithm
        slash.height = int(height)
        slash.hash_a = bytes(hash_a)
        slash.signature_a = bytes(signature_a)
        transaction._data.signature = bytes(signature_a)
        slash.hash_b = bytes(hash_b)
        slash.signature_b = bytes(signature_b)
        slash.staked_amount = int(staked_amount)
        slash.unbonding_amount = int(unbonding_amount)
        slash.unbonding_height = int(unbonding_height)
        transaction._data.fee = int(fee)
        transaction._data.transaction_hash = transaction.generate_txhash()
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        slash = self._data.slash
        if not self.validate_size():
            return False
        if slash.algorithm not in ('ed25519',) + tuple(slhdsa.SCHEMES):
            return False
        if not slash.public_key:
            return False
        # The transaction's signing key and the evidence key must be the same
        # key. Otherwise a slashing transaction could carry a victim's address
        # (via master_addr) while presenting unrelated, self-generated evidence.
        if bytes(self.PK) != bytes(slash.public_key):
            return False
        if self.master_addr and bytes(self.master_addr) != address_from_pk(bytes(slash.public_key)):
            return False
        if len(slash.hash_a) != 32 or len(slash.hash_b) != 32:
            return False
        if slash.hash_a == slash.hash_b:
            return False
        if not slash.signature_a or not slash.signature_b:
            return False
        if self.fee != 0:
            return False
        return True

    def verify_evidence(self):
        slash = self._data.slash
        return (verify_vote_signature(slash.public_key, slash.algorithm,
                                      slash.height, slash.hash_a, slash.signature_a) and
                verify_vote_signature(slash.public_key, slash.algorithm,
                                      slash.height, slash.hash_b, slash.signature_b))

    def validate_or_raise(self, verify_signature=True, height=None):
        if not self._validate_custom():
            raise ValueError('Custom validation failed')
        if self.txhash != self.generate_txhash():
            raise ValueError('Invalid slash transaction hash')
        if verify_signature and not self.verify_evidence():
            raise ValueError('Invalid slash evidence')
        return True

    def validate_all(self, state_container, check_nonce=True):
        try:
            self.validate_or_raise(True, state_container.block_number)
        except ValueError:
            return False
        return self._validate_extended(state_container)

    def _validate_extended(self, state_container):
        if state_container.block_number < state_container.current_dev_config.stake_activation_height:
            logger.warning('[SlashTransaction] staking not activated')
            return False
        if self.height > state_container.block_number:
            logger.warning('[SlashTransaction] slash height is in the future')
            return False
        # Bind the account that is slashed to the key that produced the
        # equivocating votes. Without this check any account's stake can be
        # zeroed by submitting evidence for an unrelated key.
        offender = address_from_pk(bytes(self._data.slash.public_key))
        if bytes(self.addr_from) != offender:
            logger.warning('[SlashTransaction] offender address does not match evidence key')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        staked = address_state.staked_balance
        unbonding = address_state.unbonding_balance
        if self._data.slash.staked_amount != staked:
            return False
        if self._data.slash.unbonding_amount != unbonding:
            return False
        if self._data.slash.unbonding_height != address_state.unbonding_height:
            return False
        if staked + unbonding == 0:
            return False
        if self.fee > staked + unbonding:
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        burned = int(address_state.staked_balance) + int(address_state.unbonding_balance)
        address_state.update_staked_balance(address_state.staked_balance, subtract=True)
        address_state.update_unbonding_balance(address_state.unbonding_balance, subtract=True)
        address_state.set_unbonding_height(0)
        self._adjust_supply(state, state_container, -burned)
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return True

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_staked_balance(self._data.slash.staked_amount)
        address_state.update_unbonding_balance(self._data.slash.unbonding_amount)
        address_state.set_unbonding_height(self._data.slash.unbonding_height)
        self._adjust_supply(state, state_container,
                            int(self._data.slash.staked_amount) +
                            int(self._data.slash.unbonding_amount))
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return True

    @staticmethod
    def _adjust_supply(state, state_container, delta: int):
        """Accumulate a signed supply delta (slashing burns coins).

        The delta is applied once by ChainManager after all transactions in the
        block: reading and writing the supply per transaction would drop the
        deltas of earlier slashes, because reads do not see pending batch
        writes.
        """
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0)) + int(delta))
