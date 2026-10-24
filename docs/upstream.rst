.. _upstream:

Upstream (QRL) sync
===================

QSC Node is a fork of the QRL node (`theQRL/QRL <https://github.com/theQRL/QRL>`_).
This page records the fork's relationship to upstream: where it was forked
from, the differences we deliberately maintain, and the upstream changes that
have been merged back in.

Provenance
----------

* **Fork point:** upstream ``df8e0cb2`` — the QRL master at the time of the
  fork (the v4.0.5 era, June 2024).
* **Last synced with:** upstream ``a98af67d`` (``v4.0.12``, October 2026).

The code was imported as a single snapshot, so there is no shared git history
with QRL. Diffs against upstream are therefore done by normalising the
``qrl`` → ``qsc`` rename (see below) and comparing trees.

Deliberate differences from QRL
-------------------------------

Naming
~~~~~~

* The package is ``qsc`` (not ``qrl``); generated protobuf modules are
  ``qsc_*_pb2`` / ``qsc_*_pb2_grpc`` (not ``qrl_*_pb2``).
* Only the package path, the generated proto modules, the P2P node attribute
  (``_qsc_node``) and the user config directory (``config.user.qsc_dir``) were
  renamed. Many identifiers keep the ``qrl`` spelling and must **not** be
  renamed when porting upstream code:

  * the ``qrlnode`` module (``qsc.core.qrlnode``)
  * ``QRLNode``, ``QRLHelper``, ``QRLDescriptor``
  * the test helper ``set_qrl_dir`` and ``qrl_cli``
  * ``qrl_dir_post_fix`` → :attr:`qsc_dir_post_fix` (renamed)

Consensus and behaviour
~~~~~~~~~~~~~~~~~~~~~~~

* **Signature verification.** Our ``XMSS.validate_signature`` performs full
  cryptographic verification and is used by ``Transaction.validate``. Upstream
  keeps ``validate_signature`` as a cheap structural (size/height) check. We
  added ``XMSS.validate_signature_shape`` for the cheap pre-checks upstream
  applies in ``PublicAPIService.PushTransaction`` and the p2p transaction
  handler.
* **Default peer list is empty.** Upstream ships hardcoded public peers;
  we ship none and expect peers to be configured explicitly.
* **Genesis** uses the critical stateless scheme (``slh_dsa_sha2_256s``) and
  the hardcoded genesis header hash was updated to match. See
  ``tools/create_genesis.py``.
* Configuration defaults differ (ports, genesis parameters, etc.).

QSC-specific features
---------------------

Beyond the rename, the fork adds three features on top of QRL:

**1. Deriving the OTS index from chain data.**
``QRLNode.get_OTS_from_signatures(address)`` recovers the next unused OTS index
for an address directly from the signatures of the transactions it has already
signed on-chain. Every XMSS signature encodes its OTS index in the first four
bytes, so the index can be reconstructed from the chain data independently of
the (paginated) on-chain OTS bitfield. ``PublicAPIService.GetOTS`` uses it as a
fallback when the bitfield lookup yields nothing (for example, when a wallet is
restored from a seed and has no local OTS state). QRL only derives the index
from the on-chain bitfield.

The on-chain accounting itself is unchanged from QRL: an address stores
``ots_bitfield`` / ``ots_bitfield_used_page`` / ``used_ots_key_count`` /
``ots_counter`` in its state, and ``AddressState.get_unused_ots_index`` scans
the bitfield up to ``config.dev.max_ots_tracking_index`` before falling back to
``ots_counter`` (the mechanism that keeps very large trees cheap).

.. warning::

    **Concurrency.** ``get_ots`` / ``ChainManager.get_unused_ots_index2`` run
    under the chain lock, so the bitfield read is a single consistent snapshot
    with respect to block application and re-orgs. ``get_OTS_from_signatures``
    snapshots the address's transaction-hash list under the lock (a cheap read)
    and scans the immutable committed transactions *outside* it, re-snapshotting
    if the chain tip moved - so a long reconciliation cannot stall block
    application. The unauthenticated ``GetOTS`` endpoint is rate-limited per IP
    (``public_api_ots_rate_limit``) to keep that scan from being a cheap DoS
    vector.

    The derivation also counts **submitted-but-unmined** transactions taken from
    the transaction pool (``TransactionPool.get_pending_ots_index``), so a
    just-submitted transfer is not missed. The pool is **node-local**, not
    consensus data, so this is a best-effort guard: the returned index can still
    be consumed by another actor before the caller signs (TOCTOU). One-time-key
    reuse is catastrophic, so this derivation is a **reconciliation aid** (e.g.
    restoring a wallet) together with the wallet's own OTS accounting - never as
    the sole allocator of an OTS index
    when transactions may be submitted concurrently.

    **Wallet signing is serialized.** The wallet daemon (``WalletD``) holds a
    reentrant lock (``ots_locked``) across *select index → verify → sign →
    persist* for ``relay_*``/``add_new_address_with_slaves``. Without it two
    concurrent requests for the same address share the ``lru_cache``-d XMSS and
    can sign with the same one-time key; the lock makes the daemon (and the CLI,
    which signs through it) allocate distinct OTS indices. Within that critical
    section the next index is persisted *before* signing (reserve-ahead), and the
    wallet file is written atomically (temp file + fsync + ``os.replace``), so a
    crash cannot leave the used key recorded as unused. The ``tx_*`` CLI
    commands default ``--ots_key_index`` to the wallet's stored next index,
    persist the advanced index after signing, and refuse an explicitly requested
    already-used index (reusing a one-time key would leak the private key).
    Fully offline signing with a bare key (``--src_hexseed``/``--src_mnemonic``)
    remains the caller's responsibility to track.

    **OTS exhaustion is finite.** An address can sign at most ``2**height``
    times; after that its coins are unspendable. The top
    ``config.RESERVED_OTS_KEYS`` keys of each address are kept in reserve:
    normal transactions (walletd ``verify_ots`` and the CLI's
    ``validate_ots_index``) do not use them, and the dedicated
    ``tx_transfer_all`` CLI command / ``WalletD.transfer_all`` sweep the whole
    balance to a fresh address with a reserved key. The sweep consumes the next
    reserved key on each attempt (XMSS cannot rewind), so a transient failed
    attempt does not exhaust the reserve. It reconciles with the on-chain OTS
    bitfield first, so a restored or stale wallet never signs with an
    already-used key (which would leak the private key), and it refuses to sweep
    an address to itself. This is the intended way to rescue
    funds before the key space (or a plain address without slaves) runs out. The
    node enforces this too: ``GetOTS`` never advertises a reserved key as the
    next normal index (including the signature-derived fallback), so a custom
    client cannot obtain the reserve through the node. The reserve size is the
    protocol constant ``config.RESERVED_OTS_KEYS`` (not a per-node setting), so
    all nodes agree on the boundary, and walletd rejects an
    explicitly requested reserved OTS index as well. Since the QSC genesis is
    regenerated, this is enforced by consensus too: ``Transaction.validate_all``
    rejects a reserved-key transaction unless it drains the spending account
    (``sum(amounts) + fee == balance``), i.e. unless it is the final sweep.

**2. XMSS^MT backend (large tree, 2²⁰ keys).**
``qsc.crypto.xmssmt`` wraps an XMSS reference implementation. It is the
stateful daily fallback: ``XMSS.from_height(20)`` (and therefore
``--hash_function=xmss_mt`` / ``daily_signature_scheme: xmss_mt``) builds an
``XMSSMT-SHA2_20/2_256`` key **directly from the seed**, skipping the slow
single-tree key generation. The default daily scheme is ML-DSA-44. The
descriptor is ``b'\x10\x0a\x00'`` (signature type 1, SHA2-256, **height 20** →
2²⁰ ≈ 1,048,576 one-time keys). Measurements: ~4,966 B signatures (vs ~9,254 B
for ``20/4``), ~1.5 s key generation, ~2.5 s to sign and ~1.2 ms to verify on an
M-series Mac. Explicit lower heights (e.g. 10) still use standard XMSS. The
192-bit ``20/2_192`` set (~2,958 B) exists for measurement but is not used
because the chain targets NIST Level 5; height 24 needs an extra reference
``params.c`` entry and is not enabled.

The released ``pyqrllib`` has no dedicated XMSS^MT signature type (it reserves
type 1 for MULTISIG), so ``QRLHelper.getAddress`` / ``QRLDescriptor.fromBytes``
reject that descriptor. ``xmssmt.py`` therefore computes the address and
descriptor in Python (``XMSSMT.address_from_extended_pk``), and
``qsc.crypto.misc.address_from_pk`` (used everywhere a public key is mapped to an
address) applies the same derivation so the node accepts XMSS^MT senders.
``XMSS.validate_signature`` dispatches type-1 keys to the XMSS^MT verifier, and
``XMSS.from_extended_seed`` restores MT keys from their extended seed/mnemonic.
The algorithm is verified against ``QRLHelper.getAddress`` for standard XMSS keys
(see ``tests/crypto/test_xmssmt.py``).

``WITH_XMSSMT`` remains a legacy global switch (off); per-address XMSS^MT is
selected by height 20. The backend requires the compiled ``xmssmt_wrapper``
extension. See :ref:`development`.

**3. Stateless post-quantum signatures (SLH-DSA and ML-DSA).**
New addresses default to ``ml_dsa_44`` for daily use; ``slh_dsa_sha2_256s`` is
the critical/high-value tier; XMSS^MT is the daily fallback. SLH-DSA and ML-DSA
are stateless - no one-time-key index, no tree height and no key exhaustion - so
an address is a 64-byte Keccak-512 hash and the verifier dispatches on
public-key length (SLH-DSA 64 B; ML-DSA 1,312/1,952/2,592 B; XMSS/XMSS^MT
67 B).

* ``qsc.crypto.slhdsa`` is the scheme registry (``SCHEMES``, ``SIGNATURE_TYPES``,
  ``scheme_from_public_key``) and provides a wallet-shaped ``KeyPair`` for all
  four schemes. ``qsc.crypto.address`` implements the QRL 2.0 64-byte address
  (``Keccak-512("QRL-ADDR-v1" || pk)[-64:]``) and its QIP-55 string form.
* Transactions with a stateless public key have ``ots_key is None``; OTS
  validation, reservation and the reserved-key sweep apply only to
  XMSS / XMSS^MT.
* Wallet items store the public key for stateless schemes because an ML-DSA
  public key is not derivable from its secret key (SLH-DSA's is). Back stateless
  keys up from the hexseed.
* ``PublicAPIService.ParseAddress`` reports the generic ``PQC`` scheme for
  64-byte addresses, because the scheme is not encoded in the address.
* Genesis and premine use the critical scheme; ``tools/create_genesis.py``
  rebuilds the block and writes the premine secret keys to
  ``~/.qsc/genesis_keys.json`` (outside the repository).

Throughput and signature size
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Throughput is bounded by the block byte/time budget, not by XMSS verification
(~1.5 ms). The block-size controller floor is 8 MiB with a 16 MiB cap and a 60 s
block time, giving roughly 50-100 TPS at ~2.7 KiB per transfer. Increasing the
byte budget does not change emission or difficulty.

Signature size is set by the scheme. A standard XMSS signature is
``(height + 68) * 32 + 4`` bytes (2,372 B at height 6; 2,564 B at height 12);
XMSS^MT scales with ``(layers * len + height) * n``. Measured large-tree sets
(Apple silicon, SHA-2):

* ``XMSSMT-SHA2_20/2_256`` - 2²⁰ keys, 4,966 B signature, keygen 1.5 s,
  sign 2.5 s, verify 1.2 ms. Default large-tree backend.
* ``XMSSMT-SHA2_20/4_256`` - 2²⁰ keys, 9,254 B, keygen 0.04 s, sign 0.15 s,
  verify 2.2 ms.
* ``XMSSMT-SHA2_20/2_192`` - 2²⁰ keys, 2,958 B (NIST Level 3 - **not used**;
  the chain targets Level 5).
* ``XMSSMT-SHA2_24/4_256`` - 2²⁴ keys, 9,382 B, keygen 0.06 s, sign 0.26 s,
  verify 2.1 ms (not enabled; needs a reference ``params.c`` entry).

QSC targets **NIST Level 5** for critical keys: SLH-DSA-SHA2-256s (n=32) is used
for critical/high-value addresses and for the genesis/premine. Daily addresses
default to ML-DSA-44 (NIST Level 2, ~2.4 KB signatures); the XMSS^MT
``20/2_256`` set (SHA-256, a NIST SP 800-208 approved set, 2²⁰ keys and
~4,966 B signatures) is the daily fallback. Explicit lower heights use standard
XMSS with SHA-256, and the 192-bit (Level 3) sets are available for measurement
but are not used. The default single-tree height is **20** when requested
through the XMSS^MT backend; a literal single-tree height 20
(``XMSS-SHA2_20_256``) is also SP 800-208 compliant but costs ~1.7 hours to
generate a key, so the XMSS^MT backend is used for the fallback instead.

For comparison, ECDSA/Schnorr signatures are 64-72 B because they are reusable
and **not** post-quantum. Hash-based signatures are inherently multi-KiB, so
daily transactions use the stateless lattice scheme ML-DSA-44 (~2.4 KB) and
SLH-DSA remains the conservative critical tier (~29.8 KB).

Native dependencies
~~~~~~~~~~~~~~~~~~~

The native PoW/crypto libraries must be built with specific flags (bundle +
``-undefined dynamic_lookup``, ``-DFORCE_USE_HEAP``, LevelDB ``-frtti``). See
:ref:`development`.

Upstream changes adopted (v4.0.5 → v4.0.12)
-------------------------------------------

The following upstream fixes and improvements were merged while preserving the
differences above:

* **Address validity pinned in-tree.** ``qsc.crypto.misc.address_is_well_formed``
  reimplements the qrllib v1.2.4 consensus rule so a ``pyqrllib`` upgrade cannot
  change address validity; ``AddressState``, ``OptimizedAddressState``,
  ``MultiSigAddressState`` and ``PublicAPIService.ParseAddress`` use it.
  ``pyqrllib`` is pinned to 1.3.2.
* **Transaction pool optimisation.** Byte-size accounting for the transaction
  and pending pools, and validation against the *upcoming* block height.
* **P2P enhancements.** ``RequestedHash`` extracted for message-receipt
  tracking, incoming-transaction ignore lists, and per-IP transaction-push
  rate limiting on the public API.
* **Transaction/block size limits.** ``validate_size`` / ``max_size_limit`` for
  transactions and a maximum block-size limit.
* **Multisig fixes.** Clean rejection of transfers to a nonexistent multi-sig
  address, ``add_chain`` re-persist fix, and token-balance overflow checks.
* **Token supply check.** The sum of a token's initial balances must fit in a
  ``uint64``.
* **OTS key-reuse detection** beyond the first bitfield page.
* **Indexer.remove()** now iterates keys instead of ``(key, value)`` pairs.
* **Wallet daemon:** lattice public-key mapping fix and wallet-version
  migration on decrypt.
* **CLI:** ``tx_transfer --message_data`` is optional.
* Assorted docstring/flake8 cleanups and new regression tests.

Working with upstream
---------------------

Because the trees differ only by the rename and our deliberate changes, a new
upstream release can be merged with a 3-way merge:

1. Normalise the upstream tree (``qrl`` → ``qsc``), protecting ``pyqrllib``.
2. Three-way merge each file: ``ours`` / ``normalised base`` / ``normalised
   latest``.
3. Resolve conflicts — expect them in files where we diverge (``config.py``,
   ``crypto/xmss.py``, ``daemon/walletd.py``, ``services/PublicAPIService.py``).
4. Fix any over-normalised identifiers (e.g. ``qrlnode`` must not become
   ``qscnode``, ``set_qrl_dir`` must not become ``set_qsc_dir``).
5. Update the suite and re-run it (``pytest tests/``).

See :ref:`development` for the test/build setup.
