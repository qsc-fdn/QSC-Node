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
2. **Fee market + sustainable security budget** (EIP-1559, Monero tail
   emission). Base fee + priority tip; burn or treasury; tail emission or
   minimum fee after the 200-year emission.
3. **Parallel transaction/signature verification** (Solana, Aptos). Thread/
   process pool for ML-DSA/SLH-DSA, conflict-aware execution, Rust hot paths.
4. **Finality gadget** (Decred PoW+PoS, Casper FFG, Tendermint). Bonded
   attestations over checkpoints for fast finality and 51% reorg resistance.
5. **P2P modernization** (libp2p/discv5, gossipsub, compact blocks,
   headers-first sync, peer scoring).
6. **PQ key management** (ERC-4337, Cosmos vesting). Native rotation/recovery,
   on-chain vesting for founders/treasury, multisig treasury.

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
