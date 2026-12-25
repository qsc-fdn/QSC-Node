Live chain monitoring report
============================

Date: 2026-12-25, 08:02-08:10 HKT
Node checked: mainnet node on 127.0.0.1:19009 (node-a)
Source tree used by node: ``/Users/jimhe/Documents/QSC_node`` (HEAD ``3e67e48``)
Method: public gRPC queries, block checks, peer status, and local logs.
No transaction was sent. No code was changed.

Summary
-------

The chain is alive and finality is current. Tip height and finalized height
matched during the whole check: 10678 at 08:02 and 10684 at 08:09.
The node state is SYNCED. It has 5 connections and 4 known peers.
No reorg, conflicting finality, or equivocation event appeared in today's log.

However, I found these issues:

1. Most blocks miss the round-0 proposer (high priority).
2. The liveness penalty rule is active, and all bonded validators are liable.
3. node-a uses a retired validator key (validator-a).
4. Peer 151.145.54.229 is unstable and behind the tip.
5. Duplicate block messages cause false "validation failed" warnings.

1. Round-0 proposer misses
--------------------------

Target block interval is 60 seconds (``pos_block_interval: 60``).
In the last 200 blocks (10481-10680):

* 170 blocks were round 1.
* 19 blocks were round 0.
* 9 blocks were round 2.
* 2 blocks were round 3.
* Median gap was 70 seconds. Average gap was 73.5 seconds. Max gap was 213 seconds.

Earlier 100-block samples (8000-8099, 9000-9099, 10000-10099, 10400-10499)
show the same pattern: about 80-87% of blocks are round 1 or later.
A round-0 proposal has slot parent timestamp + 60 seconds.
A round-1 proposal starts at parent timestamp + 70 seconds.
So the chain is effectively running at about 70 seconds per block, not 60.

``GetStakingInfo`` shows missed proposals in the 288-block window:
validator-e 66, validator-f 60, validator-b 60, validator-tencent 70.
This matches the 85% round-0 miss rate.

Likely cause to check: the round-0 proposer builds a block as soon as it
receives the parent. At that point it may hold only its own finality vote.
``Miner._certificate_for`` then returns "short of the quorum; not proposing"
and the node does not appear to retry when the remaining votes arrive.
Please inspect the active validator logs for "short of the quorum; not proposing"
and "No finality votes for block" before the next block.

2. Liveness penalty exposure
----------------------------

The liveness penalty rule is active from height 0
(``LIVENESS_PENALTY_ACTIVATION_HEIGHT = 0``).
Reporter reward is active from height 1460. The chain is at 10680+.
The window is 288 blocks.
At height >= 4800 the charge is 10,000 QSC per missed height, capped at the
validator's balance. Ten misses exhaust a 100,000 QSC bond.
A charge that takes the bond below the 50% eviction buffer deregisters the key.

All four bonded validators have 60-70 misses in the current window.
That is enough for a valid ``PenalizeLivenessTransaction`` to burn a full
100,000 QSC bond and trigger eviction.
Recent blocks contain only the coinbase transaction, so no penalty has been
submitted yet. This is a latent risk, not an applied penalty.
Fix the round-0 miss cause first, and watch for reporter transactions.

3. node-a validator key is retired
----------------------------------

The on-chain registry has 7 entries. ``validator-a`` has
``deregistered_height = 936`` and is not active at the current height.
Its key has 100,000 QSC stake, but it cannot propose or vote.

node-a still has:

* ``pos_proposer_id: validator-a``
* ``finality_key_file: .../pos-a.json`` (key_id ``validator-a``)
* ``mining_enabled: true``

Result: node-a signs and sends a finality vote for every new block, and every
node rejects it. Today's log has 451 "Ignoring invalid finality vote from
validator-a" warnings. node-a has not proposed a block.
This does not break consensus, but it is a configuration error, wastes CPU,
adds gossip noise, and leaves the 100,000 QSC stake idle.
Use an active validator key on node-a, or remove the key and mining settings
if node-a should only follow the chain.

4. Peer 151.145.54.229
----------------------

Today the node logged 15 PQ handshake timeouts and 10 successful handshakes
with 151.145.54.229. After 08:02:04 the handshake stayed connected.
At 08:09 this peer was at height 10682 while all other peers and node-a were
at 10684 (2 blocks behind).

At 08:04:12 it sent block #10679 with hash ``68ccaa1a...``. The canonical
block #10679 is ``d9ff5df4...``. node-a rejected it as below finalized height
and gave the peer misbehavior score 50/100. Similar events occurred on
Dec 22, 23 and 24; one event reached 78/100.
Other peers had no such issue today.
Recommend checking the Oracle node's sync state and network path.
Also check whether a stale/alternate block below finality should score 50.

5. Duplicate block handling
---------------------------

At 07:29, 07:32, 07:50 and 08:03 node-a received the same block from two peers.
The second copy produced:

* "Duplicate Block #..."
* "Block Validation failed for #..."
* "Syncing Failed: Block Validation Failed (resetting sync)"

The chain kept moving and finality was not lost. But duplicate gossip is not a
consensus fault. The client should ignore a duplicate block without logging a
validation failure or resetting sync state.

Validator set and finality health
---------------------------------

Registry: 7 entries, 1 inactive (validator-a).
Active set: validator-e, validator-f, validator-b, validator-tencent,
attester-1, join-test1.

Bonded validators: validator-e, validator-f, validator-b, validator-tencent,
each with 100,000 QSC.
attester-1 has 0 QSC stake; join-test1 has 50 QSC and is attester-only.
Quorum needs more than two thirds of bonded stake: 3 of the 4 bonded validators.
Most recent certificates carry 3 bonded signers plus attester-1.
No finality lag was seen during the check.
Risk: if one more bonded validator stops signing, only 2 of 4 bonded stake
remains (50%), below the two-thirds quorum. The live-set rule may help only
after the liveness window. The set has no quorum margin right now.

Other checks
------------

* No "Conflicting finality", reorg, rollback, or equivocation event today.
* node-a and attester-1 had the same finalized height and block hash.
* Recent blocks contain 1 transaction each, and it is always a coinbase
  transaction. No ordinary transfer traffic was seen in the last 200 blocks.
* node-a memory 167 MB, attester-1 memory 382 MB.
* Data directories: 700 MB and 512 MB. Disk free: 46 GB.

Recommended next steps
----------------------

1. Find and fix the round-0 proposal miss in the active validator nodes.
2. After the fix, check that missed proposal counts stop growing.
3. Review the liveness penalty risk and how reporter transactions are handled.
4. Fix node-a's retired validator configuration.
5. Check the Oracle peer 151.145.54.229 for sync and network stability.
6. Make duplicate block handling benign in the sync path.
7. Keep at least one more bonded validator online to restore quorum margin.
