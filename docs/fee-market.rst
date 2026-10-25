.. _fee-market:

Fee market
==========

QSC uses an EIP-1559-lite, **per-byte base fee** committed in the block header.
All transaction fees go to the miner; there is no burn and no tail emission, so
the 100M QRL cap is preserved.

Base fee
--------

* The header carries ``base_fee`` in shor per transaction byte.
* Genesis starts at **0**, so small blocks are free until demand appears.
* For each block, ``target = block_size_limit / 2`` and the next base fee moves
  by 1/8 of the distance from the target::

    if parent_size > target:
        delta = max(1, base_fee * (parent_size - target) / target / 8)
        next = min(MAX, base_fee + delta)
    elif parent_size < target:
        delta = max(1, base_fee * (target - parent_size) / target / 8)
        next = max(0, base_fee - delta)
    else:
        next = base_fee

  ``MAX`` is ``config.dev.base_fee_max`` (10^9 shor/byte). The formula uses
  integer arithmetic.

Transaction validity
--------------------

* A non-coinbase transaction must pay ``fee >= base_fee * tx.size``. The size
  includes the public key and signature, so a large stateless PQ signature is
  priced correctly.
* Miners skip transactions that do not meet the current base fee.
* Fees are collected by the coinbase exactly as before (``fee_reward``); the
  base fee is a floor, not a separate burn. Any amount above the floor is a
  priority tip that also goes to the miner.

Wallet behaviour
----------------

The wallet daemon queries ``GetNodeState`` and raises the fee to
``base_fee * tx.size`` before signing, so online transfers keep working when
the base fee rises. Clients using the daemon do not need to track it. Fully
offline signing with a bare key still needs an explicit ``--fee``. Base fee 0
keeps the current zero-fee workflow valid.

Activation
----------

The field is genesis-active (QSC is pre-launch): genesis ``base_fee = 0`` and
block 1 inherits 0 for a small genesis block. Regenerating the genesis is
required, and the new header field changes the PoW/header hash.

Tests
-----

``tests/core/test_BaseFee.py`` covers the adjustment formula, the per-byte fee
check and rejection of a block with an incorrect header base fee.
