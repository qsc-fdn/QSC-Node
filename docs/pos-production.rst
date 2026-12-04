Proof-of-Stake production activation
====================================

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
* protocol ``MIN_STAKE`` (10,000 QSC) for proposal and finality weight
* protocol ``ATTESTER_FRACTION_BPS`` (2000 bp / 20%)
* ``stake_activation_height`` (0) and ``stake_unbonding_blocks`` (20,160)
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
does **not** grant proposal rights. The mode decision is encoded in the coinbase as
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
        balance: 10000000000000
        stakedBalance: 10000000000000

``tools/create_genesis.py --stake-file stake.json`` accepts a JSON list of
``{"qaddress": "...", "balance": ..., "staked_balance": ...}`` and regenerates
the genesis with those accounts pre-staked.

Checklist
---------

* Every validator has deposited the minimum stake.
* The proposer key file is ``0600`` and never shared.
* The activation parameters are identical on every node.
* Every node runs the pure-PoS consensus; no proof-of-work path remains.
* Validators are monitored for downtime and equivocation.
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
