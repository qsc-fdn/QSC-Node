# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Chain-history exceptions that consensus code must still accept.

These are properties of published chain history, not rules to copy into new
validation paths. Keeping them in one place stops magic heights from being
scattered through ``Block`` and ``ChainManager``.
"""

# Block 2078158 of the QRL-derived mainnet lineage contains a second coinbase
# transaction. It is already committed, so replaying history must not reject it.
LEGACY_DUPLICATE_COINBASE_HEIGHTS = frozenset({2078158})


def allows_duplicate_coinbase(block_number) -> bool:
    """Whether ``block_number`` may carry more than one coinbase transaction."""
    return int(block_number) in LEGACY_DUPLICATE_COINBASE_HEIGHTS
