Keccak-512 migration plan
=========================

Scope and limits
----------------

* Change every SHA-256 call in ``src/qsc`` to legacy Keccak-512 (64-byte
  digest via pycryptodome ``Crypto.Hash.keccak``, ``digest_bits=512``).
  Address rule stays ``Keccak-512("QSC-ADDR-v1" || pk)[-64:]``.
* Use full 64-byte outputs. No truncation.
* Gate consensus changes with one constant, ``KECCAK512_ACTIVATION_HEIGHT``
  in ``src/qsc/core/pos.py``. Pick the final value when the release is ready
  (for example 4,000, above the current tip near 2,900). Blocks below it stay
  on SHA-256.
* Exceptions that can not change: the hash inside SLH-DSA-SHA2-256s and
  ML-DSA signatures (fixed by FIPS 205/204). The scheme name
  ``slh_dsa_sha2_256s`` stays. The SHAKE-256 address display checksum is not
  SHA-256 and stays.

Phase 1: hash helper and fork switch
------------------------------------

* Add ``keccak512(data)`` to ``src/qsc/crypto/misc.py``. Keep ``sha256`` for
  pre-fork data.
* Add ``hash_for_height(data, height)`` and ``hash_at(data, height)`` helpers
  that pick SHA-256 below the fork and Keccak-512 at or above it.
* Bump header and transaction versions at the fork so old and new rules never
  mix.

Phase 2: consensus data (64 bytes at and after the fork)
--------------------------------------------------------

* Block header (``BlockHeader.py``): header hash, previous hash, Merkle root,
  state root and certificate digest become 64 bytes. New header version.
  Parent link at the fork boundary accepts the old 32-byte parent.
* Transactions (``core/txs/*``, ``Transaction.py``): tx id, payload hash,
  signature digest, multisig hashes, timelock id/secret hash and token tx hash
  become 64 bytes. Old 32-byte forms remain valid only for old data. Signing
  wallets ask the node for the height.
* Merkle tree (``misc.py``): leaves, nodes and root use Keccak-512, so roots
  are 64 bytes.
* State tree (``state_tree.py``): node, leaf, empty and key hashes are 64
  bytes. Tree depth stays 256; the path uses the first 256 bits of the
  64-byte key and the leaf commits the full key. State root rebuilds at the
  fork from the same account data. Snapshots and proofs get a version bump;
  old ones still load.
* PoS and finality (``pos.py``, ``finality.py``, ``validator_registry.py``,
  ``policy.py``, ``delegation.py``): registry/book digests, epoch seed, draws,
  committee seed, certificate digest, vote identity, and the fixed
  registry/policy/delegation addresses become 64 bytes. Epochs use the rule
  at the epoch start height. Registry accounts move to the new addresses at
  the fork height.
* Parsing and length checks in ``ChainManager``, ``finality``, ``p2p``,
  ``SlashTransaction``, ``BlockMetadata`` (only hash fields, not difficulty)
  accept 32-byte legacy or 64-byte new values by height.
* Chain ID stays as it is: it derives from the unchanged genesis, so pre-fork
  and post-fork signatures keep one network identity.

Phase 3: non-consensus hashes (versioned)
-----------------------------------------

* Wallet encryption (``AESHelper.py``): new keystore version with Keccak-512
  key derivation. Old files still decrypt with the legacy path.
* P2P (``pq_handshake.py``, ``compact_block.py``, ``p2pprotocol.py``):
  transcript, fingerprint and short ids move to Keccak-512. Fingerprints
  become 128 hex characters. Protocol version bump and trusted-identity lists
  accept both lengths. Compact block ids switch at the fork.
* Network manifest and release verifier: manifest payload hash and artifact
  digests use Keccak-512. Verifier accepts old ``sha256`` metadata for
  existing releases. Config and docs update.

Phase 4: tooling and data
-------------------------

* Update ``cli.py``, ``walletd.py``, ``DaemonHelper.py`` defaults (address
  hash function, signing height).
* Keep the packaged genesis and checkpoints as SHA-256 history. New
  checkpoints at or after the fork store 64-byte hashes. Update
  ``run_node.py`` seeds/checkpoint handling if a new checkpoint is added.
* Update wire, state commitment, finality, governance, attester, network
  config and release docs; update CHANGELOG. Keep the audit report note in
  sync.

Phase 5: checks
---------------

* Update test vectors and doctests that hard-code SHA-256 values; add
  fork-boundary tests (block H-1 old, block H new; SMT proofs; tx signing;
  finality; wallet legacy/new; config fingerprints; manifest; release
  verifier).
* Run focused suites: crypto address, wire format, state root/tree, PoS,
  Miner, Finality, OpenMembership. Smoke-test a local node through the fork
  height in a temp directory.
* Report what passed and what was not checked (live chain migration and real
  peer upgrade are not tested).
* Do not touch the six unrelated uncommitted files in the main checkout.
