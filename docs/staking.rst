.. _staking:

Bonded staking and slashing
===========================

Phase 2 adds bonded finality on top of the keyring vote path. The defaults are
conservative and configurable:

* minimum finality stake: ``pos.min_stake_at(height)`` (**1,000 QSC** below
  height 4,800, **100,000 QSC** from height 4,800)
* unbonding: **14 days** at the 60-second target (``stake_unbonding_blocks``,
  default 20,160 blocks)
* equivocation slashing: **100%** of bonded and unbonding stake
* activation: ``config.dev.stake_activation_height`` (set a future height for a
  coordinated hard fork; it is 0 in this development tree)

Bonding
-------
``StakeTransaction`` moves coins from an address's balance into its
``staked_balance``. Stake, unstake and withdraw signatures include the genesis
header hash so they cannot be replayed on another chain. Keyring validators should stake from the address derived
from their finality public key, because that is the address used to weight
votes. ``UnstakeTransaction`` moves stake into ``unbonding_balance`` and records
an unlock height; ``WithdrawStakeTransaction`` can move the unbonded amount back
to spendable balance only after that height. One unbonding batch is allowed per
address at a time.

The two-mode reward ``pending_reward`` pool is separate from bonded stake and is
not cleared by unstaking or withdrawing. Unstake and withdraw only move
``staked_balance`` / ``unbonding_balance``; the pending pool is reduced only when
it is converted into stake — by the automatic Mode-2-to-Mode-1 promotion or by a
``StakeTransaction`` carrying a ``pending_flush``.

Delegation
----------
``DelegateTransaction`` names a registered, active validator and an amount. The
amount leaves the delegator's spendable balance and becomes the delegator's own
``staked_balance``; the coin never moves to the validator's account. What the
chain records in the delegation book (``core/delegation.py``, committed under a
reserved state-tree leaf) is the attribution: whose weight that stake backs.
``UndelegateTransaction`` removes the attribution and takes the stake back.

* Self-delegation is refused. It is what ``StakeTransaction`` does, and counting
  it twice would inflate the weight for free.
* A validator's consensus weight is its own stake, minus the stake it delegated
  out, plus the stake delegated to it, in proposer selection, block validation
  and the finality quorum. Each coin counts once: the principal a validator
  delegates to another validator already backs that validator. Entry into the
  set stays an own-bond rule: ``MIN_STAKE`` is checked against the corrected own
  stake, so nobody joins on other people's money.
* The book is capped at ``delegation.MAX_DELEGATIONS`` (1024) entries, because
  every entry is a coinbase recipient and costs a state proof per block.
* ``UndelegateTransaction`` moves the amount into ``unbonding_balance`` and
  starts the same 14-day unbonding as ``UnstakeTransaction``, with the same
  one-request-per-account rule. ``UnstakeTransaction`` refuses to move stake that
  is delegated out, so a delegation cannot release coin faster than a
  self-unstake.
* Slashing burns the offender's own bonded and unbonding stake. Delegated
  principal is staked on the delegators' own accounts, so it is not slashed:
  delegators lose only the rewards they would have earned. A slash also drops the
  offender's own outgoing delegations from the book.
* The liveness penalty is charged from the validator's own stake and unbonding
  balance, never from delegated principal.
* Both effects are pure functions of a historical state root, so any node can
  recompute the weight and the reward split for any block and reject a coinbase
  that differs.

A validator's attester share is split into a protocol commission,
``pos.DELEGATION_COMMISSION_BPS`` (10%), which the validator keeps, and the rest,
paid pro rata to its delegators as additional coinbase entries. Rounding dust
stays with the validator, so the split is a closed sum. The commission is a
consensus constant rather than a per-validator setting, because every node must
compute the same coinbase.

``GetStakingInfo`` reports ``delegated_in`` and ``delegated_out`` for an address.
There is no ``qsc-cli`` command for either transaction yet; build them from the
Python API, as with validator exit.

Finality weight
---------------
The finality quorum is two thirds of the sum of each validator's own
``staked_balance``, minus the stake it delegated out and plus the stake
delegated to it, in the voted block's state root, counting only keyring
validators whose own stake is at least the minimum.
Using the historical root means later unstaking cannot change an earlier block's
quorum. A keyring with no eligible stake falls back to the phase-1 key-count
quorum, so existing keyring-only deployments keep working. Unbonding balances
do not count toward finality weight.

Slashing
--------
A validator that signs two different header hashes at one height produces
equivocation evidence. ``SlashTransaction`` carries the two signed votes and the
exact bonded/unbonded amounts; validation verifies both signatures, the
conflicting hashes and the amounts, then burns the stake. Slash transactions
carry zero fee and are exempt from the base-fee floor, so evidence cannot be
priced out of a block. A running validator node submits the evidence
automatically when it detects equivocation and retries after restarts;
observers can also submit it. Slashing is deterministic and reverts with the
block.

Because phase 2 uses bonded stake rather than the phase-1 trusted key set, a
validator's finality key must be a PQ key supported by the address encoding
(SLH-DSA or ML-DSA); ed25519 keyring entries remain usable for phase-1
key-count finality but have no stake weight.

Liveness penalty
----------------
A validator pays for each height it was the round-0 proposer for and did not
produce. ``PenalizeLivenessTransaction`` carries no evidence: every header
records who signed and in which round, so any node recomputes the missed count
from the parent chain and rejects a charge whose numbers differ.

* ``pos.liveness_penalty`` charges 10% of the height-aware floor: 100 QSC per
  missed height below height 4,800 and 10,000 QSC from height 4,800, capped at
  what the account holds. Ten misses exhaust a whole bond.
* The charge comes from the validator's own stake first, then its unbonding
  balance. Delegated principal is untouched.
* A validator is charged at most once per
  ``pos.LIVENESS_PENALTY_INTERVAL_BLOCKS`` (288) window, so the same missed
  heights cannot be burned twice.
* The transaction must carry ``fee == 0`` and counts against the two-zero-fee
  transaction budget for a block.
* From block 1,200, a charge that takes the bond below the 50% eviction buffer
  (``pos.LIVENESS_EVICTION_BUFFER_BPS`` = 5000) also deregisters the key at that
  block: it leaves the registry for good, frees its IP and needs a new key to
  return. Below height 4,800 the buffer is 500 QSC; from height 4,800 it is
  50,000 QSC. A voluntary unstake is not an eviction. See
  ``docs/attesters.rst``, *Eviction: a key that stops signing*.

API
---
``PublicAPI.GetStakingInfo`` returns the staking parameters, finalized height
and, when an address is supplied, its bonded/unbonding balances, unbonding
height and the two-mode ``pending_reward`` pool. ``GetAddressState`` also
carries the bonded/unbonding fields (but not the pending pool).

CLI
---
The local wallet CLI creates and pushes the transactions; it reads the account
nonce from the node and uses the normal OTS-index handling::

    qsc-cli tx_stake --src q... --amount 10000 --fee 0.000001
    qsc-cli tx_unstake --src q... --amount 10000 --fee 0.000001
    qsc-cli tx_withdraw_stake --src q... --amount 10000 --fee 0.000001

The unbonding height is printed by the node and must elapse before the withdraw
command can succeed. Slash evidence is normally submitted automatically by the
equivocating validator's peers; ``SlashTransaction`` can also be pushed through
the normal transaction API.

Operational notes
-----------------
Activation, minimum stake and unbonding length are consensus parameters; agree
on them before a hard fork. Stake/unstake/withdraw/slash transactions travel
over P2P as ``FINALITY`` transaction messages and are accepted through the
normal push-transaction API. There is no burn of the max-supply counter:
burned stake is removed from the account. Slash transactions pay no fee, so the
full bonded and unbonded amount is destroyed.
