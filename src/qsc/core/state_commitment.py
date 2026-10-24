# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Canonical account values for the state commitment.

Phase 1 commits the optimized account record (address, balance, nonce and the
auxiliary counters) using deterministic protobuf serialization. Token balances,
slave trees, lattice keys and multisig records are committed in a later phase;
the leaf format is versioned so that change is explicit.
"""
from qsc.core.AddressState import AddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.state_tree import (PersistentStateTree, SparseMerkleTree, address_key)

ZERO_ADDRESS = b'\x00' * 32

ACCOUNT_VALUE_VERSION = b'QSC-ACCOUNT-V1'


def account_value(address_state) -> bytes:
    address = bytes(address_state.pbdata.address)
    data = address_state.pbdata.SerializeToString(deterministic=True)
    return ACCOUNT_VALUE_VERSION + address + data


def state_root(address_states: dict) -> bytes:
    """Compute the root for ``{address: OptimizedAddressState}``."""
    tree = SparseMerkleTree()
    for address, address_state in address_states.items():
        if is_committed_address(address):
            tree.update(address_key(address), account_value(address_state))
    return tree.root


def account_proof(tree: SparseMerkleTree, address: bytes) -> dict:
    return tree.prove(address_key(address))


def verify_account_proof(address: bytes, value: bytes, siblings: list, root: bytes) -> bool:
    return SparseMerkleTree.verify_proof(address_key(address), value, siblings, root)


def is_committed_address(address: bytes) -> bool:
    """Phase 1/2a commits normal accounts and the 32-byte max-supply marker."""
    if not isinstance(address, (bytes, bytearray)):
        return False
    return bytes(address) == ZERO_ADDRESS or AddressState.address_is_valid(address)


def state_root_from_state(state) -> bytes:
    """Compute the root over all committed account states in ``state``."""
    tree = SparseMerkleTree()
    for key, _ in list(state._db.db):
        if not is_committed_address(key):
            continue
        account = OptimizedAddressState.get_optimized_address_state(state, key)
        tree.update(address_key(key), account_value(account))
    return tree.root


def build_persistent_tree(state, db, batch=None) -> PersistentStateTree:
    tree = PersistentStateTree(db, batch=batch)
    for key, _ in list(state._db.db):
        if not is_committed_address(key):
            continue
        account = OptimizedAddressState.get_optimized_address_state(state, key)
        tree.update(address_key(key), account_value(account))
    return tree


def build_persistent_tree_from_accounts(state, accounts: dict, db, batch=None) -> PersistentStateTree:
    tree = PersistentStateTree(db, batch=batch)
    for address, account in accounts.items():
        if is_committed_address(address):
            tree.update(address_key(address), account_value(account))
    return tree
