.. _roadmap:

Improvement roadmap
===================

QSC borrows proven ideas from advanced chains, adapted to a small Python/PoW/
post-quantum L1. Items are executed **one at a time**; consensus changes are
hard-fork gated, with a new genesis/state migration where required.

How to read an item
-------------------

Every Tier 1 item gives the work, the state today, and one **Done when** test.
An item is complete only when that test passes on the live chain, not only in
unit tests. Items have no dates or owners yet. Add them when the work starts.

One rule limits every release. A node rejects and bans a peer that reports a
different version, when that peer has a major version below 2. So all nodes
must run the same build, or a major of 2 or higher. Item 10 covers this.

Tier 1
------

1. **State root + Merkle proofs + light clients + snap sync** (Ethereum,
   Bitcoin). Add a ``state_root`` to headers, serve account proofs, support
   snapshot and headers-first sync. *Phases 1-2 done:* primitive, persistent
   tree, header/genesis/block validation, miner, reorg, V2 auxiliary leaf,
   GetAccountProof/verifier, content-addressed historical proofs, verified
   snapshot export/import, paged snapshot transfer, retention pruning and
   checkpoint-snapshot bootstrap. The public API serves account proofs
   (``GetAccountProof``) and ``state_commitment.verify_account_proof`` checks
   them without the full state. *Left:* light-client header proofs, and the
   header stream that item 5 runs. The header stream is item 5, not this item.
   **Done when:** a node with no blocks syncs from a snapshot plus headers, a
   light client checks an account proof against a header without the full
   state, and a reorg of 32 blocks keeps every tree root correct.

2. **Fee market + sustainable security budget** (EIP-1559-lite). *Done:* per-byte
   base fee in the header, adjusted by parent fullness, paid to miners; no burn.
   The 100M cap applies to main emission only; a 2% annual tail emission starts
   at block 1 (see tokenomics.rst). Signature-check cost is charged through the
   same field.
   **Done when:** the base fee stays inside the configured band for 10,000
   blocks with mixed load, and the fee for one transaction is the same on all
   nodes.

3. **Parallel transaction/signature verification.** *Measured and deferred:*
   Python threads (~0.8x) and process pools (~0.1x) regress ML-DSA verification
   (0.13 ms); native/Rust or parallel state execution is required.
   **Done when:** a benchmark shows at least 2x throughput on an 8-core host
   against the single-thread baseline, with no change to the state or to the
   fee rules.

4. **Finality gadget** (Decred PoW+PoS, Casper FFG, Tendermint). *In progress:*
   signed-checkpoint finality (``finalized_height``, reorg rejection, API) and
   phase-1 keyring attestation votes (2/3 quorum, persisted finality
   certificate, ``--finality-key``) plus bonded staking (1,000 QSC below height
   4,800, 100,000 QSC from height 4,800, 14-day unbonding, 2/3 stake-weighted
   quorum), stake delegation to validators, 100% equivocation slashing, a
   signed validator exit (``DeregisterValidator``, effective after
   ``pos.EXIT_DELAY_BLOCKS``) and reinstatement after a slash cooldown. From
   ``pos.VOTE_ROUNDS_ACTIVATION_HEIGHT`` (7,150) finality uses two rounds
   (prevote and precommit) with 2-2 split recovery. An on-chain policy record
   governs signature-scheme retirement and its approval rule. *Left:*
   governance of the finality and staking parameters, validator key change,
   and automatic validator operations (penalty submission).
   **Done when:** a node that joins late finalizes without a full sync, and a
   slashed validator stops signing without a manual step.

5. **P2P modernization** (libp2p/discv5, gossipsub, compact blocks,
   headers-first sync, peer scoring). *In progress:* header-hash inventory sync
   pipelines block downloads through a 16-block window with in-order
   application and requests the next header-hash chunk when the peer is still
   ahead; compact-block relay with mempool reconstruction and fallback,
   checkpoint snapshot archives, per-peer misbehavior scoring, duplicate block
   gossip ignored without a sync reset, and an 8,192 signature-check budget per
   block are in place. *Left:* libp2p/discv5 and gossipsub. The QUIC transport is item 8, not this item. Item 5 changes how
   nodes find and talk to peers. Item 8 changes what protects the bytes.
   **Done when:** a node joins from a peer list only, syncs 10,000 blocks
   through the header stream without a stall over 30 seconds, and a peer with a
   bad score is dropped before it delays a block.

6. **PQ key management** (ERC-4337, Cosmos vesting). *Started:* the wallet
   creates and restores addresses from a BIP39 24-word phrase
   (``wallet_add --new-phrase`` / ``--from-phrase``); this is a wallet feature
   and changes no consensus state. *Next:* native on-chain recovery, on-chain
   vesting for founders and treasury, plus a multisig treasury. The
   one-time signature lifecycle is item 9, not this item. Consensus transaction
   validation already takes the signature budget from the public key, so it
   does not read the address format. A stable account ID plus an on-chain
   scheme record is still needed to remove the remaining address-only lookup in
   the ``GetOTS`` RPC, which interprets legacy descriptor heights.
   **Done when:** a restored account recovers its funds with the recovery key
   only, and vesting and treasury spends are enforced by consensus, not by a
   server.

7. **Finality vote aggregation** (lean consensus, EIP-8292 aggregators, Aerie
   lattice SNARKs). One post-quantum attestation per validator per height is
   the dominant byte cost of a certificate. *Phase 1a started:* canonical
   quorum-certificate encoding, quorum early-exit verification and a size /
   verification benchmark in ``qsc.core.finality``. *Bounded certificates:*
   above ``pos.CERTIFICATE_COMMITTEE_THRESHOLD`` validators a deterministic
   sample of ``pos.CERTIFICATE_COMMITTEE_SIZE`` signs each height and the
   quorum is counted over that sample, so the certificate stops growing with
   the set; below the threshold certificates are byte-identical to before.
   The sample uses one seed per epoch, so all nodes pick the same signers.
   *Phase 1b:* aggregate the sampled signer set into one succinct proof, which
   is the only form that removes the per-signer signature.
   **Done when:** a certificate for 1,000 validators is under 10 KB and one
   verification verifies all signers, behind an activation height.

8. **Mandatory post-quantum transport** (QUIC with hybrid X25519+ML-KEM).
   *Default done:* ``p2p_pq_required`` defaults to ``true`` and plaintext
   fallback is an explicit opt-out. *Next:* move the encrypted stream onto QUIC
   so PQ transport is mandatory by construction, and multiplexing, loss
   recovery and connection migration come from the transport. Discovery stays
   with item 5.
   **Done when:** a node with ``p2p_pq_required`` set refuses a plaintext peer,
   a QUIC connection survives a network change, and a capture shows no
   plaintext block or attestation bytes.

9. **PQ key lifecycle: rotation and recovery** (RFC 10033 state and backup
   management). *Started:* ``qsc.core.key_rotation`` plus
   ``qrl address_key_health`` report the remaining signature budget, the
   reserved band and rotation/recovery plans from a scheme-independent key
   profile. *Next:* automatic rotation before exhaustion. The on-chain
   recovery policy is item 6, not this item.
   **Done when:** a key rotates by rule before the budget runs out, a node
   rejects a signature from a retired key, and a restart keeps the rotation
   history.

10. **Release and rollout discipline.** Today a node bans a peer with a
    different version when that peer has a major below 2. A fleet must
    therefore upgrade all nodes on the same build, or move to major 2. The 16
    audit findings also showed that a fix that stays in memory does not reach
    the chain.
    **Done when:** the project has a written upgrade order for a 4-node set,
    a version rule that lets one node fall behind for one hour without a ban,
    and a release check that prints the running build and the build on disk
    and fails when they differ.

Tier 2
------

These items have no order yet. Sort them when one enters Tier 1.

* On-chain governance, timelocks and treasury spending (Cosmos/Tezos).
* State/history expiry and pruning (EIP-4444, Erigon). *In progress:* state
  tree history is pruned automatically while the node runs (last
  ``state_root_retention_blocks`` roots, default 1,000, pruned every
  ``state_prune_interval_blocks``, default 500); finality certificates below
  the lowest signed checkpoint are dropped automatically. *Left:* automatic,
  online pruning of block and transaction bodies. Today the operator stops the
  node and runs ``qsc_snapshot.py prune-blocks`` and ``compact``.
* Encrypted mempool and commit-reveal ordering (Shutter, Osmosis).
* Light-client bridges (Bitcoin/Cosmos). Atomic swaps with USDC/USDT
  are already live in QSwap, a separate app.
* Prometheus/OpenTelemetry, fuzzing, TLA+/formal consensus checks.

Tier 3
------

Long-term research. These items have no order or dates. Start one only after a
Tier 1 or Tier 2 item is done and the work is written down.

* **New PQC protocols.** Track new post-quantum standards (NIST, RFC, IETF) for
  signatures, key exchange and hashing, and adopt them when they are mature and
  reviewed. The on-chain scheme policy record already supports adding and
  retiring schemes at a set height; each new scheme also needs a specification,
  test vectors, an audit and a size and speed benchmark before it is enabled.
  **Done when:** a new scheme is enabled on mainnet behind a policy update, with
  a written review, and old keys and signatures still verify by the policy.
* **AI governance.** Use AI agents to watch the chain, draft proposals and check
  them against the rules and the code. AI may advise, not decide: bonded stake
  still approves every change, every proposal is public, and no AI holds a key
  or votes on its own. **Done when:** an AI agent submits a policy or parameter
  proposal that humans review, and the normal on-chain approval decides it,
  with a full public record.
* **Self-evolution.** Let the network propose, test and activate protocol
  upgrades under the existing rules: a written spec, a test suite, a hard-fork
  or policy activation height, and human review before release. No upgrade may
  skip audit or governance. **Done when:** a node upgrade is proposed and
  checked by network tooling end to end, and the activation follows the normal
  hard-fork and approval rules.
* Further ideas to sort here when they are ready.

Avoid for now
-------------

EVM/smart contracts, sharding/data availability, PoH and zk-rollups: large
attack surface and not required at QSC's scale.
