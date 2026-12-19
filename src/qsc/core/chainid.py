# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Chain identity used by every signed domain.

Proposer signatures, PoS attestations/finality votes and transactions are all
bound to a *chain ID* so a signature produced on one chain cannot be replayed on
another. The ID is::

    chain_id = genesis_prev_headerhash || genesis_header_hash

Historically ``genesis_header_hash`` was a hard-coded constant in
``qsc/core/config.py`` that had to be edited by hand whenever ``genesis.yml``
changed. When it drifted, the signing domains stopped committing to the real
genesis block, so signatures from another chain that shared the stale constant
were replayable here.

The chain ID is now derived from the genesis block that the node actually
loaded. Because that changes signed consensus data, the switch is gated by
``chain_id_activation_height``:

* below the activation height the **legacy** constant is still used for signing
  and is accepted for verification (an upgraded node can replay and serve
  pre-fork history);
* at or above it only the **derived** ID is signed and accepted.

``chain_id_activation_height`` defaults to ``0`` (derived from genesis, which is
correct for a new network). Existing networks must schedule a future height
before upgrading; see ``docs/chain-id.rst``.
"""
from qsc.core import config

# Height of the local chain tip; registered by ``ChainManager`` so that
# transaction signing and mempool validation use the height the transaction will
# land in without every caller having to pass it.
_height_getter = None
_genesis_cache = None


def set_height_getter(getter):
    """Register the local chain-tip height provider (called by ChainManager)."""
    global _height_getter
    _height_getter = getter


def chain_height() -> int:
    if _height_getter is None:
        return 0
    try:
        return int(_height_getter())
    except Exception:
        return 0


def next_block_height() -> int:
    """Height a newly created transaction/block is expected to land in."""
    return chain_height() + 1


def activation_height() -> int:
    value = getattr(config.user, 'chain_id_activation_height', 0)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def legacy_genesis_header_hash() -> bytes:
    """The historical hard-coded constant, kept only for pre-fork blocks."""
    return bytes(config.genesis_header_hash)


def genesis_header_hash() -> bytes:
    """Header hash of the genesis block this node loaded (cached per instance)."""
    global _genesis_cache
    # Imported lazily: GenesisBlock pulls in Block/txs, which import this module.
    from qsc.core.GenesisBlock import GenesisBlock

    genesis = GenesisBlock()
    if _genesis_cache is None or _genesis_cache[0] is not genesis:
        _genesis_cache = (genesis, bytes(genesis.headerhash))
    return _genesis_cache[1]


def _chain_id(genesis_hash: bytes) -> bytes:
    return bytes(config.user.genesis_prev_headerhash) + bytes(genesis_hash)


def derived_chain_id() -> bytes:
    return _chain_id(genesis_header_hash())


def genesis_transfer_chain_id(genesis_block) -> bytes:
    """Chain ID for a genesis premine transfer.

    The normal chain ID commits the genesis header hash, which commits the
    transfer signature, so a genesis transfer can never be signed after that
    hash exists. The genesis state root does not depend on transaction
    signatures, so it is used as the genesis-only binding.
    """
    return _chain_id(bytes(genesis_block.blockheader.state_root))


def legacy_chain_id() -> bytes:
    return _chain_id(legacy_genesis_header_hash())


def signing_chain_id(height: int = None) -> bytes:
    """Chain ID to sign with for a signature that covers ``height``."""
    if height is None:
        height = next_block_height()
    if int(height) < activation_height():
        return legacy_chain_id()
    return derived_chain_id()


def verification_chain_ids(height: int = None) -> tuple:
    """Chain IDs accepted for a signature that covers ``height``.

    Only the derived ID once the fork height is reached. Below it the legacy ID
    is still accepted so pre-fork blocks, votes and transactions stay valid.
    """
    if height is None:
        height = next_block_height()
    derived = derived_chain_id()
    if int(height) < activation_height():
        legacy = legacy_chain_id()
        if legacy != derived:
            return (derived, legacy)
    return (derived,)


def tx_chain_ids(height: int = None) -> tuple:
    """Alias used by transaction validation."""
    return verification_chain_ids(height)


def is_legacy_chain_id_active(height: int = None) -> bool:
    if height is None:
        height = next_block_height()
    return int(height) < activation_height()


def fork_active() -> bool:
    """True once the local tip is at/after the activation height."""
    return chain_height() + 1 >= activation_height()
