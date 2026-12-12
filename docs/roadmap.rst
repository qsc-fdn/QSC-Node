.. _roadmap:

Improvement roadmap
===================

QSC borrows proven ideas from advanced chains, adapted to a small Python/PoW/
post-quantum L1. Items are executed **one at a time**; consensus changes are
hard-fork gated, with a new genesis/state migration where required.

Tier 1
------

1. **State root + Merkle proofs + light clients + snap sync** (Ethereum,
   Bitcoin). Add a `state_root` to headers, serve account proofs, support
   snapshot/headers-first sync. *Phases 1-2 done (primitive, persistent tree,
   header/genesis/block validation, miner, reorg, V2 auxiliary leaf,
   GetAccountProof/verifier, content-addressed historical proofs, verified
   snapshot export/import, paged snapshot transfer, retention pruning,
   checkpoint-snapshot bootstrap); P2P headers-first streaming next.*
2. **Fee market + sustainable security budget** (EIP-1559-lite). *Done:* per-byte
   base fee in the header, adjusted by parent fullness, paid to miners; no burn
   or tail emission.
3. **Parallel transaction/signature verification.** *Measured and deferred:*
   Python threads (~0.8x) and process pools (~0.1x) regress ML-DSA verification
   (0.13 ms); native/Rust or parallel state execution is required.
4. **Finality gadget** (Decred PoW+PoS, Casper FFG, Tendermint). *In progress:*
   signed-checkpoint finality (`finalized_height`, reorg rejection, API) and
   phase-1 keyring attestation votes (2/3 quorum, persisted finality
   certificate, `--finality-key`) plus bonded staking (1,000 QSC minimum,
   14-day unbonding, 2/3 stake-weighted quorum), stake delegation to validators
   and 100% equivocation slashing; governance of the parameters and validator
   operations remain.
5. **P2P modernization** (libp2p/discv5, gossipsub, compact blocks,
   headers-first sync, peer scoring). *In progress:* header-hash inventory sync
   now pipelines block downloads through a 16-block window with in-order
   application and requests the next header-hash chunk immediately when the
   peer is still ahead; compact-block relay with mempool reconstruction and
   fallback, checkpoint snapshot archives, and per-peer misbehavior scoring
   are in place. libp2p/discv5 and gossipsub remain.
6. **PQ key management** (ERC-4337, Cosmos vesting). Native rotation/recovery,
   on-chain vesting for founders/treasury, multisig treasury. The one-time
   signature lifecycle is item 9. Consensus transaction validation already
   takes the signature budget from the public key, so it does not read the
   address format. A stable account ID plus an on-chain scheme/rotation record
   is still needed to remove the remaining address-only lookup in the ``GetOTS``
   RPC, which interprets legacy descriptor heights.
7. **Finality vote aggregation** (lean consensus, EIP-8292 aggregators, Aerie
   lattice SNARKs). One post-quantum attestation per validator per height is
   the dominant byte cost of a certificate. *Phase 1a started:* canonical
   quorum-certificate encoding, quorum early-exit verification and a size /
   verification benchmark in ``qsc.core.finality``. *Bounded certificates:*
   above ``pos.CERTIFICATE_COMMITTEE_THRESHOLD`` validators a deterministic
   sample of ``pos.CERTIFICATE_COMMITTEE_SIZE`` signs each height and the
   quorum is counted over that sample, so the certificate stops growing with
   the set; below the threshold certificates are byte-identical to before.
   *Phase 1b:* aggregate the sampled signer set into one succinct proof, which
   is the only form that removes the per-signer signature entirely. Consensus
   rules stay unchanged until that lands behind an activation height.
8. **Mandatory post-quantum transport** (QUIC with hybrid X25519+ML-KEM).
   *Default done:* ``p2p_pq_required`` now defaults to ``true`` and plaintext
   fallback is an explicit opt-out. *Next:* move the encrypted stream onto QUIC
   so PQ transport is mandatory by construction and multiplexing, loss
   recovery and connection migration come from the transport.
9. **PQ key lifecycle: rotation and recovery** (RFC 10033 state and backup
   management). *Started:* ``qsc.core.key_rotation`` plus
   ``qrl address_key_health`` report the remaining signature budget, the
   reserved band and rotation/recovery plans from a scheme-independent key
   profile. *Next:* an on-chain recovery policy (pre-delegated recovery key
   with an inactivity delay) and automatic rotation before exhaustion.

Tier 2
------

* On-chain governance, timelocks and treasury spending (Cosmos/Tezos).
* Encrypted mempool / commit-reveal ordering (Shutter, Osmosis).
* State/history expiry and pruning (EIP-4444, Erigon).
* HTLC/atomic swaps and light-client bridges (Bitcoin/Cosmos).
* Prometheus/OpenTelemetry, fuzzing, TLA+/formal consensus checks.

Avoid for now
-------------

EVM/smart contracts, sharding/data availability, PoH and zk-rollups: large
attack surface and not required at QSC's scale.
