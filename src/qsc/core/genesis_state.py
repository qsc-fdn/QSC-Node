# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Apply the genesis block's coinbase and premine transfer to an empty state.

Shared by ``ChainManager.load`` (real state) and the genesis tool (temporary
state) so the committed genesis state root cannot drift from the loader.
"""
import shutil
import tempfile

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.StateContainer import StateContainer
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.Transaction import Transaction
from qsc.core.state_commitment import root_for_container
from qsc.core.validator_registry import registry_from_records


def apply_genesis_transactions(state, genesis_block):
    coinbase_tx = Transaction.from_pbdata(genesis_block.transactions[0])
    if not isinstance(coinbase_tx, CoinBase):
        return None

    address_set = set()
    coinbase_tx.set_affected_address(address_set)
    for proto_tx in genesis_block.transactions[1:]:
        Transaction.from_pbdata(proto_tx).set_affected_address(address_set)

    addresses_state = {address: OptimizedAddressState.get_default(address)
                       for address in address_set}
    # The committed genesis state must not depend on a local test/operator
    # default balance; every account starts at zero and is funded below.
    for account in addresses_state.values():
        account._data.balance = 0
    for genesis_balance in genesis_block.pbdata.genesis_balance:
        address = genesis_balance.address
        addresses_state.setdefault(address, OptimizedAddressState.get_default(address))
        addresses_state[address]._data.balance = genesis_balance.balance
        addresses_state[address]._data.staked_balance = genesis_balance.staked_balance
    for proto_tx in genesis_block.transactions[1:]:
        for address in Transaction.from_pbdata(proto_tx).addrs_to:
            addresses_state.setdefault(address, OptimizedAddressState.get_default(address))
    addresses_state.setdefault(coinbase_tx.addr_to,
                               OptimizedAddressState.get_default(coinbase_tx.addr_to))

    state_container = StateContainer(
        addresses_state=addresses_state,
        tokens=Indexer(b'token', state._db),
        slaves=Indexer(b'slave', state._db),
        lattice_pk=Indexer(b'lattice_pk', state._db),
        multi_sig_spend_txs={},
        votes_stats={},
        block_number=0,
        total_coin_supply=state.total_coin_supply,
        current_dev_config=config.dev,
        write_access=True,
        my_db=state._db,
        batch=None,
    )
    if not coinbase_tx.validate_all(state_container):
        return None
    # The genesis coinbase predates the two-mode PoS reward split: pay the
    # proposer (treasury) immediately rather than into the pending pool.
    coinbase_tx._data.coinbase.proposer_payout = coinbase_tx.amount
    coinbase_tx.apply(state, state_container)

    # Seed the on-chain validator registry from the bootstrap config. Empty for
    # PoW-only chains, so their committed genesis root is unchanged.
    state_container.validator_registry = registry_from_records(
        getattr(config.user, 'pos_validators', []))

    for proto_tx in genesis_block.transactions[1:]:
        tx = Transaction.from_pbdata(proto_tx)
        for address in tx.addrs_to:
            addresses_state.setdefault(address, OptimizedAddressState.get_default(address))
        addresses_state.setdefault(tx.addr_from, OptimizedAddressState.get_default(tx.addr_from))
        tx.apply(state, state_container)
    return state_container


def compute_genesis_state_root(genesis_block) -> bytes:
    """Apply the genesis txs to a throwaway state and return the state root."""
    from qsc.core.State import State

    previous_dir = config.user.qsc_dir
    qsc_dir = tempfile.mkdtemp(prefix='qsc-genesis-root-')
    config.user.qsc_dir = qsc_dir
    try:
        state = State()
        container = apply_genesis_transactions(state, genesis_block)
        if container is None:
            raise ValueError('genesis transactions failed to apply')
        root = root_for_container(state._db, container)
        state._db.close()
        return root
    finally:
        config.user.qsc_dir = previous_dir
        shutil.rmtree(qsc_dir, ignore_errors=True)
