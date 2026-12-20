.. _tokenomics:

Tokenomics
==========

QSC has a **100,000,000 QSC** main-emission cap (1 QSC = 10⁹ shor), plus a
small perpetual **tail emission** (see `Tail emission`_).

.. list-table::
   :header-rows: 1

   * - Bucket
     - Amount
     - Source
     - Notes
   * - Founders / investors
     - **30,000,000 QSC**
     - Genesis premine
     - 10 addresses, 3,000,000 QSC each; vesting/lockups advised
   * - Foundation / treasury
     - **10,000,000 QSC**
     - Genesis premine
     - Held by the treasury key; multisig advised
   * - Miners / validators
      - **60,000,000 QSC**
      - Emission over 200 years
      - Block rewards (+ transaction fees), then tail emission
   * - **Total (main)**
      - **100,000,000 QSC**
      - | 
      - Tail emission is additive and unbounded on top of this cap

Genesis allocation
------------------

* The genesis coinbase pays **40,000,000 QSC** to the treasury address.
* The treasury immediately transfers **30,000,000 QSC** to the 10 founder
  addresses (3,000,000 each) and keeps **10,000,000 QSC**.
* The 32-byte zero account (``genesisBalance``) holds the **100,000,000 QSC**
  maximum-supply account before the genesis coinbase. After the genesis
  coinbase it holds the **60,000,000 QSC emission reserve**, which normal
  coinbases draw down block by block.
* Total spendable at genesis: **40,000,000 QSC**; tracked supply:
  **40,000,000 QSC**.
* Legacy allocation gap: the packaged mainnet genesis also pre-stakes 3,000 QSC
  (three validators at 1,000 QSC) and testnet pre-stakes 50,000 QSC. These coins
  were not debited from the zero account, so balances plus stakes total
  100,003,000 QSC on mainnet and 100,050,000 QSC on testnet while tracked supply
  starts at 40,000,000 QSC. The live chain cannot be rewritten; the genesis tool
  and loader now fund new genesis stakes from the max-supply account and reject
  allocations above ``max_coin_supply``.

Emission schedule
-----------------

* Emission pool: **60,000,000 QSC**, exponential decay over **200 years**
  (60 s blocks, ~105,189,120 blocks).
* Block rewards go **entirely to miners/validators** (plus fees). There is no
  foundation share of emission in this fork; the 0.4 reduction used by older
  QRL code has been removed.
* The last block leaves under 1 QSC of the pool unemitted.

.. list-table::
   :header-rows: 1

   * - Time
     - Block reward
     - Remaining emission
   * - block 1
     - 10.2158 QSC
     - ~60.0M QSC
   * - year 1
     - ~9.34 QSC
     - ~54.86M QSC
   * - year 5
     - ~6.53 QSC
     - ~38.34M QSC
   * - year 10
     - ~4.17 QSC
     - ~24.50M QSC
   * - year 20
     - ~1.70 QSC
     - ~10.01M QSC
   * - year 50
     - ~0.116 QSC
     - ~0.68M QSC
   * - year 100
     - ~0.0013 QSC
     - ~7,746 QSC
   * - year 200
     - ~0
     - ~1 QSC

The node verifies the genesis invariants at startup (tracked supply 40M and the
maximum-supply account 60M after the genesis coinbase). The
``total_coin_supply <= max_coin_supply`` check applies to the **main** emission
only; the tail emission is unbounded and additive (see `Tail emission`_).

Proof-of-Stake rewards
----------------------

The emission pool is distributed to **validators** (PoS block producers and
attestors), not to PoW miners. Main-emission rewards are a *redistribution of
the fixed emission pool*; the perpetual tail emission (see `Tail emission`_)
mints a small amount of new coin on top of the 100M main cap.

QSC calls this model Bonded Draw Proof-of-Stake (BDPoS): a bond buys a place in
the validator set, and a stake-weighted draw gives the turn.

Proposer selection
~~~~~~~~~~~~~~~~~~

The proposer for a block is chosen **by stake weight** among the bonded
validators registered at the parent block's committed state. Only validators
with at least ``pos.min_stake_at(height)`` (1,000 QSC below height 4,800,
100,000 QSC from height 4,800) are eligible, so consensus power costs a bond even
though no fee is charged for the key. Selection is deterministic: the seed combines an epoch anchor hash, the height
and the ordered validator set, so every node computes the same proposer. The
anchor is a block hash at least ``EPOCH_SEED_DELAY`` (8) blocks below the height
and is shared by every height of a 288-block epoch. The parent hash is not part
of the seed, so a proposer cannot retry parents to steer the draw.

Reward split
~~~~~~~~~~~~

Each block's reward is divided by the protocol constant
``ATTESTER_FRACTION_BPS`` (basis points, ``2000`` = 20%):

* **Bonded validator pool** receives ``ATTESTER_FRACTION_BPS`` of the reward,
  split **by stake** over the bonded validator set of the parent block.
  ``ATTESTER_ONLY_SHARE_BPS`` of that pool (25%, so 5% of the block reward) goes
  to the attesters drawn to sign the block. The rest pays the bonded set.
* **Proposer** receives the remainder plus all transaction fees.

A validator's share follows its weight, which includes the stake delegated to
it. That share is split into ``pos.DELEGATION_COMMISSION_BPS`` (10%) commission,
which the validator keeps, and the rest, paid pro rata to its delegators as
further coinbase entries. Delegation does not move the coin to the validator's
account, so the split changes who is paid, not who holds the stake.

Because the split is a pure function of committed parent state, validating
nodes recompute it and reject any coinbase that pays a different distribution.
It is not derived from peer-to-peer vote records, which are local state and
could not be verified by peers.

Two-mode allocation
~~~~~~~~~~~~~~~~~~~

How a validator's reward is paid depends on its stake relative to the protocol
bond ``MIN_STAKE``:

* **Mode 1** (``staked >= MIN_STAKE``): the reward is credited to the spendable
  balance immediately.
* **Mode 2** (``staked < MIN_STAKE``): the reward accumulates in the
  ``pending_reward`` pool; once that pool reaches ``MIN_STAKE`` it is
  **auto-staked** in full, promoting the address to Mode 1.

Mode 2 applies to the proposer's own share and to rewards earned before a
validator's bond is fully staked. It is not a way to propose without a bond:
proposal eligibility always requires ``MIN_STAKE``. Genesis
``staked_balance`` entries (``--stake-file``) pre-stake a Mode-1 set from block
0.

The coinbase pays the node's configured mining/reward address
(``--miningAddress``), which may be different from the staked proposer. If that
address holds less than ``MIN_STAKE``, its proposer share is added to its
``pending_reward`` pool and auto-staked when the pool reaches ``MIN_STAKE``
(Mode 2). The proposer node still needs a staked validator key to produce
blocks; only the reward destination may be below the bond.

Staking economics
~~~~~~~~~~~~~~~~~

* ``pos.min_stake_at(height)`` - protocol bond required to propose and to count
  toward the finality quorum (1,000 QSC below height 4,800, 100,000 QSC from
  height 4,800); also the Mode-1 threshold and the registration bond, so one
  bond buys one registry slot. The registry holds 1,400 entries: 1,000 free
  attester slots and 400 bonded validator slots.
* Finality weight is read from bonded stake, including the stake delegated to a
  validator; unbonded keys have no weight.
* Finality quorum is **two thirds of total stake** in the voted block's state.
* **Slashing**: equivocation (double-signing) slashes **100%** of the
  validator's bonded and unbonding stake.
* **Unbonding**: stake must pass ``stake_unbonding_blocks`` (14 days at the
  60 s target) before withdrawal.
* **Delegation**: any holder can move coin into its own ``staked_balance`` and
  name an active validator. That stake adds to the validator's weight, and the
  validator keeps a 10% commission on the attester share it earned. Delegated
  principal is not slashed; delegators lose only rewards they did not earn.

Fees and tokens
---------------

* The minimum transaction fee is 0; fees are paid to the proposer through the
  coinbase (they redistribute existing coins and do not change the supply).
* QSC also supports user-created tokens (``TokenTransaction``). Token supplies
  are separate from QSC and do not affect QSC's 100M main-emission cap or its
  tail emission.

Long-term sustainability
------------------------

The main emission pool is exhausted after ~200 years. From block 1 onwards the
chain is secured by three complementary mechanisms:

* **Tail emission** is a small, permanent validator subsidy (see
  `Tail emission`_) that keeps the block reward non-zero forever, so there is
  no "fee-only cliff" after the main pool runs out.

* **Transaction fees** add to the proposer reward. The fee market is an
  EIP-1559-lite per-byte base fee: ``next_base_fee`` raises the base fee when
  blocks are over half-full and lowers it when under half-full, and
  ``transaction_meets_base_fee`` requires ``fee >= base_fee * size``. All fees
  are paid to the proposer through the coinbase, so the more the chain is used,
  the higher validator revenue.

* **Slashing of bonded stake** is the security anchor and is independent of any
  block reward. A validator that equivocates loses 100% of its bonded and
  unbonding stake, so a validator with locked stake has a continuing incentive
  to stay honest regardless of the block reward.

The trade-off: economic safety rests on the bonded stake at risk, while the
block reward (tail emission plus fees) is a *liveness subsidy* to attract
participation.

Tail emission
~~~~~~~~~~~~~

QSC has a perpetual **tail emission** of **2% per year** from block 1 (it is
not delayed until the main pool ends). Compounded on tracked supply, the tail
adds about 45.9M QSC in year 1, the total passes the 100M main cap in year 14,
and the annual tail overtakes main emission in year 13. This is the actual
monetary policy; ``fee-market.rst`` and ``roadmap.rst`` state the same rule.
(``tail_emission_rate = 200`` basis points). Each block pays
``total_coin_supply * 2% / blocks_per_year`` in addition to the main-emission
decay reward. It is active from block 1, not only after the main pool is
exhausted, and it is **unbounded and additive**: the total supply grows slowly
forever rather than being hard-capped at 100M.

This deliberately trades the "fixed supply / no inflation" property for a
permanent validator subsidy. The 100M figure is therefore the **main-emission
cap**, not an absolute maximum; total supply is 100M plus accumulated tail
emission. ``tail_emission_rate`` is a consensus parameter (stored in the dev
config) - changing it is a hard fork, not a remote configuration update.

Key custody and regeneration
----------------------------

``tools/create_genesis.py`` writes the secret keys to
``~/.qsc/genesis_keys.json`` (mode ``0600``):

* ``treasury`` - controls the 10M treasury and signed the founders' transfer.
* ``founders`` - the 10 premine keys (3M each) and their amounts.
* ``allocation`` - the human-readable supply split.

Back this file up: without the treasury key the 10M treasury is unspendable,
and without the founder keys the 30M premine is unspendable. Regenerating the
genesis changes the genesis hash and therefore the chain identity.

Using external founder/treasury keys
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For mainnet, founders/investors should generate their own keys and provide only
an address (or public key); the genesis tool never needs their secret keys.
The treasury key must be supplied as a full stateless PQ key file because it
signs the 30M transfer.

.. code-block:: console

    # founders.txt - one address per line, optional amount in QSC
    Q...
    pk:<hex> 3000000
    ...

    # or founders.json
    {"founders": [{"pk": "<hex>"}, {"address": "Q...", "amount": 3000000}]}

    qsc-config keygen --algorithm slh_dsa_sha2_256s --key-id treasury \
        --out treasury.json
    PYTHONPATH=src python tools/create_genesis.py \
        --founders-file founders.txt --treasury-key treasury.json --force

* Default: **10 founders**, 30M split equally (3M each). ``--founders-count``
  changes the expected count; the 30M is still split equally.
* Amounts are in **QSC**. If an amount is given for one entry, give one for
  every entry and make them total 30M.
* A 128-hex value is treated as an address; use ``pk:<hex>`` or
  ``{"pk": "<hex>"}`` for a 64-byte SLH-DSA public key.
* Imported keys are recorded as ``imported`` and their secret keys are **not**
  copied into the output file.
* On mainnet the treasury scheme must be ``slh_dsa_sha2_256s``; testnet accepts
  its daily scheme (``ml_dsa_44``).

The genesis transfer is signed by one treasury key. If the foundation wants a
multisig treasury, move the 10M treasury into the multisig immediately after
genesis (that movement is an ordinary on-chain transaction).

Testnet uses the same 40M/60M split (treasury-only genesis, no founder
transfer) with the daily ML-DSA-44 scheme; mainnet uses the critical
SLH-DSA-SHA2-256s tier.

.. warning::

   Changing the genesis allocation or the emission curve is a new chain /
   hard fork. It cannot be applied by a remote configuration update.
