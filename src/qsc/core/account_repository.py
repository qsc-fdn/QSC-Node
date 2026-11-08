# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.PaginatedBitfield import PaginatedBitfield
from qsc.core.PaginatedData import PaginatedData
from qsc.core.VoteStats import VoteStats
from qsc.generated import qsc_pb2


class AccountRepository:
    """Read-only address, token and staking storage boundary."""

    def __init__(self, state):
        self._state = state

    def get_address_is_used(self, address: bytes) -> bool:
        return self._state.get_address_is_used(address)

    def get_optimized_address_state(self, address: bytes) -> OptimizedAddressState:
        return OptimizedAddressState.get_optimized_address_state(self._state, address)

    def get_multi_sig_address_state(self, address: bytes) -> MultiSigAddressState:
        return MultiSigAddressState.get_multi_sig_address_state_by_address(
            self._state._db, address)

    def get_bitfield(self, address: bytes, page: int):
        return PaginatedBitfield(False, self._state._db).get_paginated_data(address, page)

    def is_slave(self, master_address: bytes, slave_pk: bytes) -> bool:
        slave_meta_data = self._state.get_slave_pk_access_type(master_address, slave_pk)
        return bool(slave_meta_data and slave_meta_data.access_type == 0)

    def get_slave_pk_access_type(self, address: bytes, slave_pk: bytes):
        return self._state.get_slave_pk_access_type(address, slave_pk)

    def get_transaction_hashes(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_tx_hash', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_multi_sig_spend_txn_hashes(self, multi_sig_address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_multi_sig_spend', False, self._state._db).get_paginated_data(
            multi_sig_address, item_index)

    def get_token_transaction_hashes(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_tokens', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_slave_transaction_hashes(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_slaves', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_lattice_pks_transaction_hashes(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_lattice_pk', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_multi_sig_addresses(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_multisig_address', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_inbox_message_transaction_hashes(self, address: bytes, item_index: int) -> list:
        return PaginatedData(b'p_inbox_message', False, self._state._db).get_paginated_data(
            address, item_index)

    def get_vote_stats(self, multi_sig_spend_txn_hash: bytes) -> VoteStats:
        return VoteStats.get_state(state=self._state, shared_key=multi_sig_spend_txn_hash)

    def get_token(self, address: bytes, token_txhash: bytes) -> qsc_pb2.TokenBalance:
        return self._state.get_token(address, token_txhash)
