Proof-of-Stake production activation
====================================

QSC calls its consensus Bonded Draw Proof-of-Stake (BDPoS): one bond buys one
registry slot, and a stake-weighted draw gives the turn at each height. No vote
elects a producer set.

This page documents how to take the implemented PoS consensus stack to a
production network. The code is complete; production activation is an
operations and security process.

Prerequisites
-------------

* A fixed chain ID and genesis.
* A validator key ceremony producing ML-DSA-44 or SLH-DSA keys.
* A stake deposit transaction per validator.
* A multi-validator public testnet with fault injection.

Activation
----------

PoS is active from genesis; there is no proof-of-work phase to migrate from.
The production configuration is:

.. code-block:: yaml

    pos_enabled: true
    pos_block_interval: 60

PoS is active from block 0. Activation, the minimum bond and the attester share
are protocol constants in ``qsc.core.pos`` (``SIGNED_ACTIVATION_HEIGHT``,
``MIN_STAKE``, ``ATTESTER_FRACTION_BPS``); they are not read from local config
so that two nodes cannot disagree about block validity. The validator set is
seeded into the genesis state root, so it must be finalized before genesis is
committed.

Validators are configured per node:

.. code-block:: yaml

    pos_validators:
      - key_id: validator-0
        address: Q...
        public_key: hex
        algorithm: ml_dsa_44
    pos_proposer_id: validator-0

Each proposer stores only its own secret key in ``pos_proposer_key``; the
public key and algorithm are distributed to every node.

Testnet / mainnet parity
------------------------

The public testnet and the production (mainnet) template share the same
consensus and economic parameters:

* ``pos_enabled`` (``true``; a local mining switch, not a validity rule)
* ``pos_block_interval`` (60 s)
* protocol ``pos.min_stake_at(height)`` (1,000 QSC below height 4,800,
  100,000 QSC from height 4,800) for proposal and finality weight, and
  ``pos.min_delegation_at(height)`` (10 QSC / 1,000 QSC)
* protocol ``ATTESTER_FRACTION_BPS`` (2000 bp / 20%)
* ``stake_activation_height`` (0) and ``stake_unbonding_blocks`` (20,160)
* ``pos.DELEGATION_COMMISSION_BPS`` (1000 bp / 10%) and the delegation book cap
  (``delegation.MAX_DELEGATIONS``, 1024 entries)
* ``max_coin_supply`` (100M), ``supplied_coins`` (40M),
  ``complete_emission_time_span_in_years`` (200) and ``tail_emission_rate``
  (200 bp / 2%)

Only chain identity and network topology differ: the chain ID
(``genesis_prev_headerhash``), ``genesis_timestamp``, the validator key set,
and the P2P/API addresses and ports.

Two-mode reward model
---------------------

Proposers are selected by stake weight among bonded validators, and the
attester pool is split by stake over the same set. Rewards are then allocated
in one of two modes, governed by the protocol bond ``MIN_STAKE``:

* **Mode 1** (``staked >= MIN_STAKE``): the reward is credited to the
  spendable balance immediately, together with any previously accumulated
  pending pool.
* **Mode 2** (``staked < MIN_STAKE``): the reward accumulates in the
  ``pending_reward`` pool; once that pool reaches ``MIN_STAKE`` it is
  auto-staked in full, promoting the address to Mode 1.

Mode 2 covers the proposer's own share while its bond is still being built; it
does **not** grant proposal rights. It does not cover the attester tier: from
``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` an attester share is paid straight to
the spendable balance and is never auto-staked, so a reward alone cannot make a
key a proposer. The mode decision is encoded in the coinbase as
``(credit, payout, stake)`` per recipient plus ``proposer_payout`` /
``proposer_stake`` for the proposer.

The ``pending_reward`` pool is independent of bonded stake. It is not spendable,
and it is **not cleared by unstaking or withdrawing**: ``UnstakeTransaction``
only moves ``staked_balance`` to ``unbonding_balance``, and
``WithdrawStakeTransaction`` only moves ``unbonding_balance`` back to
``balance``. The pool is reduced only when it is converted into stake — either
by the automatic Mode-2-to-Mode-1 promotion, or by a ``StakeTransaction`` whose
``pending_flush`` field claims the accumulated pool while bonding.

Genesis pre-stake
-----------------

To bootstrap a Mode-1 validator set from block 0, genesis accounts can carry a
``staked_balance`` alongside their ``balance``:

.. code-block:: yaml

    genesisBalance:
      - address: <validator-address>
        balance: 100000000000000
        stakedBalance: 100000000000000

``tools/create_genesis.py --stake-file stake.json`` accepts a JSON list of
``{"qaddress": "...", "balance": ..., "staked_balance": ...}`` and regenerates
the genesis with those accounts pre-staked. Enter at least 100,000 QSC if the
new chain will reach height 4,800; the stake is debited from the max-supply
account and an allocation above ``max_coin_supply`` is rejected.

Proposal rounds
---------------

Every height has a round-0 proposer. If that proposer has not produced a block
within the interval after the parent plus ``pos.ROUND_BOUNDARY_GRACE_SECONDS``
(10 s) for propagation, the right to propose moves to the round-1 signer, then
round 2, and so on. The round is a header field (``BlockHeader.round``)
committed in the header hash, so two proposals at one height cannot share an
identity by differing only in their round.

A validating node accepts any round up to ``pos.MAX_PROPOSAL_ROUND`` (64) as
long as the round's own signer signed the block. The order between two blocks at
one height is left to fork choice, not to validity; the rule only stops a silent
proposer from halting the chain.

The cap is finite on purpose: without it any bonded validator could claim a
far-future round and sign a height that is not its turn. The same cap limits the
fallback, because a height whose capped proposer is offline can never be
produced. Pinning one takes every drawn round landing on that validator -- at 64
rounds a three-validator set pins a height with probability (1/3)**65 -- so at
the 60 s interval the horizon is a full hour of silence.

Liveness accounting
-------------------

A validator **misses** a height when it held the round-0 proposal for that
height and the block was signed in a later round. ``pos.missed_proposals()``
counts those heights over the last ``pos.LIVENESS_WINDOW_BLOCKS`` (288) blocks.

The count is **derived from headers, not committed state**. The header records
who signed and which round, and the round-0 proposer is recomputable from the
parent's registry, so every node gets the same answer from the same chain and a
reorg needs no bookkeeping. Only heights that were actually missed need a
proposer recomputation, so an online validator costs a walk over headers and
nothing more.

``GetStakingInfo`` returns ``missed_proposals`` and ``liveness_window_blocks``
for a registered validator, which is what a monitoring job should alert on.

Liveness penalty
----------------

A validator pays for the heights it was scheduled to propose and missed. A
``PenalizeLiveness`` transaction names the offender and states the charge; it
carries **no evidence**, because the evidence is the chain. Every block records
the round it was signed in, so any node with the headers can recompute both the
missed count and the amount, and a transaction whose numbers do not match the
parent chain is rejected. The count is checked against the window ending at the
block's own parent, so a side branch is judged against itself rather than
against whatever is canonical.

* **Price.** ``pos.liveness_penalty`` charges 10% of the height-aware bond per
  missed height (100 QSC below height 4,800, 10,000 QSC from height 4,800),
  capped at what the account holds. Ten misses exhaust a whole bond, which
  removes the validator from the set: being offline for ten of your
  slots is not something a reward-earning validator should survive. The number
  is sized against the reward a miss withholds — at 1% a missed slot cost about
  one block of proposer reward, which is cheaper than turning up.
* **Paid from the validator's own stake**, then a pending unbonding balance.
  Delegated principal is staked on the delegators' own accounts, so a
  delegated validator's downtime never costs other people's coins.
* **Once per window.** ``last_penalized_height`` in the registry entry advances
  to the window end, so the same missed heights cannot be charged twice. The
  next charge is accepted only after ``LIVENESS_PENALTY_INTERVAL_BLOCKS`` (288)
  and counts only the heights after it.
* **Exact revert.** The charge is split in the transaction into the staked part
  and the unbonding part, and the previous cooldown marker is carried too, so
  the revert restores exactly the balances and registry value it took -- the
  state root recomputed on a reorg matches without recomputing the penalty.
* **Free, and budgeted.** Like slashing, the transaction must carry
  ``fee == 0``; it counts against the two-zero-fee-transaction block budget, so
  reporting cannot be used to fill blocks for free.

Activation is ``pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT`` (0), a separate
boundary from the other rules: a node that charged penalties at a different
height would burn stake its peers still hold and diverge at the next state
root.

From block 1,200 (``pos.EVICTION_ACTIVATION_HEIGHT``) a charge that takes the
bond below the 50% eviction buffer (``pos.LIVENESS_EVICTION_BUFFER_BPS``) also
sets ``deregistered_height``. The key
leaves the registry for good instead of sitting below the bond and restaking
later, and its IP is free. Only a charge does that: a voluntary unstake keeps
the entry. See ``docs/attesters.rst``.

Two limits are worth stating plainly. Heights that were **never produced** have
no header and so are not counted -- the rule prices slots that were filled late,
not a chain that stalled. And a validator is only charged if somebody submits the
transaction; there is no automatic charge, which keeps the block-apply path free
of a penalty whose inverse a revert would have to reconstruct.

``GetStakingInfo`` exposes ``missed_proposals`` for a registered validator, which
is what a monitor should alert on; the charge a transaction should claim is
``pos.liveness_penalty(missed, staked + unbonding)``.

Validator exit
--------------

A registered validator leaves the set by signing a ``DeregisterValidator``
transaction with its proposer key. The exit is effective
``pos.EXIT_DELAY_BLOCKS`` (288) blocks after the block that carries it, and the
transaction is accepted from ``pos.DEREGISTRATION_ACTIVATION_HEIGHT`` (0).

* The delay is a protocol constant, not a transaction field: the sender cannot
  choose when the set shrinks, and every node derives the same effective height
  from the same block.
* The registry entry stays committed with a ``deregistered_height`` tombstone.
  The key cannot be registered again, so rejoining requires a new proposer key;
  the registry remains append-only and every historical proposer set stays
  reproducible from the state root.
* Staked funds are untouched. Unbonding stays on the normal
  ``Unstake``/``WithdrawStake`` path, so an exit cannot be used to skip the
  unbonding delay.
* Proposer selection, fork choice and the finality quorum all read the registry
  at a historical state root, so the exit takes effect for every node at exactly
  the same height, and the validator keeps proposing until it does.

Stake delegation
----------------

Delegation lets an account back a registered validator with stake it owns. A
``Delegate`` transaction names a validator and an amount; an ``Undelegate``
transaction takes it back. Both are accepted from
``pos.DELEGATION_ACTIVATION_HEIGHT`` (0): the book starts empty on this chain, so
no older state root or coinbase has to stay compatible.

* **The coin does not move to the validator.** Delegated stake is staked on the
  delegator's own account, so the supply invariant, the slashing rule and the
  unbonding path are exactly what they were before delegation existed. What the
  delegation book (``core/delegation.py``, committed under a reserved leaf like
  the registry) records is the attribution: whose weight the stake backs.
* **Weight.** A validator's consensus weight is its own staked balance, minus
  the principal it delegated to another validator, plus the stake delegated to
  it, in proposer selection, block validation and the finality quorum. Each coin
  counts once: the principal a validator gives away already backs the validator
  that received it. Entry into the set stays an own-bond rule: ``MIN_STAKE`` is
  checked against the corrected own stake, so nobody joins on other people's
  money. From ``pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT`` (height 4,800) the
  corrected rule and the incoming-weight cap apply; below it the older weight
  is kept so committed blocks keep their proposer.
* **Size.** A delegation must be at least ``pos.MIN_DELEGATION`` (10 QSC) from
  ``pos.MIN_DELEGATION_ACTIVATION_HEIGHT``: the book holds 1,024 entries for the
  whole chain, and each entry can become a coinbase entry, so filling it must
  cost real coin.
* **Rewards.** From ``pos.MIN_STAKE_100K_ACTIVATION_HEIGHT`` (height 4,800)
  only the share earned by delegated weight is passed on: the validator keeps
  its own-stake share plus ``pos.DELEGATION_COMMISSION_BPS`` (10%) commission
  on the delegated part, and the rest is paid pro rata to its delegators as
  additional coinbase entries. Older blocks keep the historical split.
  Rounding dust stays with the validator, so the split is a closed sum. The commission is a protocol constant
  rather than a per-validator setting: a validator that could choose it could
  change it after the block was built, and every node must compute the same
  coinbase.
* **Unbonding.** ``Undelegate`` moves the amount into the normal unbonding
  balance with the same delay and the same one-request-per-account rule as
  ``Unstake``, and ``Unstake`` refuses to move stake that is delegated out. A
  delegation therefore cannot release coin faster than a self-unstake.
* **Slashing.** Slashing burns the offender's own staked balance; delegators pay
  only with the rewards they would have earned, because their principal is on
  their own account. A slash also drops the offender's own outgoing delegations
  from the book, so a validator is never left with weight the chain can no
  longer pay for. From ``pos.DELEGATION_TRIM_ACTIVATION_HEIGHT`` it also drops
  the entries that point at the offender: a slashed key never proposes again, and
  the delegators' coin stays staked on their own accounts. A liveness charge that
  burns the stake behind a delegation cuts the same amount from the book, so the
  target's weight never outlives the coin. Losses are not socialised to the delegators, which is a
  deliberate difference from bonded-proof-of-stake chains and should be stated
  to delegators.
* **Determinism.** The book is committed to the state tree, and both effects are
  pure functions of a historical root: any node can recompute the weight and the
  split for any block and reject a coinbase that differs. Before the activation
  height the leaf does not exist, so the state root and the coinbase are
  byte-identical to a pre-delegation node's.

The book is capped at ``delegation.MAX_DELEGATIONS`` (1024) entries, because
every entry is a reward recipient in the coinbase and costs a state proof per
block.

``GetStakingInfo`` reports ``delegated_in`` (stake delegated to this validator)
and ``delegated_out`` (stake this account has delegated). There is no
``qscctl`` command for either transaction yet; they must be built from the
Python API like the exit transaction.

Timelocked payments
-------------------

A payment can be locked until a height, and optionally until a secret is
revealed. Three transactions make up the primitive and all are accepted from
``pos.TIMELOCK_ACTIVATION_HEIGHT`` (0), like the other rules this chain starts
with:

* ``CreateTimelock`` moves ``amount`` from the sender's balance into an escrow
  account and records the conditions. The lock must open **after** the block
  that creates it; a lock that could be released immediately is just a transfer
  with extra steps.
* ``ClaimTimelock`` is signed by the beneficiary and settles from
  ``unlock_height`` up to, but not including, ``refund_height``. If the lock was
  created with ``secret_hash``, the preimage must be supplied: this is the
  conditional half, and with a time bound it is the settlement leg a payment
  channel needs.
* ``RefundTimelock`` is signed by the sender and returns the coin from
  ``refund_height``. ``refund_height`` must be strictly after ``unlock_height``,
  so the beneficiary always has a window in which the claim is the only possible
  spend.

The escrow address is derived from the lock id through the normal address
syntax (a 64-byte account address). That matters twice: the balance is committed
under a normal account, so the escrow coin is part of the state root, and no key
pair is published for it, so no signature can move the coin -- only the claim
and refund rules can. Because the coin sits in an account balance, the supply
accounting and the account encoding are unchanged.

Each lock is committed under its own state-tree leaf, keyed by
``timelock.entry_key(lock_id)`` (a domain-separated hash of the lock id, so a
lock id cannot be aimed at an account's tree key). Creating or settling one lock
therefore rewrites one small leaf instead of re-serialising every outstanding
lock, and the cost of a block does not grow with the number of locks; the
per-entry keys are what a proof of a single lock reads. The local state DB keeps
one row per lock under ``timelock.DB_PREFIX`` for enumeration and snapshot
export, but the rows are not committed, so the root does not depend on them.
Claim and refund transactions carry the record they settle, which is what makes
them exactly revertible: the revert puts the same bytes back without a state
snapshot. The set holds at most ``timelock.MAX_TIMELOCKS`` (1024) outstanding
locks.

Limits: the beneficiary of a lock must sign the claim, so a third party cannot
settle early or late on their behalf, and a lock cannot be partially claimed.
There is no ``qscctl`` command for any of the three transactions yet.

SHA-256 hash-link (from height 12,000)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The ``secret_hash`` digest is length-tagged: 64 bytes is Keccak-512 (the
version-2 rule since the hash-migration fork) and 32 bytes is SHA-256. From
``pos.SHA256_TIMELOCK_ACTIVATION_HEIGHT`` (12,000) a version-2 lock may carry
the 32-byte SHA-256 form, and its claim verifies the secret against SHA-256.
That lets one secret hash-link a QSC lock to a cross-chain HTLC whose other
leg (Ethereum/Garden) verifies SHA-256, which is what QSwap needs. Below
12,000 the rules are unchanged: a version-2 create with a 32-byte digest and
a version-2 claim of one are both rejected, so historical blocks replay as
before, and pre-fork version-1 locks (already 32-byte SHA-256) claim as they
always did. **Rollout: every node must run a build with this change before
height 12,000.** A node on the old build rejects a block containing a
SHA-256 lock or its claim and forks away from upgraded peers; do not create
a SHA-256 lock intended to land before 12,000, as it cannot be mined until
activation.

Checklist
---------

* Every validator has deposited the minimum stake.
* The proposer key file is ``0600`` and never shared.
* The activation parameters are identical on every node.
* Every node runs the pure-PoS consensus; no proof-of-work path remains.
* Validators are monitored for downtime and equivocation.
* A departing validator signs an exit transaction instead of simply being
  stopped, so the set never loses a slot that nothing on chain records.
* Delegators know that the validator's commission is 10% and that slashing burns
  the validator's own bond, not delegated principal.
* A monitoring job alerts on ``missed_proposals`` and submits a
  ``PenalizeLiveness`` transaction, since no charge is automatic.
* An escrow over a timelock has a ``refund_height`` late enough that the
  beneficiary can actually claim inside the window.
* Slashing evidence is broadcast and included in blocks.
* Finality and fork-choice vectors pass on x86-64 and ARM64.

Audit scope
-----------

* Block production and proposer signatures
* Attestation and justification/finalization
* LMD-GHOST fork choice
* Rewards and slashing
* Long-range attack and weak subjectivity
* Validator lifecycle and key rotation
