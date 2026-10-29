.. _finality:

Finality
========

QSC has two finality paths: threshold-signed network-manifest checkpoints
(operator cadence) and, as a phase-1 step toward bonded finality, signed
attestation votes from the manifest keyring.

Attestation votes (phase 1)
---------------------------
* The validator set is the manifest keyring (``--manifest-keyring``); the quorum
  is ``ceil(2N/3)`` distinct valid keys.
* A validator node runs with ``--finality-key key.json`` (``key_id``,
  ``algorithm``, ``secret_key``, and ``public_key`` for ML-DSA); the key must
  match the keyring and the file must be mode ``0600``.
* Each vote signs
  ``QSC-FINALITY-VOTE-V1 || genesis_header_hash || height || headerhash``.
  Binding the genesis hash prevents replaying votes on another chain. Nodes
  without a signing key still collect votes.
* A height becomes final only when the matching mainchain block has quorum; the
  certificate is persisted in ``<qsc_dir>/finality.json`` and
  ``ChainManager.set_finalized`` refuses conflicting or unknown blocks.
* Stake weights are read from the **state root of the voted block**, not the
  current tip, so later unstaking cannot change an earlier block's quorum.
* Equivocating keys are excluded immediately and persisted in the finality
  file; a restart cannot put them back into the quorum.
* Pending-vote and stake-weight caches are bounded, malformed hashes are
  rejected, and vote history older than the finalized height (or the 100-block
  window) is pruned.
* Signed equivocation evidence is persisted with the finality state and
  resubmitted automatically after a restart if the stake has not been slashed
  yet. Repeated votes are deduplicated before signature verification, and
  malformed vote messages add peer misbehavior points.
* Votes for heights more than 100 ahead of the local tip are ignored, and votes
  at/below the current finalized height are dropped.
* A validator that signs two different hashes at the same height is treated as
  equivocating: its votes are excluded from that point on. A node only signs a
  new height, so an ordinary same-height reorg does not cause it to sign two
  conflicting hashes.
* Fork recovery refuses to roll back through a finalized height, so a difficulty
  reversal cannot undo an attested checkpoint or quorum vote.

Signed-checkpoint finality
--------------------------

* A checkpoint binds a height to a block header hash and is signed by the
  manifest threshold keys.
* ``ChainManager.finalized_height()`` returns the highest checkpoint height
  that is present on the local mainchain with the matching hash.
* ``ChainManager.add_block`` rejects a block at/below a finalized height that
  conflicts with the finalized block; ``verify_checkpoints`` rejects a
  mainchain that disagrees with a checkpoint.
* ``NodeInfo.finalized_height`` exposes it through ``GetNodeState``.
* ``PublicAPI.GetFinalityCertificate`` returns the finalized height, header
  hash and state root, optionally for a historical finalized height.

Limitations
-----------

* Attestation finality uses a static, permissioned keyring and has no bonds or
  slashing; a compromised quorum can finalize a conflicting chain. Checkpoint
  finality remains the fail-stop rule.
* A node with no checkpoint and no quorum votes has finalized height 0.

Bonded phase 2
--------------
``StakeTransaction``/``UnstakeTransaction``/``WithdrawStakeTransaction`` and
100% equivocation ``SlashTransaction`` add bonded stake, a 14-day unbonding
period and a 10,000 QRL minimum. When eligible bonded stake exists, the finality
quorum is two thirds of that stake; otherwise the phase-1 keyring count quorum
is used. See :ref:`staking`.
