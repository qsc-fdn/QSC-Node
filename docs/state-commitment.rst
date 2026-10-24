.. _state-commitment:

State commitment and light clients
==================================

Status:

* **phase 1 (primitive): done** - in-memory SMT, canonical account values,
  inclusion/non-inclusion proofs.
* **phase 2a (persistence): done** - ``PersistentStateTree`` stores nodes and
  values lazily in LevelDB with a journal, and ``state_root_from_state`` /
  ``build_persistent_tree`` compute the full account-state root.
* **phase 2b (consensus): done** - ``state_root`` in headers/PoW hash, genesis
  state-root computation and verification, block import validation, miner root
  calculation, reorg/revert handling, and a regenerated genesis.
* **phase 3 (light clients): next** - proof API, stateless verification, then
  snapshot/headers-first sync.

Design
------

QSC uses a depth-256 **sparse Merkle tree**:

* **Key:** ``SHA-256("QSC-STATE-KEY" || address)``.
* **Value:** ``b"QSC-ACCOUNT-V1" || address || deterministic account protobuf``
  (initially the optimized account record: balance, nonce and counters).
* **Leaf:** ``SHA-256("QSC-SMT-LEAF" || key || value)``; absence is the empty
  leaf.
* **Node:** ``SHA-256("QSC-SMT-NODE" || left || right)``.
* **Empty subtree roots** are precomputed per height with
  ``SHA-256("QSC-SMT-EMPTY")`` as the base.

Why a sparse Merkle tree instead of Ethereum's MPT:

* fixed depth and unique paths, so **non-inclusion proofs** are simple;
* SHA-256 domain separation is signature-scheme agnostic;
* the node/proof format is easy to persist (``(level, prefix) -> hash``) and to
  reimplement in a Rust extension later;
* no Patricia-trie encoding edge cases (hex-prefix, extension nodes).

Cost: each update/proof is 256 hashes; that is fine for block-sized write sets
and can be batched/persisted incrementally.

Phases
------

1. **Primitive (done):** tree, canonical account value, inclusion/non-inclusion
   proofs, tests.
2. **Persistence (done):** lazy LevelDB-backed nodes/values with a journal and
   full-state-root helpers over the committed account set (normal addresses plus
   the 32-byte max-supply marker).
3. **Consensus integration (done):** maintain the tree over the full account state,
   add ``state_root`` to ``BlockHeader``, include it in the header/PoW hash,
   validate it during block import and reorg, compute it for mined blocks, and
   regenerate the genesis. It is genesis-active (QSC is pre-launch), so no
   activation height/migration is needed.
4. **Light clients and sync (next):** expose account proofs via the public API, add a
   stateless verification path, then snapshot/headers-first sync.

Extension: auxiliary state (token balances, slaves, lattice keys, multisig
records) is committed in phase 2 via a versioned leaf payload; the current
``QSC-ACCOUNT-V1`` value is explicit so that change is unambiguous.

Security notes
--------------

* The state root must be computed deterministically from consensus state; a
  mismatch is a block validation failure.
* Proofs are only as strong as the header commitment; light clients must also
  verify the header/PoW (and eventually finality).
* State-root changes are a hard fork: activation height, new genesis hash and a
  state migration are required.
