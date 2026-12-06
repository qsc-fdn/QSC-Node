.. _staking:

Bonded staking and slashing
===========================

Phase 2 adds bonded finality on top of the keyring vote path. The defaults are
conservative and configurable:

* minimum finality stake: **10,000 QRL** (``config.dev.finality_min_stake``)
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

Finality weight
---------------
The finality quorum is two thirds of the sum of validator ``staked_balance`` in
the voted block's state root, counting only keyring validators whose stake is at
least the minimum. Using the historical root means later unstaking cannot change
an earlier block's quorum. A keyring with no eligible stake falls back to the phase-1 key-count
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

    qsc_cli tx_stake --src q... --amount 10000 --fee 0.000001
    qsc_cli tx_unstake --src q... --amount 10000 --fee 0.000001
    qsc_cli tx_withdraw_stake --src q... --amount 10000 --fee 0.000001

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
