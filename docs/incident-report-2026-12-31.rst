Incident report - height 19230 tip split
=========================================

Date: 2026-12-31
Chain: QSC mainnet
Status: open. Chain stopped at height 19230, finalized height 19229.
A code fix is in the working tree. No live node or chain change was made.
Method: ``./qscdeploy health``, ``tools/recover_split.sh`` dry run, public
gRPC queries on all five cloud validators, node logs, and an on-chain
validator registry query.
No node was changed. No transaction was sent.

Summary
-------

At 07:19 UTC the chain split into two valid blocks at height 19230. Three
validators followed one block and two followed the other. Finality needs four
of the five bonded validators, so neither block can get a certificate. The
chain cannot build block 19231.

This is the same class of race as the VS-03 finding in ``audit-report.rst``.
The earlier fix stops a slow proposer from broadcasting its own stale block.
It does not remove that block from its chain, and peers still download it.

Active validator set at the time
--------------------------------

The on-chain registry has 7 entries. Five are bonded validators with
100,000 QSC each. The bonded stake is 500,000 QSC, so the finality threshold
is 333,333.33 QSC. That is 4 votes of 5.

* Bonded validators (5): ``validator-e``, ``validator-f``, ``validator-b``,
  ``validator-tencent``, ``validator-aws``.
* ``attester-1`` has zero stake and no vote weight.
* ``validator-a`` is retired. Its key ID is in ``retired_key_ids`` and it has
  no registry entry. The local ``node-a`` still holds the old config, but it
  has ``mining_enabled: false``, was not running, and did not take part in
  this incident.
* No registered validator is slashed. ``validator-e`` and ``validator-f``
  carry old ``slashed_height`` values (3117 and 3118) from a past slash and
  reinstatement. Both are active now.

Timeline (UTC)
--------------

* 07:19:07 - Block #19229 is the parent block. ``validator-b`` is slow: it
  takes about 8 s to add this block.
* 07:19:17 - Round-0 slot for #19230. ``validator-b`` is the round-0 proposer.
  It creates its proposal with this timestamp.
* 07:19:27 - Round-1 start. Time is parent timestamp + 60 s interval + 10 s
  round-boundary grace.
* 07:19:28 - ``validator-aws`` is the round-1 proposer. It creates a valid
  round-1 block for #19230.
* 07:19:29 - ``validator-b`` finishes its #19230 proposal, about 12 s after
  the slot. It logs ``Not broadcasting stale local proposal for #19230``.
  The block is already in its chain, so its peer status shows the new tip.
  Peers download the block from ``validator-b``.
* 07:19:29 to 07:19:30 - Both blocks reach the nodes within about 1 s, in
  different orders.
* 07:19:41 to 07:19:54 - Fork recovery runs on each node. It keeps the block
  that already has more support.

The two blocks
--------------

* ``4d8e23ec…`` - round 0, timestamp 1798701557 (07:19:17 UTC), proposer
  ``validator-b``. Nodes on it: ``validator-e``, ``tencent-node``,
  ``aws-node``.
* ``18b5c2c5…`` - round 1, timestamp 1798701568 (07:19:28 UTC), proposer
  ``validator-aws``. Nodes on it: ``validator-f``, ``validator-b``.

Both blocks are valid. Each one is signed by the proposer for its own round.

Vote split and deadlock
-----------------------

* ``4d8e23ec…`` has 3 votes: 300,000 QSC.
* ``18b5c2c5…`` has 2 votes: 200,000 QSC.
* Finality needs more than 333,333.33 QSC (4 of 5 validators).
* Neither block reaches a prevote quorum. Without a prevote quorum there is
  no precommit and no finality certificate.
* Fork choice compares finality support. With no certificate on either side,
  no node has a reason to switch. Finality stayed at 19229.

Root cause
----------

``validator-b`` is the round-0 proposer for #19230, but it is too slow. It
needs about 8 to 12 s to add a block. The protocol allows round 1 to start
10 s after the round-0 slot. So ``validator-aws`` legitimately proposed a
round-1 block before the round-0 block reached the network.

Why the earlier fix did not prevent it
--------------------------------------

The VS-03 fix adds a stale-round check in ``Miner._proposal_stale`` and
checks it in ``BlockProcessor.pre_block_logic`` and ``broadcast_block``. For
this incident:

1. The check stopped ``validator-b`` from broadcasting its stale block. The
   log line ``Not broadcasting stale local proposal`` proves this.
2. The block was already in ``validator-b``'s chain. Peer status advertises
   the chain tip hash, so other nodes saw the hash and downloaded the block
   from ``validator-b``.
3. Peers do not reject a late round-0 block. A block from any valid round is
   valid, so they add it and vote for it if it arrives first.
4. The 10 s grace is shorter than the worst block time on ``validator-b``.
5. The finality split recovery from height 10,950 handles a 2-2 precommit
   split. A 3-2 prevote split with no quorum is a different case, so that
   recovery cannot run.

Earlier race symptoms in the same day
-------------------------------------

The same pattern appeared repeatedly on 2026-12-31 before this deadlock:
``Not broadcasting stale local proposal`` and ``Triggered Fork Recovery`` at
heights around 18872, 18911, 18931-18933, 18989, 19068, 19109-19110, 19147,
19189, 19210, 19218 and 19225. Those times recovered because one block got 4
votes. At 19230 the votes split 3-2 and stayed there.

Impact
------

* No block can finalize past height 19229.
* No new block can be built on height 19230, because no proposer can include
  a finality certificate.
* Transactions and staking operations stop on the live chain until recovery.

Contributing host condition
---------------------------

``validator-b`` runs on an Oracle free-tier host with about 945 MB RAM and
swap in use (about 649 MB). Its container is ``qsc-node-b``. The host is
frequently slower than other validators. Check CPU throttling, swap pressure
and disk I/O before the node is put back into service.

Recovery
--------

Run ``./qscdeploy recover --yes`` from ``QSC_deploy``. The tool compares
height and tip hash on every node and resets the nodes that are on the losing
block to the quorum finalized block 19229.

At the time of this report:

* All five cloud validators report height 19230 and finalized 19229.
* A direct SSH probe to ``tencent-node`` answers, but the ``recover`` dry run
  reported only 4 of 7 nodes answering. Recheck the dry run before running
  recovery. It needs at least 5 nodes to report state.
* The local nodes ``validator-a`` and ``attester-1`` are down. They do not
  hold bonded stake and do not count toward the quorum.

Recommended fixes
-----------------

1. Liveness and safety: make a late round-0 block stale on every node once
   round 1 has started. Do not add it, do not advertise it in peer status,
   and do not serve it. Alternatively, reject a round-0 block that arrives
   after the round-1 boundary. Test a slow round-0 proposer whose block
   arrives just after round 1 starts, on a live-like multi-node test.
2. Timing: raise ``ROUND_BOUNDARY_GRACE_SECONDS`` (now 10 s) or make it
   cover the slowest expected validator time. This is a protocol constant,
   so every node must run the same build.
3. Host: make ``validator-b`` faster, or move it to a host with more memory
   and free CPU. Remove swap pressure.
4. Margin: the quorum is 4 of 5 bonded validators, so one slow or split
   validator can deadlock finality. Add bonded validators or improve the
   slow host before relying on the live network again.
5. Recovery: check that the split recovery works for a 3-2 prevote split
   with no quorum, not only for a 2-2 precommit split.

Code fix in the working tree
----------------------------

The fixes for items 1, 2 and 5 start at
``pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT`` = 19,230. Every node must run the
new build before recovery restarts the chain at height 19,230.

* Round 1 now starts 30 s after the round-0 slot (was 10 s). This covers the
  slow block time on ``validator-b``. Historical heights keep the old 10 s
  grace so replay stays the same.
* A live block that arrives after its proposal round ends is rejected for
  any round, not only round 0. This applies to gossip, the block processor and
  one-block live downloads. A historical sync block is not rejected by this
  check. The peer is not penalized for a stale block.
* A stale local proposal is not broadcast. The proposer also rolls its
  unfinalized tip back to the parent, so peer status no longer advertises the
  stale block.
* Fork choice uses local prevote support when two siblings at the current
  unfinalized height have equal precommit support. A node that receives a
  prevote for the sibling with more support moves to that sibling. This gives
  a 3-2 prevote split a way to move and form a quorum in the next round.
* ``tests/core/test_Incident19230.py`` covers the new grace, late round-0
  rejection, stale tip removal, the 3-2 prevote move and the activation
  boundary. The focused regression run passed.
* The local 4-node and 5-node devnet tests ``slow_round0`` delay a round-0
  proposal by 4 s past the round-1 boundary. The chain moved to the round-1
  block and all nodes finalized the same hash past the target height. Both
  tests passed with ``tools/vote_split_devnet.py`` and
  ``tests/integration/test_devnet_regression.py``.
* The 5-node devnet test ``slow_round0_and_1`` delays rounds 0 and 1. Round 2
  produced the block and all nodes finalized the same hash past the target
  height. The test passed.

Remaining operator work:

* Apply item 3 to ``validator-b``. Check CPU throttling, swap pressure and
  disk I/O. Free memory before the node serves again.
* Apply item 4. Add bonded validators or improve the slow host to increase
  the finality margin.
* Confirm the recovery dry run sees at least 5 nodes. Run recovery with the
  new build on all nodes. Then confirm height 19,230 and 19,231 finalize on
  one tip.

References
----------

* ``docs/audit-report.rst`` - VS-03 stale local proposal race, LC-01 round-0
  timing, LC-03 retired ``validator-a``.
* ``docs/vote-split-fix.rst`` - earlier vote-split analysis.
* ``src/qsc/core/Miner.py`` - ``_current_round``, ``_proposal_slot``,
  ``_proposal_stale``, ``_submit_pos_block``.
* ``src/qsc/core/pos.py`` - ``ROUND_BOUNDARY_GRACE_SECONDS``,
  ``ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT``.
* ``src/qsc/core/node.py`` - ``pre_block_logic``, ``broadcast_block``.
* ``src/qsc/core/ChainManager.py`` - fork recovery and fork choice.
* ``src/qsc/core/finality.py`` - prevote, precommit support and finality.
* ``QSC_deploy/tools/recover_split.sh`` - split recovery script.
* ``tests/core/test_Incident19230.py`` - regression tests for this incident.
