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

from qsc.core import chainid, config
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.StateContainer import StateContainer
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.Transaction import Transaction
from qsc.core.state_commitment import root_for_container
from qsc.core.validator_registry import registry_from_records


# Genesis blocks created before the genesis-transfer chain-ID rule was fixed.
# Their premine transfer was signed under the old chain ID and loading them
# must keep working; all other checks (merkle root and transaction hash) still
# apply to them.
LEGACY_GENESIS_HASHES = {
    bytes.fromhex('d87c255152c7100a42ede40210c61c94574087fe48ec18e3dc7778af7a0977f7'),
    bytes.fromhex('fac29c27f90e09808dac73531a56f2f3f4dfbc8fba73aeb8587cf361c18dec77'),
}


def genesis_allocation_total(genesis_block) -> int:
    """Sum of balances and staked balances in the genesis allocation."""
    return sum(int(entry.balance) + int(entry.staked_balance)
               for entry in genesis_block.pbdata.genesis_balance)


def is_legacy_genesis(genesis_block) -> bool:
    """True for an existing genesis whose allocation cannot be rewritten."""
    return bytes(genesis_block.headerhash) in LEGACY_GENESIS_HASHES


def validate_genesis_allocation(genesis_block, dev_config=None) -> bool:
    """Reject a new genesis allocation above the main-supply cap.

    The packaged mainnet and testnet genesis blocks predate this check and are
    exempt: their extra staked coins (3,000 mainnet, 50,000 testnet) are
    documented in docs/tokenomics.rst and cannot be changed without a new
    chain. New genesis construction must fund every balance and stake from the
    max-supply account.
    """
    if is_legacy_genesis(genesis_block):
        return True
    cfg = dev_config or config.dev
    try:
        cap = int(cfg.max_coin_supply * cfg.shor_per_quanta)
    except Exception:
        return False
    return genesis_allocation_total(genesis_block) <= cap


def _legacy_merkle_root(hashes) -> bytes:
    from qsc.crypto.misc import sha256
    level = [bytes(txhash) for txhash in hashes]
    if not level:
        return sha256(b'')
    while len(level) > 1:
        if len(level) % 2:
            level = level + [level[-1]]
        level = [sha256(level[i] + level[i + 1])
                 for i in range(0, len(level), 2)]
    return level[0]


def validate_genesis_transactions(genesis_block) -> bool:
    """Check genesis merkle root and premine-transfer signatures."""
    from qsc.core.txs.Transaction import Transaction
    from qsc.crypto import slhdsa
    from qsc.crypto.misc import merkle_tx_hash
    from qsc.crypto.slhdsa import scheme_from_id, validate_signature
    try:
        hashes = [Transaction.from_pbdata(proto).txhash
                  for proto in genesis_block.transactions]
        legacy = bytes(genesis_block.headerhash) in LEGACY_GENESIS_HASHES
        # Legacy genesis blocks (mainnet/testnet as packaged) were built with
        # the pre-domain-separation merkle scheme: pairwise SHA-256 over the
        # raw tx hashes, a lone transaction being its own root. Their header
        # hash pins that root, so validate it under the scheme that made it.
        # The packaged mainnet genesis was rebuilt under the new scheme while
        # testnet still carries the legacy root; both are pinned by their
        # header hash, so a legacy genesis may match either.
        roots = {merkle_tx_hash(hashes, height=0)}
        if legacy:
            roots.add(_legacy_merkle_root(hashes))
        if bytes(genesis_block.blockheader.tx_merkle_root) not in roots:
            return False
        chain_id = chainid.genesis_transfer_chain_id(genesis_block)
        for proto in list(genesis_block.transactions)[1:]:
            tx = Transaction.from_pbdata(proto)
            if bytes(tx.txhash) != bytes(tx.generate_txhash()):
                return False
            if legacy:
                continue
            scheme = scheme_from_id(tx.signature_scheme) if tx.signature_scheme else None
            digest = tx.get_signable_hash(chain_id)
            if not validate_signature(digest, tx.signature, tx.PK, scheme=scheme):
                return False
    except Exception:
        return False
    return True


def apply_genesis_transactions(state, genesis_block):
    if not validate_genesis_allocation(genesis_block):
        return None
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
