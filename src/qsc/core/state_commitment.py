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
from qsc.core.state_tree import SparseMerkleTree, address_key

ACCOUNT_VALUE_VERSION = b'QSC-ACCOUNT-V1'


def account_value(address_state) -> bytes:
    address = bytes(address_state.pbdata.address)
    data = address_state.pbdata.SerializeToString(deterministic=True)
    return ACCOUNT_VALUE_VERSION + address + data


def state_root(address_states: dict) -> bytes:
    """Compute the root for ``{address: OptimizedAddressState}``."""
    tree = SparseMerkleTree()
    for address, address_state in address_states.items():
        tree.update(address_key(address), account_value(address_state))
    return tree.root


def account_proof(tree: SparseMerkleTree, address: bytes) -> dict:
    return tree.prove(address_key(address))


def verify_account_proof(address: bytes, value: bytes, siblings: list, root: bytes) -> bool:
    return SparseMerkleTree.verify_proof(address_key(address), value, siblings, root)
