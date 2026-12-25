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
* A locked validator does not precommit a different block at the same height.
  It prevotes the locked block. It unlocks when it sees a two-thirds prevote
  quorum for another block in a higher round. After it unlocks it can prevote
  that block, but it never sends a second precommit.
* When precommits exist at an unfinalized height, the chain follows the block
  with the most precommit support. A sibling with more precommit support wins
  fork choice. Its block and precommit are sent to peers again while locked.
  This makes the chain finish the only block that can still reach a precommit
  quorum.
* Two different precommits at one height are still equivocation and are
  slashable. Two different prevotes in different rounds are not an offence.

This lets a 2-2 split recover. No side reaches a prevote quorum in round 0, so
no validator locks. In the next round, each validator can prevote again for
the block that the fork rule selected.

It also lets a network recover when more than one third of the stake is locked
on the block that lost fork choice. Those validators cannot precommit the other
block. The other validators move to the locked block, which then gets the
prevote quorum and the precommits it needs to finalize.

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

``tests/core/test_VoteRounds.py`` tests vote rounds, locks and unlock rules:

* A 2-2 prevote split with four validators locks nobody, and the next round
  recovers and finalizes block B.
* A validator sends one prevote per round for one block. A second prevote for
  another block in the same round is rejected. A repeated prevote for the same
  round and hash is not sent again.
* A locked validator prevotes its locked block. It unlocks only on a higher
  round prevote quorum for another block. It never sends a second precommit.
* A restart restores the lock, its round and the last vote. The next vote uses
  a round above the restored one.
* ``unfinalized_locked_block`` returns a block only for an unfinalized lock
  above the activation height.
* ``vote_tip`` moves to the block with the most precommit support. It does not
  do this below the activation height.
* The fork rule ignores precommit support below the activation height.

``tests/core/test_SplitPrevention.py`` tests fork choice with precommit
support, ``reconsider_side_block`` refusal cases, strict vote locking and
vote equivocation.

``tests/core/test_qscnode.py`` tests that the node broadcasts a locked block
once per round and stops when the lock clears.

Run them with::

    .venv/Scripts/python.exe -m pytest tests/core/test_VoteRounds.py \
        tests/core/test_SplitPrevention.py tests/core/test_qscnode.py -q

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
* ``split_4_1``: hold four nodes on one block and one node on the other at the
  same height, then heal all links.
* ``minority``: isolate the largest minority group that keeps the majority at
  quorum.
* ``minority_restart``: the minority split, and restart the isolated nodes.
* ``restart_voter``: stop one node for 5 seconds, then restart it.
* ``quorum_loss``: stop enough nodes to remove the quorum for 8 seconds.
* ``sync_after_outage``: stop one node until the others are three blocks
  ahead, then restart it and check that it syncs and finalizes.
* ``short_partition``: cut the network until one side makes a block, then heal.
* ``lock_losing``: lock more than one third of the stake on the block that
  loses fork choice, then heal.
* ``lock_losing_one``: lock one node on the block that loses fork choice, then
  heal.
* ``deadlock_split``: form a real 2-2 precommit split with the higher hash on
  one side, then heal and check recovery.

The balanced split cuts the nodes into ``count // 2`` against the rest. The
minority split cuts one node for 4 and 5 nodes, and two nodes for 6 and 7
nodes.

The lock and deadlock scenarios use the test-only ``QSC_DEVNET_FAULT_LOCK``
hook. The node wraps ``vote_tip`` and signs a precommit for the target block,
so the locked state is the same as after a real lock.

Fresh devnets turn on vote rounds and the 10,950 split and liveness fixes from
genesis. The pytest regression file starts four-node devnets and runs the
split, deadlock, lock, sync and quorum-loss scenarios::

    PYTHONPATH=src:. pytest tests/integration/test_devnet_regression.py -q

Run one scenario on one node count::

    .venv/Scripts/python.exe tools/vote_split_devnet.py \
        --repo C:/Project/QSC/QSC_node --nodes 5 --scenario balanced run

Run all scenarios on several node counts::

    .venv/Scripts/python.exe tools/vote_split_devnet.py \
        --repo C:/Project/QSC/QSC_node --nodes 5,6,7 --scenario all run

Results
-------

* 4 nodes: all 12 scenarios passed, including ``lock_losing`` and
  ``lock_losing_one``.
* 5 nodes: all 12 scenarios passed, including ``split_4_1`` and both lock
  scenarios.
* 6 nodes: all 12 scenarios passed, including both lock scenarios.
* 7 nodes: all 12 scenarios passed, including both lock scenarios.
* Every run had different blocks at the split height, and all nodes finalized
  the same hash past the split.
* In ``lock_losing``, the chain did not finalize the higher-hash block. The
  nodes moved back to the locked block and finalized it with 4/5 then 5/5
  votes.
* The 4-node devnet regression file passed split, 2-2 deadlock, losing-block
  lock, sync after outage and quorum loss. In ``deadlock_split`` the two sides
  precommit different blocks and all four nodes recover to the higher hash.

Known limits
------------

* The ``lock_losing``, ``lock_losing_one`` and ``deadlock_split`` devnet
  scenarios inject precommit locks through a test-only fault hook. They test
  recovery after the split exists, not how a split forms from message loss or
  a crash inside one round.
* No test runs old and new nodes together. The change needs an all-at-once
  upgrade.
* Tests that use ``ChainManager.load`` need the session fixture in
  ``tests/conftest.py``. It runs only under ``pytest``. Under ``unittest`` the
  tests fail with ``Genesis state root mismatch``.
* The test helper closes open LevelDB handles before it deletes a temporary
  folder. This works on Windows, Linux and macOS. Key-file checks use POSIX mode
  bits only on non-Windows systems, because Windows does not use POSIX modes.
