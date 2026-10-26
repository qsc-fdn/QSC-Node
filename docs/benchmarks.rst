.. _benchmarks:

Blockchain performance
======================

Methodology
-----------

``tools/benchmark.py`` measures, on one host:

* key generation, signing and raw verification per signature scheme;
* a signed ``TransferTransaction``: serialized size and in-memory validation
  (``Transaction.validate(True)``, which verifies the signature);
* the consensus state transition (``apply`` + ``revert``) for stateless keys;
* merkle-root cost and block assembly.

TPS is derived from the block byte budget. The block-size controller uses a
minimum of 8 MiB and a maximum of 16 MiB, a 60 s block time and 15 B
per-transaction overhead::

    TPS = (block_limit // (tx_size + 15)) / 60

That is the bytes-bound ceiling. The node also verifies one signature per
transaction; the single-core verification ceiling (``1 / verify_time``) is far
above the byte ceiling for every scheme, so block size dominates.

Reproduce::

    PYTHONPATH=src python tools/benchmark.py
    PYTHONPATH=src python tools/benchmark.py --json out.json

Sample run (Apple silicon, system load ~34, median per operation)
-----------------------------------------------------------------

.. list-table::
   :header-rows: 1

   * - Scheme
     - tx size
     - validate
     - TPS @8 MiB
     - TPS @16 MiB
     - signature
   * - ML-DSA-44 (daily default)
     - 3,847 B
     - 0.3 ms
     - ~36
     - ~72
     - 2,420 B
   * - ML-DSA-65
     - 5,376 B
     - 0.3 ms
     - ~26
     - ~52
     - 3,309 B
   * - ML-DSA-87
     - 7,334 B
     - 0.5 ms
     - ~19
     - ~38
     - 4,627 B
   * - SLH-DSA-SHA2-256s (critical)
     - 29,971 B
     - 1.5 ms
     - ~4.7
     - ~9.3
     - 29,792 B
   * - XMSS-MT 20/2 (fallback)
     - 5,176 B
     - 1.5 ms
     - ~27
     - ~54
     - 4,976 B
   * - XMSS h=10 (legacy)
     - 2,681 B
     - 1.9 ms
     - ~52
     - ~104
     - 2,500 B

Key generation and signing are wallet-side costs and do not bound node
throughput: ML-DSA-44 signs in ~7 ms; SLH-DSA-SHA2-256s in ~0.5-3 s; XMSS-MT
20/2 in ~1.3-4.7 s. Verification is the node's cost (~0.1-2 ms). Merkle hashing
10,000 hashes takes ~38 ms and assembling a 200-transaction block ~1.5 ms.

.. note::

   The testnet genesis uses ML-DSA-44 (daily tier); the mainnet
   genesis/premine use SLH-DSA (critical tier). To raise throughput, increase
   the block-size limits rather than reducing signature security.


Node-side hotspots and fixes
----------------------------

Profiling a 200-transfer block (Apple silicon, ML-DSA-44, unique recipients):

* Repeated public-key -> address derivation was ~44% of block apply; the
  address is deterministic, so it is now memoized (bounded cache).
* Transaction data/tx hashes are memoized per transaction instance.
* The miner already applies the selected transactions while assembling a block;
  it now computes the state root from that prepared container instead of
  re-applying the block a second time.
* LevelDB was configured with a 5 KB block cache. It is now configurable
  (``db_cache_size``, default 64 MiB) with a 32 MiB write buffer and a larger
  file limit, which matters for sync, state-root reads and API queries.
* The SMT memoizes address keys and uses a direct SHA-256 fast path for node
  hashes; the miner commits its prepared tree batch when its own block is
  added, avoiding a redundant tree rebuild.
* Auxiliary account-state prefix scans are intentionally still exhaustive:
  state roots must commit orphaned auxiliary entries for consensus
  compatibility, even when account counters are zero.

On the local benchmark, the 200-transfer block apply dropped from ~129 ms to
~69 ms for a repeated sender. A unique-recipient block (200 SMT leaf updates)
dropped from ~0.47 s to ~0.36 s; it remains dominated by the depth-256 SMT
updates and signature verification.

Parallel signature verification (measured)
------------------------------------------

PQ verification is already fast, so Python-level parallel pools regress:

* ML-DSA-44 verification is ~0.13 ms. 512 verifies take ~68 ms serially.
* ``ThreadPoolExecutor`` (4/8 workers): ~0.81-0.84x serial (GIL/native call).
* ``ProcessPoolExecutor`` (2/4/8 workers): ~0.10-0.13x serial (spawn/pickle
  overhead dominates).

Conclusion: keep verification serial in Python; parallel execution by threads or
processes does not help at these verify times. Native (Rust) verification or
conflict-aware parallel *state* execution is the path if more throughput is
needed.
