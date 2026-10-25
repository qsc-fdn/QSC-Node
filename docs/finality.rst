.. _finality:

Finality
========

QSC derives finality from the threshold-signed network manifest checkpoints.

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

Limitations
-----------

* Finality cadence is the checkpoint cadence (operator/signers), not per-block.
* It is a fail-stop safety rule, not a bonded consensus protocol: there is no
  slashing or validator set yet.
* A node that never obtains a signed checkpoint has finalized height 0.

Next
----

Bonded stakeholder/validator attestations over checkpoints (Decred-style
PoW+PoS or Casper-FFG-like) for per-epoch finality, slashing and fast
confirmations.
