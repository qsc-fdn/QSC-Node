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
* **XMSS^MT** signing is disabled by default (``WITH_XMSSMT = False``); the
  released ``pyqrllib`` does not expose an XMSSMT signature type. See
  :ref:`development`.
* **Default peer list is empty.** Upstream ships hardcoded public peers;
  we ship none and expect peers to be configured explicitly.
* **Genesis** was regenerated with a valid XMSS descriptor byte and the
  hardcoded genesis header hash was updated to match.
* Configuration defaults differ (ports, genesis parameters, etc.).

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
