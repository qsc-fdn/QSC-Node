.. _consensus-spec:

Consensus specification (draft)
===============================

This page writes down the rules that every node must apply in the same way.
It is a map of the code, not a replacement for it: when this text and the code
disagree, the code is the rule and this page is the bug. Each section names the
module that owns the rule.

Status: draft, 12 December 2026. The audit finding L-06 asked for a written
specification; this is the first version.

Terms
-----

**Height** is the block number. **Tip** is the block a node treats as the head
of its main chain. **Parent** is the block a new block builds on. **State root**
is the 32-byte commitment to the account state after a block. **Activation
height** is the first height at which a rule applies; below it the old rule
applies.

Chain identity
--------------

* ``chain_id = genesis_prev_headerhash || genesis_header_hash``
  (``qsc.core.chainid``).
* Every signature domain includes the chain ID: transactions, proposer
  signatures, finality votes and attestations. A signature from another chain
  does not verify here.
* ``chain_id_activation_height`` switches from the legacy constant to the ID
  derived from the loaded genesis block. The value is committed in the upgrade
  schedule (``qsc.core.upgrades``) and a node whose local configuration
  disagrees refuses to start.

Block validity
--------------

A block is valid only if all of these hold (``qsc.core.Block``):

1. Its parent is known and the parent/child fields agree.
2. Its timestamp is greater than the median of the last 11 ancestor timestamps
   (median-time-past), from ``pos.HARDENING_ACTIVATION_HEIGHT``.
3. Its proposer signature verifies under the key selected for that height and
   proposal round, against the validator registry committed at the parent
   (``ChainManager.validate_block_proposer``).
4. Its finality certificate, if the height requires one, proves two thirds of
   the parent's bonded stake signed the parent hash
   (``ChainManager.validate_pos_certificate``).
5. It has at least one transaction and exactly one coinbase.
6. Its transactions pass validation (below), the base fee is correct, and the
   zero-fee budget is not exceeded.
7. Its coinbase payout matches the protocol reward distribution
   (``ChainManager.validate_expected_coinbase_rewards``).
8. Its header commits the correct merkle root, state root, fee reward and
   total supply.
9. Its signature-check count is at most ``pos.MAX_BLOCK_SIGNATURE_CHECKS``
   from ``pos.SIGNATURE_BUDGET_ACTIVATION_HEIGHT``. The count is one per
   transaction signature -- a slash checks two, so it counts two -- plus one
   per certificate signer and attester.
10. Its serialized size is within the configured block-size limit.

``Block.validate_admission`` holds checks 1 to 4. ``ChainManager.add_block``
runs it for every caller, so a new entry point cannot skip the header rules.
Checks 5 to 9 run in ``Block.validate`` and again, as state is applied, in
``ChainManager._apply_state_changes``.

Transaction validity
--------------------

A transaction is valid only if all of these hold (``qsc.core.txs``):

* The signature scheme is named in the envelope and the scheme is not retired
  at that height (``qsc.core.policy``, ``qsc.crypto.slhdsa``).
* The signature covers the signed digest, which binds the chain ID, the
  transaction type and the nonce.
* The one-time-signature index is unused, and the key is not from the reserved
  sweep region.
* The sender state exists, the nonce is the next one, and the signature
  verifies.
* The fee is at least the base fee (except the transaction types that the
  protocol exempts: coinbase, slash, registration and other zero-fee types).
* The sender has enough spendable balance. Staked and unbonding balances are
  not spendable.
* A zero-fee transaction counts against ``pos.MAX_FREE_TXS_PER_BLOCK``.

Staking and the registry
------------------------

* A validator posts ``pos.REGISTRATION_BOND`` (which is ``pos.min_stake_at(height)``:
  1,000 QSC below 4,800, 100,000 QSC from 4,800). A
  free attester registers with no bond and carries zero consensus weight.
  Between ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` and
  ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT`` it must hold
  ``pos.ATTESTER_MIN_STAKE`` of its own; from the second height it needs no
  stake again (``pos.attester_stake_required``).
* A bonded key is eligible to propose while its staked balance is at least
  ``pos.min_stake_at(height)``.
* Consensus weight is ``own stake - stake delegated out + stake delegated in``
  (``pos.delegated_weight``). Each coin counts once, and the bond filter uses
  the own stake. The rule applies from
  ``pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT``.
* ``tx_unstake`` moves stake to the unbonding balance; ``tx_withdraw_stake``
  pays it after ``EXIT_DELAY_BLOCKS``.
* A missed proposer slot costs ``pos.LIVENESS_PENALTY_PER_MISS`` from the
  validator's own stake, once per liveness window. From
  ``pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT`` a named reporter receives a
  capped share of the charge (``pos.liveness_reporter_reward``); the rest is
  burned.
* A slash burns bonded and unbonding stake, drops the offender's delegations
  and tombstones the key. Since ``pos.SLASH_REPORTER_ACTIVATION_HEIGHT`` a
  named reporter receives a capped share of the burn
  (``pos.slash_reporter_reward``).
* From ``pos.EVICTION_ACTIVATION_HEIGHT`` a free attester that misses more
  than ``pos.ATTESTER_EVICTION_MISS_BPS`` of its drawn slots in a window is
  deregistered, and a validator whose liveness charges take its stake below the
  50% eviction buffer (``pos.LIVENESS_EVICTION_BUFFER_BPS``) is deregistered. A
  voluntary unstake is not an eviction.

Proposer selection
------------------

* The proposer is drawn by stake weight from bonded registry entries.
* The draw seed is ``pos.epoch_seed_for``: the hash of an ancestor at least
  ``pos.EPOCH_SEED_DELAY`` blocks below the height, in the epoch that holds the
  height. The parent hash is not part of the seed from
  ``pos.HARDENING_ACTIVATION_HEIGHT``, so a proposer cannot grind the next
  slot by choosing among candidate parents.
* The walk to the anchor covers the full gap, and from
  ``pos.EVICTION_ACTIVATION_HEIGHT`` it follows the parent branch. A branch
  that cannot reach its anchor gets no seed instead of the canonical one.
* The draw is ordered by key id and weighted by stake. Every node computes the
  same result for the same height, seed and registry.

Finality
--------

* A certificate is a set of signatures over
  ``QSC-FINALITY-VOTE-V1 || chain_id || height || headerhash``.
* Finality is a two-step vote. A validator first casts a prevote for one block
  in a round. Once it sees prevotes for a block from two thirds of the stake,
  it locks on that block and casts one precommit for it. A validator may prevote
  again in a later round while it is not locked, or after a higher-round
  two-thirds prevote quorum unlocks it. Two distinct precommits at one height
  are equivocation and are slashable without reading local block storage.
  Certificates are built from precommits; fork choice uses committed
  certificates. The prevote/precommit rule is gated by
  ``pos.VOTE_ROUNDS_ACTIVATION_HEIGHT`` (``7150`` for the current live chain;
  below it the old single precommit vote applies).
* The quorum is two thirds of the bonded stake at the parent's committed
  state root. Above ``pos.CERTIFICATE_COMMITTEE_THRESHOLD`` the signer set is a
  deterministic sample of ``pos.CERTIFICATE_COMMITTEE_SIZE`` drawn with the
  same epoch seed.
* A free attester is drawn only if it holds ``pos.ATTESTER_MIN_STAKE`` from
  ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` until
  ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``; from that height any active
  key below the bond is drawn. Its share is paid to its spendable balance, so
  a reward never stakes it into the proposer set.
* A block at height H carries the certificate that finalises H-1 from
  ``pos.CERTIFICATE_ACTIVATION_HEIGHT``.
* A branch at or below the finalized height is refused. Checkpoints fail
  closed.

Fork choice and rollback
------------------------

* A node accepts a side branch only if it wins the chain rule, and it never
  rolls back below the finalized height.
* From ``pos.EVICTION_ACTIVATION_HEIGHT`` the chain rule scores a branch from
  the certificates committed in its blocks (``ChainManager._committed_votes``),
  not from the votes this node happened to receive. Every node therefore
  derives the same head from the same chain.
* On a rollback the node restores the state root committed by the new parent
  instead of inverting changes arithmetically. This applies to balances, the
  validator registry, the delegation book and the liveness counters.
* From ``pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT`` (19,230), a sibling at the
  current unfinalized height with more local prevote support wins the fork
  choice tie-break when no precommit wins. This helps resolve a 3-2 prevote
  split. It does not change block validity, but validators on mixed builds can
  pick different siblings during a split. Run one build on all validators.

Activation heights
------------------

All of these are protocol constants in ``qsc/core/pos.py`` unless noted.
Changing one is a hard fork and needs a published height. One more rule sits
outside that file: ``qsc/core/txs/Transaction.py`` sets
``LEGACY_PAYLOAD_FORK_HEIGHT`` to 1,200. Below that height a block may hold a
transaction whose registration payload was signed in an older shape; at or
above it only the current payload form is valid.

========================================  =========================================
Constant                                  First height
========================================  =========================================
``HARDENING_ACTIVATION_HEIGHT``           0
``REGISTRATION_BOND``                     0 (rule, not a height)
``CERTIFICATE_ACTIVATION_HEIGHT``         2
``EVICTION_ACTIVATION_HEIGHT``            1,200
``AUDIT_FIX_ACTIVATION_HEIGHT``           1,460
``MIN_DELEGATION_ACTIVATION_HEIGHT``      1,460
``DELEGATION_TRIM_ACTIVATION_HEIGHT``     1,460
``SIGNATURE_BUDGET_ACTIVATION_HEIGHT``    1,460
``SLASH_REPORTER_ACTIVATION_HEIGHT``      1,460
``DELEGATED_WEIGHT_ACTIVATION_HEIGHT``    4,800
``ATTESTER_REWARD_ACTIVATION_HEIGHT``     1,460
``LIVENESS_REPORTER_ACTIVATION_HEIGHT``   1,460
``ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``  2,420
``chain_id_activation_height``            configuration, committed in the
                                          upgrade schedule
========================================  =========================================

Changing a rule
---------------

A consensus change is a code change, a test for both sides of the height, a
schedule entry in ``qsc.core.upgrades`` when the on-disk state changes, and a
note in this page. A rule that is switched on by a local setting is a fork
waiting to happen; do not add one.
