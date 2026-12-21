=========================
Vote-split recovery fix
=========================

This page describes a finality deadlock, the fix for it, and the tests that
prove the fix.

Problem statement
=================

A network split can put the validators into two groups. Each group is smaller
than the two-thirds quorum. For example, four validators can split 2-2.

The old finality rule allowed a validator to sign one vote per height. The two
groups voted for two different blocks at the same height. Neither group had
enough votes to finalize its block.

When the split healed, the nodes could not recover:

* A node could not vote for the other block at that height. It had already
  signed one vote for that height. A second vote for a different block is
  equivocation.
* The two blocks had the same parent. The fork rule prefers the block with the
  higher hash. But the node with the lower block did not fetch the higher
  block, because sync only requested the next height.
* The side-branch check validated a block against the live tip state. The live
  tip already included the other block at that height. So the valid block was
  rejected.

The height stayed unfinalized. The chain could not move forward.

Fix methods
===========

Two-phase vote with rounds
--------------------------

Finality now uses a prevote step and a precommit step.

* A validator sends one prevote per round for one block at a height.
* A validator sends one precommit per height, and only after it sees prevotes
  for that block from two thirds of the stake.
* A precommit locks the validator on that block.
* A locked validator does not vote for a different block while its lock is
  active. It unlocks only if it sees a two-thirds prevote quorum for the other
  block in a higher round. It then sends a prevote for that block, not a second
  precommit.
* Two different precommits at one height are still equivocation and are
  slashable. Two different prevotes in different rounds are not an offence.

This lets a 2-2 split recover. No side reaches a prevote quorum in round 0, so
no validator locks. In the next round, each validator can prevote again for
the block that the fork rule selected.

The round number comes from the parent block timestamp, the protocol voting
interval (`pos.VOTE_ROUND_INTERVAL_SECONDS`), and the round grace period. All
nodes compute the same round for a height when their clocks are synchronized.
The interval is a protocol constant, not a local node setting.

Wire format
-----------

``FinalityVote`` in ``src/qsc/protos/qsclegacy.proto`` has two new fields:

* ``phase = 7``: ``0`` is a precommit, ``1`` is a prevote.
* ``round = 8``: the voting round.

Prevotes use a separate signature domain, ``QSC-FINALITY-PREVOTE-V1``. The
signed message includes the round number. A precommit keeps the original
``QSC-FINALITY-VOTE-V1`` domain and has no round in its message.

Vote persistence
----------------

``ChainManager`` now saves ``last_vote_round`` with the last vote height and
hash. On restart, the node restores the lock at that round.

Same-height sync and side-branch check
--------------------------------------

* When a peer reports the same tip height with a higher block hash, the node
  requests that block.
* ``P2PFactory`` accepts a fetch for a block at the current tip height.
* ``Block`` checks a side-branch block against the committed state of its
  parent, not the live tip state.

Compatibility
-------------

The new vote rounds are gated by ``pos.VOTE_ROUNDS_ACTIVATION_HEIGHT``. It is
``7150`` for the current live chain. Below that height validators use the old
single precommit vote, and prevotes are rejected. Every node must run the new
build before height 7,150.

This is a consensus change. Old nodes do not read ``phase`` and ``round``.
They also cannot verify prevote signatures. Do not run old and new nodes
together on one network across the activation height. A live network must set a
future height and upgrade all validators before that height.

Test methods
============

Unit test
---------

``tests/core/test_VoteRounds.py`` tests one case with four validators:

1. Validators 0 and 1 prevote block A. Validators 2 and 3 prevote block B.
   The result is a 2-2 prevote split.
2. The test checks that no validator locks and no precommit is recorded.
3. After one interval, validator 0 prevotes block B in the next round.
4. The test checks that validators 2 and 3 precommit block B and finalize it.

Run it with::

    .venv/Scripts/python.exe -m pytest tests/core/test_VoteRounds.py -q

Devnet harness
--------------

``tools/vote_split_devnet.py`` starts a local devnet with N validators. Each
ordered pair of validators has its own TCP proxy. The test can cut and restore
any link, so it can make any partition or restart.

For each scenario, the test checks two points:

* Two groups produced different blocks at the split height.
* After the split heals, all nodes finalize the same block hash past the split
  height. The test reads this with the ``GetFinalityCertificate`` API.

Scenarios:

* ``balanced``: cut the network in two halves until both halves make a block.
* ``balanced_long``: the same, but hold the split for 25 seconds.
* ``balanced_restart``: the balanced split, and restart one node on each side.
* ``balanced_twice``: two balanced splits in a row.
* ``minority``: isolate the largest minority group that keeps the majority at
  quorum.
* ``minority_restart``: the minority split, and restart the isolated nodes.
* ``restart_voter``: stop one node for 5 seconds, then restart it.
* ``quorum_loss``: stop enough nodes to remove the quorum for 8 seconds.
* ``short_partition``: cut the network until one side makes a block, then heal.

The balanced split cuts the nodes into ``count // 2`` against the rest. The
minority split cuts one node for 4 and 5 nodes, and two nodes for 6 and 7
nodes.

Run one scenario on one node count::

    .venv/Scripts/python.exe tools/vote_split_devnet.py \
        --repo C:/Project/QSC/QSC_node --nodes 5 --scenario balanced run

Run all scenarios on several node counts::

    .venv/Scripts/python.exe tools/vote_split_devnet.py \
        --repo C:/Project/QSC/QSC_node --nodes 5,6,7 --scenario all run

Results
-------

* 4 nodes: all 9 scenarios passed. A final recheck of ``balanced`` passed.
* 5, 6 and 7 nodes: all 27 runs passed (9 scenarios each).
* Every run had different blocks at the split height, and all nodes finalized
  the same hash past the split.

Known limits
------------

* The unlock path has a unit test: a locked validator sends no second precommit
  at the same height, then unlocks on a higher-round prevote quorum. No devnet
  scenario makes all validators lock on a losing block.
* No test runs old and new nodes together. The change needs an all-at-once
  upgrade.
* Tests that use ``ChainManager.load`` need the session fixture in
  ``tests/conftest.py``. It runs only under ``pytest``. Under ``unittest`` the
  tests fail with ``Genesis state root mismatch``.
* On Windows, tests that keep a LevelDB state open can fail in ``set_qrl_dir``
  cleanup with ``PermissionError``. This is a test cleanup issue, not a result
  of this change.
