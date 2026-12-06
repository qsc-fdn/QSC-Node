=====================
Compact block relay
=====================
Tip blocks are announced as **compact blocks** to peers that advertise support.
The compact payload contains the full header, the coinbase transaction, and the
first 6 bytes of every other transaction hash. The receiver rebuilds the block
from its transaction pool, so transaction signatures (the bulk of a post-quantum
block) are not retransmitted to peers that already have them.

Capability negotiation
----------------------
``VEData.compact_blocks`` is set when a node replies to the version handshake;
both sides learn the other's capability. Peers that do not advertise it keep
receiving the existing full-block announcement, so older nodes remain
compatible.

Reconstruction and fallback
---------------------------
A compact block with more than 20,000 short transaction ids is treated as
incomplete and falls back to a full-block request, bounding reconstruction work.
The receiver looks up each short transaction id in the merged validated/pending
pool:

* one match: the transaction is used;
* no match or an ambiguous (colliding) short id: the receiver requests the full
  block over the existing ``SFM``/``BK`` path.

The reconstructed block must reproduce the header’s transaction merkle root and
is then validated and applied exactly like a full block (proposer signature, state transition,
fees, signatures). Compact blocks are a bandwidth optimisation, never a trust
shortcut. Syncing old blocks still uses the full-block download window because
historical transactions are not in the mempool.

Peer scoring
------------
Malformed blocks and compact blocks add to a per-connection misbehavior score.
A block the node already holds, or one at or below the re-org limit, is **not**
scored: re-announcing it is ordinary flood behaviour, and scoring it banned
honest validators after two duplicates of a valid block.
At ``config.user.peer_misbehavior_limit`` (default 100) the peer is banned for
``ban_minutes``. Scores decay by half every
``config.user.peer_misbehavior_decay_seconds`` (default 600), so a transient
bad message does not accumulate forever. Hard consensus failures during sync
(wrong header hash, invalid block, out-of-window duplicate) still ban
immediately. Scores are per new connection and are not persisted.
