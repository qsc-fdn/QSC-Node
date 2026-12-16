.. _network-config:

Global network configuration
============================

QSC nodes need a small amount of shared, updatable information (seeds,
checkpoints, the update channel, and announcements about protocol changes).
That information may be hosted on an untrusted cloud server. This page
describes a safe design and, more importantly, how to keep it manageable.

The reference implementation lives in ``qsc.network_manifest`` and
``tools/qsc_config.py``.

Core rule
---------

**Consensus-critical values are never mutated by a remote fetch.** A cloud
config can distribute *hints and operational policy*; a change to the genesis
hash, the signature rules or the block rules is a protocol upgrade that the
software must already support and that takes effect at a block height.

Three classes of settings
-------------------------

.. list-table::
   :header-rows: 1

   * - Class
     - Examples
     - How it changes
   * - **immutable**
     - genesis hash, address format, network id
     - Only by a new network/genesis and a new software line. A mismatch is
       fatal: the node refuses to start or refuses the manifest. Never merged.
   * - **consensus**
     - supported signature schemes, activation heights, block limits, OTS
       reserve
     - Announced by the manifest, enforced at an activation height by
       software that already implements the rule. Never applied on fetch.
   * - **operational**
     - seeds, signed checkpoints, update channel URL, API endpoints
     - Applied live from a signed manifest, from a fixed whitelist, and
       always overridable locally.

If a key appears in more than one class, update is refused.

Manifest
--------

A manifest is a JSON document with a canonical encoding, a monotonic sequence,
a validity window, and threshold signatures. Signatures cover a
domain-separated canonical encoding of the envelope (``QSC-NETWORK-MANIFEST-V1``
plus the payload hash), so the payload cannot be swapped after signing.

.. code-block:: json

    {
      "manifest_version": 1,
      "network_id": "qsc-mainnet",
      "sequence": 42,
      "issued_at": "2026-10-24T00:00:00Z",
      "expires_at": "2027-01-22T00:00:00Z",
      "min_client_version": "1.2.0",
      "payload": {
        "immutable": {
          "genesis_header_hash": "<hex>",
          "address_format": "qrl2-64"
        },
        "consensus": {
          "activation_height": 123456,
          "signature_schemes": ["ml_dsa_44", "slh_dsa_sha2_256s"]
        },
        "operational": {
          "seeds": ["1.2.3.4", "5.6.7.8"],
          "update_channel": "https://updates.example/qsc"
        }
      },
      "payload_hash": "<keccak512 of canonical payload>",
      "signatures": [
        {"key_id": "classical-1", "algorithm": "ed25519", "signature": "<hex>"},
        {"key_id": "pq-1", "algorithm": "ml_dsa_44", "signature": "<hex>"}
      ]
    }

Verification performed by every node, on every fetch
----------------------------------------------------

1. Structural checks and ``manifest_version``.
2. ``payload_hash`` matches the canonical payload (Keccak-512; the old SHA-256
   value is still accepted for existing signed manifests).
3. At least ``threshold`` distinct, cryptographically valid signatures from
   keys in the compiled keyring (fail-closed on any invalid signature).
4. The manifest is fresh (``issued_at``/``expires_at`` with a small clock-skew
   tolerance) and its ``sequence`` is greater than the persisted high-water
   mark (rollback/freeze protection).
5. ``network_id`` and every ``immutable`` value match the compiled constants.
6. Only then: keep it as last-known-good, apply whitelisted ``operational``
   keys, and return the ``consensus`` section for scheduled activation.

Any failure keeps the previous last-known-good manifest until it expires, then
the node logs loudly and stops trusting remote data. It never fails open, and
it never needs the config server to start or to validate blocks.

Activation of consensus changes
-------------------------------

* The manifest announces ``activation_height``; it does not switch behaviour.
* The software ships support **before** the height. Nodes below
  ``min_client_version`` must refuse to follow past the activation height
  (fail-stop) instead of diverging.
* Run **dual verification** (old and new rules) during the transition; switch
  acceptance at the height. This is an ordinary hard fork, validated by
  consensus.
* Never replace a signature scheme immediately on fetch: on-chain transactions
  must stay valid under the rules that were active when they were included.

.. warning::

   A remote change to the genesis hash is a **new chain**. A node that adopts
   it silently partitions from the network. The chain identity is taken from the
   genesis block the node loaded and only compared against the manifest, so
   treat a manifest disagreement as fatal. The compiled-in
   ``config.genesis_header_hash`` is legacy: it is used only below
   ``chain_id_activation_height`` (see :ref:`chain-id`).

Managing the complexity
-----------------------

Keep the global surface tiny and move the complexity into tooling and CI.

**1. Minimise what is global.** Only a handful of keys belong in the manifest.
Everything else (ports, wallet policy, mining settings, API toggles) stays in
``~/.qsc/config.yml`` with compiled defaults. If a setting does not need
network-wide agreement, it does not belong in the manifest.

**2. Edit one source of truth, generate the rest.** Keep a commented
``network.yaml`` per network in the repo. CI renders the canonical payload,
validates the schema and immutability, and produces the manifest. Humans never
hand-edit signed JSON. Use profiles (``mainnet`` / ``testnet`` / ``devnet``)
that share a base and override only what differs.

**3. Make review risk-aware.** The reference tool groups changes by class:

.. code-block:: console

    $ qsc-config diff old.json new.json
    [consensus]
      activation_height: 1000 -> 2000
    [operational]
      seeds: [...] -> [...]
    NOTE: consensus changes take effect at their activation height only.

``immutable`` changes exit non-zero (CI fails), so a typo cannot fork the
chain. Add the diff to every config PR.

**4. Threshold signing without heroics.** Generate/keep root keys offline or in
HSMs; require M-of-N signatures and a **hybrid** classical + post-quantum set
(``ed25519`` + ``ml_dsa_44``). Use established tooling (HSM/Cloud KMS, an
offline signing ceremony, or a small signing service that only ever returns a
signature over an already-reviewed payload hash). Rotate keys in two phases:
the old threshold signs the new key set, then the new set takes over. Distribute
the new trust roots with software releases, not with the config server.

**5. Publish append-only and mirror it.** Write each manifest to a transparency
log and mirror it on several hosts/CDNs. Nodes and monitoring gossip the
manifest hash and sequence; two different manifests with the same sequence are
an alarm (equivocation), even if each is correctly signed.

**6. Give operators one screen.** The node should print the effective sequence,
signers, hash, next activation height and the source of every value at startup
and on refresh, and support a no-write check::

    qsc-config verify manifest.json --keyring keyring.json --threshold 2 \
        --expected-immutable immutable.json --last-sequence 41
    qsc-config show manifest.json

Local overrides are allowed for operational keys only; locked keys cannot be
overridden. ``--check-config`` renders the diff without applying it.

**7. Separate software delivery.** The manifest may advertise
``min_client_version`` and ``update_channel``; it must never deliver code.
Release metadata is protected separately with a TUF-style scheme: threshold
role keys, expirations, monotonic versions, hash-pinned artifacts and
reproducible builds. Nodes download to a staging directory and verify; install
is operator-approved, or automatic only behind that full verification plus a
staged canary rollout with rollback.

**8. Roll out in stages.** sequence bump → transparency log + mirrors → canary
nodes → observe → (for consensus changes) activation height → full enforcement.
Keep a halt switch for non-consensus features; it must never be able to rewrite
history or bypass verification.

Node integration
----------------

``qsc-node`` fetches and verifies the manifest before the P2P layer starts::

    qsc-node --manifest https://config.example/qsc/network.json \
             --manifest-keyring ~/.qsc/manifest_keys.json \
             --manifest-threshold 2 \
             --manifest-refresh 3600

    # Verify only; print the report, apply nothing, exit 0/1.
    qsc-node --check-config --manifest ... --manifest-keyring ... --manifest-threshold 2

Behaviour:

* ``--manifest-threshold`` defaults to **2**. A single signer is rejected unless
  the explicit development flag ``--allow-single-signer`` is passed.
* Remote manifests must use ``https://``; redirects to any other scheme are
  refused. Fetches use a short timeout and are not performed on the reactor
  thread.
* Whitelisted ``operational`` values are applied before ``start_listening``:
  ``seeds`` are *merged* into ``config.user.peer_list``; ``update_channel``,
  ``checkpoints`` and ``api_endpoints`` are exposed as
  ``config.user.manifest_*``. Local overrides still win. Values are schema
  validated and capped (256 seeds, 10k checkpoints, HTTPS update channel, 64
  API endpoints); a malformed manifest is rejected and the last-known-good is
  kept.
* Signed ``checkpoints`` (``[{"height": 123, "hash": "<hex>"}]``) are enforced
  twice: ``ChainManager.add_block`` rejects a block at a checkpoint height whose
  hash differs, and after sync ``verify_checkpoints`` compares the mainchain.
  A conflict is fail-stop (startup refuses, or a running node stops when a
  refresh reveals the conflict).
* The same checkpoints are the retention anchor. A header hash commits every
  ancestor, so the lowest checkpoint also fixes everything below it: those
  blocks' quorum certificates stop being required
  (``checkpoints.certificate_verification_floor``) and a node drops them once
  the checkpoint covers them. Shipping a checkpoint is therefore what makes
  history prunable and what lets a node that is far behind bootstrap from that
  checkpoint instead of replaying it. A node with no checkpoint in its manifest
  behaves as it always has: every certificate checked, nothing pruned, full
  sync from genesis.
* Order matters: a node only skips a certificate because *its* manifest covers
  it, so the checkpoint must reach the whole network before any node prunes the
  history below it. A node that is still on an older manifest rejects the
  pruned blocks, which is the same fail-stop exposure as any other checkpoint
  conflict, not something pruning introduces on its own.
* The last-known-good manifest and its sequence are cached atomically in
  ``~/.qsc/network_manifest.json``. A restart cannot replay an older manifest.
* A fetched manifest with a bad signature, malformed fields, invalid
  checkpoints, a mismatched ``immutable`` value, the wrong ``network_id`` or an
  expired window is **fatal** unless a valid cached manifest exists. The manifest
  is validated *before* it is cached or applied. Network/IO failures fall back to
  the cache and never stop block validation.
* The ``consensus`` section is only logged (including ``activation_height``);
  it is never applied on fetch.
* ``--manifest-refresh N`` re-runs verification every ``N`` seconds; ``0``
  disables it. Refreshes never crash the node.
* Trust roots live in ``--manifest-keyring``. Ship that file with software
  releases (or provision it out of band); never fetch it from the config
  server.

Software updates
----------------

Binaries are delivered separately. ``tools/qsc_release.py`` verifies TUF-style
release metadata: threshold signatures over a domain-separated canonical
document, an expiry window, a monotonic sequence, and per-artifact size and
Keccak-512 digest (``keccak512``; old ``sha256`` metadata is still accepted).
The config server never serves binaries or trust roots, and release
keys are a separate offline keyring from the manifest keys.

.. code-block:: console

    qsc-release verify release.json --keyring release_keys.json --threshold 2 \
        --last-sequence 4

    qsc-release check-artifact release.json --keyring release_keys.json \
        --threshold 2 --name qsc-node-1.3.0.tar.gz \
        --file ./staging/qsc-node-1.3.0.tar.gz

Artifact names are validated (no path separators, ``..`` or control
characters) so a metadata file cannot escape the staging directory.

Workflow: download the metadata and artifact to a staging directory, verify the
metadata and then the artifact hash, and only then install. Installation is
operator-approved, or automatic behind the same verification plus a staged
canary rollout and rollback. Use a TUF-style release process (separate
root/targets roles, expirations, rotation) for the keyring itself.

Failure modes
-------------

.. list-table::
   :header-rows: 1

   * - Failure
     - Mitigation
   * - Config host compromised
     - Untrusted transport; threshold signatures; transparency log; mirrors.
   * - Signing key compromised
     - Threshold, HSM, overlap rotation, revocation via software release.
   * - Replay / rollback / freeze
     - Monotonic sequence, persisted high-water mark, expiry.
   * - Split view / partition
     - Log sequence and hash; gossip; consensus unchanged until activation.
   * - Clock skew
     - Height-based activation; wall clock only for validity windows.
   * - Malicious peer set
     - Merge hints, cap the share from one source, keep local scoring and
       overrides (eclipse defence).
   * - Supply-chain attack on updates
     - TUF metadata, reproducible builds, staged rollout, separate keys.

What never to do
----------------

* Mutate the genesis hash or signature rules from a fetched config.
* Sign with a single key on a single host, or auto-execute binaries served by
  the config server.
* Replace the peer set wholesale from remote config.
* Apply consensus changes on fetch instead of at an activation height.
* Fail open when verification, freshness or sequence checks fail.
