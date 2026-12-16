.. _state-commitment:

State commitment and light clients
==================================

Status:

* **phase 1 (primitive): done** - in-memory SMT, canonical account values,
  inclusion/non-inclusion proofs.
* **phase 2a (persistence): done** - ``PersistentStateTree`` stores nodes and
  values lazily in LevelDB with a journal, and ``state_root_from_state`` /
  ``build_persistent_tree`` compute the full account-state root.
* **phase 2b (consensus): done** - ``state_root`` in headers/header hash, genesis
  state-root computation and verification, block import validation, miner root
  calculation, reorg/revert handling, and a regenerated genesis.
* **phase 2c (auxiliary state): done** - the ``QSC-ACCOUNT-V3`` leaf commits
  token balances, slaves, lattice keys, multisig records and the OTS bitfield,
  with a read-your-writes overlay for block-time changes. Non-consensus
  transaction/inbox history remains in the state DB but is excluded from the
  leaf so leaf size stays bounded.
* **phase 3a (proof API): done** - ``PublicAPI.GetAccountProof`` returns the
  canonical account value and 256 siblings, verified by
  ``verify_account_proof``.
* **phase 3b (historical proofs): done** - nodes/leaves are content-addressed
  and immutable, so any retained block root can still produce a proof; startup
  loads the tip root instead of rebuilding the tree.
* **phase 3c (snapshots/pruning): done** - verified state-snapshot
  export/import (``qsc.core.state_snapshot``) and mark-and-sweep pruning of
  content-addressed nodes outside the retention window
  (``state_root_retention_blocks``).
* **phase 3d (snapshot transfer): done** - paged
  ``PublicAPI.GetStateSnapshot`` and a verified client
  (``qsc.core.state_snapshot.fetch_snapshot`` / ``tools/qsc_snapshot.py``).
* **phase 3e (checkpoint-snapshot sync): done** - signed checkpoint metadata
  (height/hash) plus ``ChainManager.bootstrap_from_checkpoint`` and
  ``tools/qsc_fastsync.py``. Full P2P headers-first streaming is next.

Design
------

QSC uses a depth-256 **sparse Merkle tree**. Below ``pos.KECCAK512_ACTIVATION_HEIGHT``
(block 3,100) it uses SHA-256 with 32-byte values. At and above the fork it uses
legacy Keccak-512 with 64-byte values; the tree depth stays 256, the path uses
the first 256 bits of the key, and the leaf commits the full key. Snapshots and
proofs carry a version (snapshot version 2), while version-1 snapshots still load.

* **Key:** ``SHA-256("QSC-STATE-KEY" || address)`` before the fork, and
  ``Keccak-512("QSC-STATE-KEY" || address)`` at and after it.
* **Value:** ``b"QSC-ACCOUNT-V3"`` followed by the sorted
  ``(length, key, length, value)`` entries for the primary account record and
  consensus-relevant auxiliary state (tokens/slaves/lattice/multisig and the
  OTS bitfield). Paginated transaction/inbox hashes are excluded and remain
  only in the state DB.
* **Leaf:** ``H("QSC-SMT-LEAF" || key || value)``; absence is the empty leaf.
* **Node:** ``H("QSC-SMT-NODE" || left || right)``; ``H`` is SHA-256 before the
  fork and Keccak-512 from the fork.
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
   add ``state_root`` to ``BlockHeader``, include it in the header hash,
   validate it during block import and reorg, compute it for mined blocks, and
   regenerate the genesis. It is genesis-active (QSC is pre-launch), so no
   activation height/migration is needed. The V3 leaf includes consensus-relevant auxiliary state,
   overlaid with the current block's in-memory writes.
4. **Light clients and sync (in progress):** expose account proofs via the public API, add a
   stateless verification path, then snapshot/headers-first sync.

Token metadata (symbol/name/decimals/supply) is immutable and bound to its
creation transaction; the per-address token balances are committed in the V3
leaf. Global chain metadata (blocks/transactions) is covered by the header and
transaction Merkle roots.

Security notes
--------------

* The state root must be computed deterministically from consensus state; a
  mismatch is a block validation failure.
* Proofs are only as strong as the header commitment; light clients must also
  verify the header signature (and eventually finality).
* State-root changes are a hard fork: activation height, new genesis hash and a
  state migration are required.


Snapshots and retention
-----------------------

``qsc.core.state_snapshot.export_snapshot(state, block)`` produces a JSON-safe
snapshot containing every committed account's canonical value and raw DB
entries, after verifying the aggregate root against the block header.
``verify_snapshot`` recomputes every value from its raw state and the Merkle
root; ``import_snapshot`` writes a verified snapshot into a fresh state DB and
rebuilds the content-addressed tree.

``ContentAddressedStateTree.prune(retained_roots)`` mark-and-sweeps nodes and
leaves not reachable from the retained roots. ``ChainManager.prune_state_history``
retains the last ``config.user.state_root_retention_blocks`` blocks (default
1000), genesis and signed checkpoints; older historical proofs are no longer
available.


Transferring a snapshot
-----------------------

``PublicAPI.GetStateSnapshot`` pages accounts by address (``after``/``limit``)
and returns the canonical value plus raw DB entries for each. At signed
checkpoint heights the node automatically archives a verified snapshot under
``<qsc_dir>/state_snapshots/<height>.json`` (synchronous, checkpoint cadence);
``GetStateSnapshot(header_hash=...)`` serves those archived snapshots after the
node has moved past the checkpoint. The client
``fetch_snapshot`` verifies every page against the same header/root and calls
``verify_snapshot``. The CLI wraps export/verify/import/download/prune::

    PYTHONPATH=src python tools/qsc_snapshot.py download \
        --server 127.0.0.1:19009 --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py import \
        --qscdir /tmp/qsc-new --snapshot state.json

Snapshots are served for the current tip or an archived checkpoint; a moving
tip across pages is detected and the download must be retried. The imported state must still be attached to a
locally synced header chain (headers-first/P2P sync is the next phase).
