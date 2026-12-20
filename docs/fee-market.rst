.. _fee-market:

Fee market
==========

QSC uses an EIP-1559-lite, **per-byte base fee** committed in the block header.
All transaction fees go to the miner/proposer; there is no burn. The 100M QSC
cap applies to the main emission pool only: a 2% annual tail emission on tracked
supply starts at block 1 and is additive and unbounded (see
tokenomics.rst, Tail emission). From ``pos.PARAMETER_FIX_ACTIVATION_HEIGHT``
the base fee has a nonzero floor (``pos.BASE_FEE_MIN``), so the first half of
the minimum block size is no longer free space.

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

Replacing a stuck transaction
-----------------------------

A transaction can be replaced while it is still in the pool, by one from the
same sender with the same nonce, when the new one pays at least **10% more**
(and at least one shor more) *and* its fee per byte does not fall:

* ``fee >= old_fee + max(1, old_fee * 10 / 100)``
* ``fee * old_size >= old_fee * new_size``

The bump stops a sender from churning the pool for free; the fee-per-byte test
stops a replacement from taking more block space for the same money. A
replacement is accepted even when the pool is full, because it replaces rather
than grows.

This matters because the miner orders each sender's transactions by nonce: one
underpriced transaction blocks every later transaction from that sender until it
expires, and the only other recourse would be to wait. Replacements that arrive
before the original has been validated (while both are pending) are settled when
they reach the validated pool: the higher fee is served first, and the loser is
rejected on entry.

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
required, and the new header field changes the header hash.

Tests
-----

``tests/core/test_BaseFee.py`` covers the adjustment formula, the per-byte fee
check and rejection of a block with an incorrect header base fee.
