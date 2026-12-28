=========
Changelog
=========

Version 0.1.0
=============

Changed
-------

- Consensus hashes move from SHA-256 to legacy Keccak-512 (64-byte digests)
  from block 3,100 (``pos.KECCAK512_ACTIVATION_HEIGHT``). Header and transaction
  versions become 2 at the fork, with 64-byte transaction ids, Merkle roots,
  state roots, state-tree keys and nodes, PoS draws, finality votes and
  certificates, and moved reserved registry/policy/delegation addresses. Blocks
  below 3,100 keep SHA-256 and old snapshots and proofs still load. Wallet
  encryption writes version 3 (QSCW3, Keccak-512 derivation) and still reads
  old payloads. P2P fingerprints are 128 hex characters, trusted-identity lists
  accept both lengths, and the manifest/release verifier uses Keccak-512 while
  accepting old SHA-256 metadata.
- The version string is ``0.1.0`` in ``qsc.__version__``, the package metadata
  and the image. It was ``1.5.0``, which was a legacy number.
- The second audit pass is fixed from block 1,460. Delegated stake counts once
  in consensus weight. Fork choice reads the certificates committed in the
  blocks, not local votes. The epoch seed and attester draw follow the parent
  branch. A free attester needs 50 QSC of its own and its reward is paid out,
  not auto-staked. A liveness penalty pays a named reporter. A slash costs two
  signature checks.
- The third audit pass (BDPoS) is fixed from block 1,460. A liveness charge that
  burns the stake behind a delegation cuts the same amount from the delegation
  book, and carries the cut so a revert restores it. A delegation must be at
  least 10 QSC. A slash drops the entries that point at the slashed key.
- The fourth audit pass (speed and memory) is fixed. It changes no rule and no
  state root, so it needs no fork height. A stake read and the matching pending
  reward cost one state proof, and the state tree keeps its node cache across
  blocks. A vote scores only the vote sets that changed, and old sets are
  pruned. An account no longer rebuilds its counter table on each load. The
  state-root overlay groups the writes of a block by address once. A block
  removes its transactions from the mempool in one pass. A missing database key
  returns ``None`` instead of raising.
- The free attester tier is open again from block 2,420
  (``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``). From block 1,460 to 2,419 a
  new attester key needed 50 QSC of its own stake; from 2,420 registration and
  the draw need no stake, so an ordinary user with no QSC can join. The reward
  still goes to the spendable balance and never auto-stakes.
- A new node joins the live chain with one command. ``qsc-run-node`` uses the
  mainnet seeds and their built-in P2P identities when no ``--peer`` is given,
  imports the state snapshot at the built-in checkpoint (block 2,315) and
  follows the chain from there. A validator runs ``--no-start`` first, funds the
  printed address with the 1,000 QSC bond, then runs ``--register --force``; an
  attester runs ``--register`` once and needs no coin. Without ``--name`` the
  command reuses the latest home for the role.
- A registration claims the public address the node serves on, found by the
  node itself (``QSC_PUBLIC_IP`` overrides it). A node with
  ``p2p_pq_trust_registry_claims`` accepts a peer whose source address an
  active registry entry claims, so the seeds accept a new validator or attester
  with no edit on the peer. The setting defaults to off; the generated mainnet
  config turns it on.
- A node far behind a peer starts fast sync from the checkpoint instead of
  replaying from block 1. Fast sync fetches one epoch of prior headers in
  parallel, so the epoch seed walk can reach its anchor. The checkpoint block's
  own certificate is exempt because the checkpoint hash pins it. Transactions
  in blocks below 1,200 may use the older registration payload forms, so
  history still replays from block 1. A node with no finality keyring file
  builds its keyring from the on-chain registry.

Version 1.5.0
=============

Dynamic fee market.

Added
-----

- Four runnable tutorials in ``Tutorial/``: run a node, create a wallet, mine
  without staking, and stake to earn (delegation, un-staking and what the two
  penalties cost). They run on a throwaway one-validator devnet built by
  ``Tutorial/devnet.py`` - the packaged mainnet chain has three validators whose
  signing keys are not shipped, so a fresh checkout cannot mine or stake on it -
  and every notebook step is also a ``devnet.py`` subcommand for shell use. The
  helper signs transactions against the devnet's own genesis because the shipped
  CLI derives its signing chain ID from the packaged mainnet genesis, which any
  other chain rejects.
- ``tests/tutorials`` runs each notebook end to end, in its own process and on
  its own devnet and port, as a separate CI step. The notebooks assert the
  numbers they print, so a change that breaks a documented step fails the
  revision that broke it rather than a reader's Colab session.

Changed
-------

- The node ships its genesis. ``src/qsc/core/genesis.pb`` (the pinned mainnet
  block) and ``src/qsc/network/mainnet/validators.yml`` (the bootstrap validator
  registry) are part of the package and the image, and ``main`` loads the
  registry when ``config.yml`` does not set ``pos_validators``. Before this a
  fresh install had no genesis and fetched one from peers if it could, and a
  container with an empty data directory computed a different genesis state root
  and refused to start with ``Genesis state root mismatch``. The registry is
  public chain data — the genesis root commits to it — so nothing secret is
  shipped.
- The version is one string again: ``1.5.0`` in ``qsc.__version__``, the package
  metadata and the image. It was ``1.0.0`` in all three while the changelog said
  1.5.0, so a deployed node reported a version that identified no release.
- The Compose file leaves ``QSC_ALLOW_INSECURE_API`` empty, and
  ``docker/entrypoint.sh`` sets it to ``1`` only on testnet and devnet. The node
  refuses a non-loopback API without TLS, so on mainnet the container exits at
  startup until the operator sets ``QSC_ALLOW_INSECURE_API=1`` or configures
  the TLS files. Terminate TLS in front of the port, or configure TLS, before
  exposing it to the internet.
- Consensus accepts only spendable addresses. ``crypto.misc.address_is_well_formed``
  now allows just the two forms this chain can actually spend from: a 64-byte
  stateless account address and the 39-byte multisig address (descriptor
  ``11 00 00``, SHA2-256 checksum). Legacy 39- and 71-byte descriptor addresses
  (XMSS, XMSS^MT, SHA-512) are refused, including when they appear in a token's
  initial balances or a transfer's recipient list. The rule existed to keep QRL
  mainnet's already-funded addresses valid after ``qrllib`` tightened its check;
  on a chain with no such history it only let coins be burned into an account
  whose signature no code path can verify.
- The liveness penalty rises from 1% to 10% of the bond (100 QSC per missed
  height). At 1% a missed slot cost about one block of proposer reward, which is
  cheaper than showing up; ten misses now exhaust a full bond, which is the
  point of the penalty.
- Governed namespaces live in one registry, ``policy.NAMESPACES``, mapping a
  namespace to a value reader and an optional apply hook. Validation, the
  known-namespace check and ``apply_update`` all read it, so a future knob (a
  consensus parameter, a feature gate) is one entry instead of edits in three
  places that can disagree. The accepted set and the record encoding are
  unchanged; a namespace the node does not know is still rejected, not ignored.
- Signature scheme ids ``6``–``15`` are reserved for algorithms adopted after
  genesis (``slhdsa.RESERVED_SCHEME_IDS``). Live ids are 2–5; a reserved id
  resolves to no scheme, so a node that predates an assignment rejects the
  transaction instead of guessing, and an id is never reassigned. A later
  adoption therefore takes the next free number instead of making a format
  decision under pressure.
- A signature scheme can be shipped ahead of its activation. New
  ``slhdsa.SCHEME_ACTIVATION_HEIGHTS`` maps an algorithm to its first usable
  height; until then the transaction gate, registration and the consensus
  verifiers refuse it even though the node can verify it, and an empty map (the
  default) keeps every supported algorithm live from genesis. Adoption stays a
  code change -- an old node cannot follow a block that carries a scheme it
  cannot verify -- but it becomes a scheduled height that ships a release early
  instead of an emergency cutover.
- The list of verifiable algorithms lives in one place, ``slhdsa.SUPPORTED_ALGORITHMS``,
  which ``pos``, ``finality``, registration, slash evidence and the manifest all
  read. They were five separate literals, which is how ``ed25519`` ended up
  accepted as a validator key but impossible to retire; a test now pins
  ``policy.SIGNATURE_SCHEME_KEYS`` to that list.
- Re-enabling a retired signature scheme waits four times as long as retiring
  it. ``policy.POLICY_REENABLE_MIN_DELAY`` (40,000 blocks, four weeks at the
  60-second target) replaces the ordinary 10,000-block window for an ``enabled``
  entry that follows a ``disabled`` one, judged against the record already in
  force: a retirement promised to holders cannot be reversed inside that window,
  and a key that leaked while the scheme was out of service does not become
  spendable again without notice. Retiring again, or enabling a scheme that was
  never retired, keeps the ordinary delay. ``PolicyUpdateTransaction`` passes the
  record so this is enforced at proposal validation.
- A retired signature scheme cannot be registered. ``RegisterValidatorTransaction``
  refuses an algorithm disabled at the registration height, since a key under a
  retired scheme can bond into the registry and never sign a proposal, which
  would let a retire-then-register flow wedge proposer selection for the price
  of the bond. Validators registered before the retirement keep their entry; the
  gate is on new registrations only.
- Retiring a signature scheme now retires it for consensus, not only for
  transactions. ``pos.verify_header``, ``pos.verify_attestation`` and
  ``finality.verify_vote_signature`` / ``verify_certificate`` take the policy
  record their caller already resolved, and a signature under a scheme disabled
  at that height fails there, so a validator whose key uses a retired scheme can
  no longer propose, attest or be counted in a certificate after the entry's
  ``effective_height``. Block validation reads the record from the parent's
  state root, so no extra state lookup is added; a node that cannot resolve it
  retires nothing instead of halting. ``ed25519`` is now a retirable scheme key
  too: it is accepted as a validator key and was previously impossible to
  disable. A missing record, scheme or height still means "not retired", which
  keeps replay of pruned history and pre-genesis calls behaving as before.
- QRL names that had leaked into the interface are gone. The CLI program name,
  its ``--help`` strings and the walletd descriptions say QSC; the data-directory
  option is ``--qscdir`` instead of ``--qrldir``; the root logger is ``qsc``;
  and the data-directory files are ``slave.qsc`` / ``banned_peers.qsc``. The
  documentation uses QSC as the unit throughout (it still said QRL for the
  40M/60M allocation and the 100M cap, and carried a stale 10,000 minimum stake
  from before the bond cut) and spells the tool ``qsc-cli``. Operators must
  update anything that passes ``--qrldir``; an existing data directory keeps
  its contents, but the slave and ban-list files are re-created under the new
  names. Retained on purpose: ``QRLNode`` and the ``qrllib`` compat module.
- The account address is derived under this chain's own domain tag. The
  preimage moves from ``Keccak-512("QRL-ADDR-v1" || pk)[-64:]`` to
  ``Keccak-512("QSC-ADDR-v1" || pk)[-64:]``, so a key that hashed to one address
  on QRL no longer does here and the two chains cannot share an address space.
  Nothing else about the format changes: still one bare 64-byte hash with no
  descriptor, no version byte and no in-band checksum, and still scheme-free —
  the tag is a namespace, not a security parameter. Every derived address moves,
  so regenerating the genesis is mandatory rather than optional: the fixture,
  the pinned ``base64_string`` and the packaged ``genesis.pb`` are rebuilt in
  the same commit with the same premine keys, so the same ten founders and the
  treasury hold the same allocation at new addresses. Anything that stored a
  literal address derived under the old tag — an allocation file, a published
  QR code, a saved contact — has to be re-derived from its public key.
- The minimum bond drops from 10,000 to 1,000 QSC. ``pos.MIN_STAKE`` is also
  ``REGISTRATION_BOND``, so the same number is both the proposal threshold and
  the price of a registry slot: a full 1,024-entry registry now locks 1.024M QSC
  (2.56% of the 40M genesis supply) instead of 10.24M (25.6%), which is what
  kept the set from ever filling on a small network. A schedule that decayed the
  bond with height was rejected: registration moves the bond into staked
  balance, so a fresh registrant always starts at exactly the bond and a
  decaying eligibility threshold alone could never admit anyone new, while a
  decaying bond would only make the registry cheaper to spam later, when it is
  fullest. The liveness penalty follows the bond (10 QSC per miss instead of
  100), and ``finality_min_stake`` / ``pos_min_stake`` are display-only mirrors
  that move with it. Consensus constant: it is frozen at genesis.
- A stuck transaction can be replaced. ``TransactionPool.add_tx_to_pool``
  accepts a transaction from the same sender with the same nonce when it pays at
  least 10% more (and at least one shor more) and its fee per byte does not
  fall, and evicts the one it replaces. Before this, a sender whose fee was
  below the risen base fee had no recourse, and because the miner orders a
  sender's transactions by nonce, that one transaction also blocked every later
  one from the same account. Replacement is pool policy: no consensus rule
  changed, so it applies to the running chain without a fork.
- The block header carries the fields it was only implying. A ``round`` field
  replaces ``extra_nonce`` (where the proposal round used to travel) and is now
  part of the header hash, so two proposals at one height can no longer share a
  block identity; ``mining_nonce`` and ``extra_nonce`` are gone (the first was
  never hashed at all), as is ``proposer_algorithm``, a string that nothing
  committed and that the validator registry already determines. A ``version``
  field names the header layout, and a ``version`` field in the transaction
  envelope names the envelope: both are committed by the signature and the
  transaction hash, so the next format change is a version number instead of
  another activation-height gate. ``HEADERHASH_DOMAIN`` moves to
  ``QSC-HEADER-V2`` and ``BlockHeader.set_nonces`` is now
  ``update_header_hash``. Regenerating genesis and the pinned
  ``genesis_header_hashes`` is required (the test and testnet fixtures are
  updated in the same commit).
- The delegation book is committed by every root builder. ``build_persistent_tree``
  and ``state_root_from_state`` added the registry and policy leaves but not the
  book, so a node that reloaded its state while a delegation existed computed a
  root with the book leaf missing and disagreed with the peers it had just been
  in sync with. Both builders now commit the book. A snapshot export and import
  of a state with a delegation and an outstanding lock now round-trips to the
  same root, which is what the new tests pin. The book stays a single leaf on
  purpose: every block reads it whole to split rewards, so splitting it per entry
  would trade a rare O(N) write for a per-block O(N) proof.
- The reserved-key skip in the account loop of both root builders now covers the
  delegation book too. It is defensive rather than a fix: whether a reserved
  32-byte key passes ``address_is_valid`` depends on its first byte, and the
  registry key does, which is why it was already skipped.
- Timelocks are committed one leaf per lock instead of one blob per chain.
  ``timelock.TIMELOCK_SET_ADDRESS`` is gone: each record lives at
  ``timelock.entry_key(id)`` (a domain-separated hash of its id) and the local DB
  keeps one ``timelock_`` row per lock for enumeration and snapshot export. A
  block that creates or settles one lock now rewrites one small leaf rather than
  re-serialising every outstanding lock into the root, so the cost of a block no
  longer grows with the number of locks. This also fixes a restart with locks
  outstanding: ``build_persistent_tree`` and ``state_root_from_state`` did not
  rebuild the old set leaf at all, so a node that reloaded its state while a
  lock existed computed a different root from its peers.
- The finality certificate has exactly one home. ``BlockHeader.pos_certificate``
  is gone (wire number reserved): the bytes live in ``Block.pos_certificate`` and
  the header commits ``certificate_digest``, so the preimage no longer has a
  branch for "certificate in the header" and a block cannot encode the same
  certificate two ways.
- The transaction merkle root is domain separated: leaves are
  ``H(QSC-TX-LEAF || txhash)``, nodes ``H(QSC-TX-NODE || left || right)``, and the
  root commits the leaf count, so an internal node cannot be presented as a leaf
  and a duplicated last entry cannot reproduce another list's root. A one
  transaction block no longer has a merkle root equal to its transaction hash.
- Quorum certificates are a ``FinalityCertificate`` protobuf behind the same
  ``QSC-FINALITY-CERT-V1`` domain tag, with a ``version``. The per-signer
  ``algorithm`` string is gone: the verifier looks the scheme up in the registry
  entry for ``key_id``, which it already reads for the public key. Decoding is
  canonical-only, so a certificate has exactly one encoding and
  ``certificate_id`` digests the certificate rather than one of its encodings.
- The chain starts with its full rule set. Every ``pos`` activation height is now
  ``0`` (signed blocks, delegation, timelocks, proposal rounds, validator exit,
  liveness penalties, the live-set filter, the hardening batch) instead of
  switching on at 3,600 or 100,000, because the chain is generated from height 0
  and there is no pre-rule history to keep compatible. ``certificate`` is the one
  exception at ``2``: a certificate attests that its own height was finalised and
  genesis is never voted on, so block 1 is the first block that can certify a
  parent. From block 2 the chain therefore needs two thirds of bonded stake
  online before a proposer can extend it.
- A signed checkpoint is now the retention anchor for finality certificates.
  Because a header hash commits every ancestor, blocks below the lowest
  checkpoint no longer need their quorum certificate verified
  (``checkpoints.certificate_verification_floor``), and
  ``ChainManager.prune_block_certificates`` drops exactly those certificates:
  ``certificate_retention_blocks: 0`` now means "follow the checkpoint" instead
  of "keep everything", so old certificates go as soon as a manifest covers
  them. A node with no checkpoint configured checks and keeps everything, as
  before. ``fast_sync_enabled`` now defaults to ``true`` so a node that falls
  more than ``fast_sync_threshold_blocks`` behind bootstraps from the newest
  signed checkpoint rather than replaying history whose certificates peers have
  dropped; it only engages when a checkpoint is configured and the node does not
  already hold that height, so a running node never rewinds.
- Transactions name their signature scheme instead of leaving the verifier to
  infer it from the public-key length. The new ``signature_scheme`` field is
  required, must agree with the public key, and is bound into both the signed
  bytes and the transaction hash, so a signature cannot be re-read under another
  scheme by editing the field. Because the nonce is signed, a client sets it
  before signing and the miner never rewrites it. The rule applies from genesis
  (``pos.SCHEME_TAG_ACTIVATION_HEIGHT = 0``): it is a hard fork for wallets, so
  it ships with the chain that starts with it rather than being switched on over
  one whose users run the old client. ``qsc.crypto.slhdsa.resolve_scheme`` is the
  single dispatch point, so a future scheme with a colliding key length cannot
  change how an already-signed transaction is verified.
- Finality certificates moved out of block headers: from
  ``pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT`` a header commits only the
  certificate digest (``sha256('QSC-POS-CERT-V1' || certificate)``, the same 32
  bytes it always committed) and the certificate rides in the block body. Header
  hashes, proposer signatures and every pre-activation block are unchanged, but a
  header is ~3.9 kB instead of ~160 kB at a full committee, and old certificates
  become droppable data (``certificate_retention_blocks``, default 0 = keep).
- Consensus upgrades are named and height-gated: ``qsc.core.upgrades`` keeps the
  activation schedule (``chain_id``, ``bonded_staking``), commits it in the state
  on first load and refuses to start when ``config.yml`` disagrees with the chain,
  so a mis-scheduled node fails loudly instead of forking. State migrations are a
  registered, ordered plan (``StateMigration.migration_steps``) run by target
  version, instead of an ``if`` ladder inside ``ChainManager.load``.
- P2P encryption: opportunistic Falcon-1024 identity + ML-KEM-1024 handshake
  with HKDF-SHA256/AES-256-GCM frames, optional required mode and peer identity
  pins. Older peers fall back to the existing plaintext protocol. ``pqcrypto``
  is pinned to 0.3.4 for Falcon/ML-KEM support (ML-DSA/SLH-DSA names are
  handled compatibly). ``tools/p2p_smoke_test.py`` runs secure, fallback,
  required-mode and pin-mismatch two-node checks.
- Docker deployment: a multi-stage Python 3.12 image, Compose service with a
  persistent volume and health check, environment-variable entrypoint,
  ``.env.example``, metrics exposure and deployment documentation. Explicit
  ``--qrldir`` paths are now used exactly as supplied instead of appending
  ``-testnet``. The image build now uses the bookworm ``libsnappy1v5`` package,
  caps the ``pyqrllib`` compile to one job to avoid OOM in small Docker VMs,
  and declares Cython for the ``xmssmt`` build. The entrypoint can set
  ``p2p_pq_required`` and a comma-separated peer list from environment
  variables.
- Production assets: systemd unit, logrotate policy, cold backup/restore
  scripts, Prometheus alert rules, a loopback-only production config example,
  CycloneDX SBOM and dependency audit output.
- Mainnet ``genesis_difficulty`` is set to 600,000 for a ~10 kH/s launch
  target (60s blocks); the genesis header hash is unchanged. Testnet remains
  at 5,000.
- Non-loopback public API bindings now require TLS unless explicitly overridden
  for development.
- Bound transaction signatures to the chain ID, transaction type and nonce
  (``tx_signing_domain_enabled``, default true); legacy chains can disable it
  only during migration.
- Derive the signing chain ID (proposer headers, attestations/finality votes,
  transaction and staking payloads) from the genesis block the node loaded
  instead of the hand-maintained ``config.genesis_header_hash`` constant, which
  had drifted from the real genesis. The switch is a consensus change gated by
  ``chain_id_activation_height`` (default ``0`` = from genesis); below it the
  legacy constant is still signed and accepted. Existing networks must schedule
  a future height — see ``docs/chain-id.rst``.
- Added the PoS production activation runbook and configuration template.
- Added coinbase multi-recipient attester rewards behind
  ``pos_attester_fraction``, distributed to validators that attested to the
  previous block.
- Wired LMD-GHOST fork choice into active PoS reorg decisions via
  ``ChainManager.set_pos_state`` when a validator set is configured.
- Wired a PoS longest-branch fork rule into ``ChainManager`` behind
  ``pos_enabled``; PoW difficulty fork choice remains the default.
- Added PoS attestation signing/verification, 2/3 justification/finalization,
  and LMD-GHOST fork choice in ``qsc.core.pos``.
- Added a chain-stake-backed validator registry and stake-weighted proposer
  selection primitives for the next PoS activation milestone.
- Added signed proposer blocks for PoS testnet activation, with chain-bound
  signature verification and tamper rejection.
- Added a trusted-proposer testnet PoS path (``pos_enabled``) with a fixed
  block interval and QRandomX bypass; production PoS remains out of scope.
- Added ``--mining_pause`` and low-power longtest defaults (one thread,
  25 ms pause) to reduce local testnet CPU cost without changing consensus.
- Added recent-window TPS (user transactions/second) to the explorer status page
  and ``/api/stats``.
- Added request caps for address-history pages, snapshots and total-balance
  address lists.
- Guarded the wallet API against non-loopback exposure.
- Added optional bearer-token authentication for the public gRPC API;
  health checks remain exempt.
- Added optional native TLS for the public gRPC API and independent per-IP
  rate limits for block and snapshot responses.
- PushTransaction now verifies the full cryptographic signature before mempool admission.
- Added opt-in block-body pruning and LevelDB compaction for pruned nodes,
  plus sync timeout recovery without banning a responsive peer.
- Raised gRPC send/receive message limits to 32 MiB so nodes and clients can
  serve blocks containing thousands of post-quantum signatures.
- Added a live boundary harness (``tools/boundary_test.py``) covering exact
  balances, one-shor overdraw, zero fees, duplicate nonces, snapshot paging, and
  follower convergence.
- Added a live stress harness (``tools/stress_test.py``) covering funded
  transaction bursts, mempool drain, follower convergence, and state growth.
- State commitment V3: account leaves no longer embed paginated transaction and
  inbox history, preventing leaf size from growing with account history and
  repeated across the retention window. State version is now 4; existing
  testnet state must be recreated.
- P2P fallback accounting: PQ hello/ack bytes are included in ``bytes_sent`` so
  plaintext-fallback peers do not get disconnected by an over-subtracted ACK.
- Test fixes: scoped the global ``Qryptonight`` singleton patch in the mining
  API test; the legacy Qryptominer test is skipped on macOS ARM64 (where the
  native backend bus-errors) and must run on the production Linux target.
- Architecture hardening: YAML configuration now validates through a generated
  Pydantic model (with peer/PQ cross-field checks) and rejects unknown keys,
  invalid types, ports, peer IPs and numeric ranges at startup. Prometheus
  exposition now uses ``prometheus_client`` while preserving metric names,
  API throttling uses ``limits`` with a bounded in-memory LRU of client IPs,
  checkpoint snapshots use ``orjson`` plus optional ``zstandard``
  compression with transparent reading of legacy ``.json`` archives, and the
  gRPC/JSON proxy runs under ``waitress`` instead of Flask's development server.
  Encrypted, deduplicated restic backup/restore scripts and a daily systemd
  timer replace the tar-only backup path. gRPC servers expose the standard
  ``grpc.health.v1`` health service, and the Compose healthcheck uses it.
  Structured JSON logging is available through ``structlog`` (default in
  production), with optional Sentry error reporting via ``SENTRY_DSN``.
  NTP uses bounded ``tenacity`` retry/backoff and falls back to the system
  clock instead of terminating the node. Wallet/daemon writes take a
  cross-process ``filelock`` next to the wallet file. Added Hypothesis
  property tests for SMT order independence/proofs and snapshot codec
  round-trips, plus Testcontainers integration coverage for container health
  and height. Added ``buf`` protobuf lint, Ruff critical checks, selected
  mypy checks, pre-commit hooks and a CI quality job. Added Trivy image
  scanning, CycloneDX image SBOM generation and a cosign attestation helper.
  Added a tag-triggered GHCR release workflow with keyless signing, container
  runtime hardening, and a Docker healthcheck. Dependency hashes are pinned
  in ``requirements.lock`` and Dependabot tracks Python, Docker and GitHub
  Action updates. ``QRLNode``
  exposes finality, staking, account-proof and snapshot
  application methods so gRPC services no longer reach into ``_chain_manager``.
  Transaction classes carry their own legacy broadcast type, removing the P2P
  factory's dependency on every transaction class. Singletons support explicit
  reset, and ``GenesisBlock`` is reset when a node starts under a new network
  configuration. Added a GitHub Actions workflow for Python tests, P2P smoke
  tests, Docker startup and dependency audit.
- Split read-only slices out of ``ChainManager`` into ``BlockRepository`` and
  ``AccountRepository`` for block/header/metadata and account/token/state
  reads. All persistent mutation entry points (block import, checkpoint
  bootstrap, history pruning and finality/slash evidence) now share the chain
  write lock. Secure PQ connections are deduplicated by peer identity with a
  deterministic handshake-derived tie-breaker, eliminating duplicate two-node
  connections.
- Mainnet genesis regenerated with a fresh SLH-DSA treasury key and ten fresh
  founder keys (3M QRL each; treasury retains 10M). The new genesis header hash
  and state root are committed, and the secret keys are stored outside the
  repository in ``~/.qsc/genesis_keys.json`` (mode 0600).
- ``base_fee`` (shor per byte) in ``BlockHeader``, committed by the header/PoW
  hash. It starts at 0 and adjusts by 1/8 of the distance from half the block
  size limit (floor 0, ceiling ``config.dev.base_fee_max``).
- Non-coinbase transactions must pay at least ``base_fee * tx.size``; miners
  skip underpaying transactions. Fees continue to go entirely to the miner (no
  burn, no tail emission; the 100M cap is preserved).
- Mainnet/testnet genesis regenerated with ``base_fee = 0``; header/miner
  fixtures updated.
- Signed-checkpoint finality: ``ChainManager.finalized_height``/``is_finalized``,
  rejection of blocks at/below a finalized height on a conflicting branch, and
  ``NodeInfo.finalized_height`` in the public API.
- ``NodeInfo.base_fee``; the wallet daemon raises fees to
  ``base_fee * tx.size`` before signing, and exposes it to clients.
- Pipelined P2P block download: a 16-block request window
  (``config.user.block_download_window``) with out-of-order buffering and
  in-order validation/application during header-hash inventory sync.
- Continuous header-hash streaming: when a sync chunk ends and the peer is still
  ahead, the node immediately requests the next chunk instead of waiting for the
  30s chain-state monitor.
- Checkpoint snapshot archive: a verified snapshot is written at each signed
  checkpoint height and ``GetStateSnapshot`` serves archived historical
  checkpoints, so fast-sync providers can be past the checkpoint.
- State history pruning on load (``prune_state_history_on_load``) keeps
  content-addressed history bounded while retaining genesis/checkpoint/tip and
  the last ``state_root_retention_blocks`` roots.
- Bonded finality phase 2: Stake/Unstake/WithdrawStake transactions, 10,000 QRL
  minimum, 14-day unbonding, 2/3 stake-weighted finality with keyring fallback,
  and SlashTransaction burns 100% of bonded plus unbonding stake on verified
  equivocation. Slash evidence is submitted automatically by a validator node.
  CLI ``tx_stake``/``tx_unstake``/``tx_withdraw_stake`` read the account nonce
  and push the transactions.
- Prometheus-format metrics endpoint (``--metrics-port``) with height, finalized
  height, peers, pool size, base fee, uptime and finality equivocations.
- Security: finality votes and stake/unstake/withdraw signatures are bound to
  the genesis header hash to prevent cross-chain replay; compact blocks with
  more than 20,000 short ids fall back to a full block request. Stake weights
  are snapshotted at the voted block's state root, and equivocation exclusions
  persist across restarts. Finality vote/cache state is bounded and old vote
  history is pruned. Signed slash evidence is persisted and resubmitted after a
  restart until the stake is burned. Fixed 64-byte stateless addresses that
  begin with ``0x11`` being misclassified as multisig and rejected (a
  one-in-256 address-generation bug).
- Fix: added missing P2P priorities for compact blocks, finality votes and
  FINALITY transactions; slash transactions now burn the full stake with zero
  fee and are exempt from the base-fee floor; fork recovery refuses to cross
  the finalized height; same-height tip changes no longer auto-slash
  validators; SMT caches are released on commit; LevelDB options moved to the
  user config; compact-block reconstruction verifies the merkle root and only
  registers valid blocks; FINALITY transaction MRs obey sync/pool gates;
  mining templates are rebuilt when the coinbase address changes; slash
  transaction hashes are verified rather than overwritten; block broadcasts
  honour the request ignore-list; block fetch handles missing blocks; and DB
  writes honour explicit sync requests.
- Node speed: memoized public-key/address-key derivation and transaction
  hashes, faster SMT node hashing, miner state-root reuse, and LevelDB caching
  raised from 5 KiB to a configurable 64 MiB with a 32 MiB write buffer.
- ``PublicAPI.GetFinalityCertificate`` returns the finalized height, header hash
  and state root for clients/light wallets.
- ``PublicAPI.GetStakingInfo`` reports staking parameters and an address's
  bonded/unbonding balances; legacy address-state responses include the fields.
- Finality phase 1: manifest-keyring validators sign ``(height, headerhash)``
  votes, finalize a mainchain block at a 2/3 quorum and persist the certificate
  in ``finality.json``; ``--finality-key`` loads a mode-0600 signing key.
  A validator that signs conflicting hashes at one height is excluded from
  quorum (equivocation detection; slashing is not implemented yet).
- Compact-block relay: capable peers receive header + coinbase + short tx ids,
  rebuild from the mempool and fall back to full blocks when a transaction is
  missing or ambiguous. Peer misbehavior scoring bans repeat offenders at
  ``config.user.peer_misbehavior_limit``.

Version 1.4.0
=============

State commitment (roadmap #1, phase 2b).

Added
-----

- ``state_root`` in ``BlockHeader`` (field 10), committed by the header/PoW
  hash.
- Persistent sparse Merkle tree over committed accounts; roots are persisted
  and validated on block import and reorg, and the miner computes the root for
  each candidate block.
- Genesis state-root computation and verification; mainnet and testnet genesis
  regenerated with the root.
- ``QSC-ACCOUNT-V2`` leaf commits auxiliary state (token balances, slaves,
  lattice keys, multisig, paginated indexes, OTS bitfield) with a read-your-
  writes overlay for block-time changes.
- ``PublicAPI.GetAccountProof`` returns the canonical value and 256-sibling
  Merkle proof against the tip state root; ``verify_account_proof`` is the
  stateless verifier (inclusion and non-inclusion).
- SMT nodes/leaves are now content-addressed and immutable, enabling proofs for
  any retained historical block and loading the tip root without a full state
  rebuild.
- Verified state-snapshot export/import (``qsc.core.state_snapshot``) and
  mark-and-sweep pruning with ``state_root_retention_blocks`` (default 1000).
- Paged ``PublicAPI.GetStateSnapshot``, a verified gRPC downloader
  (``fetch_snapshot``) and the ``tools/qsc_snapshot.py`` CLI
  (export/verify/import/download/prune).
- Signed checkpoint records may include ``block_difficulty``,
  ``cumulative_difficulty`` and ``last_headers``;
  ``ChainManager.bootstrap_from_checkpoint`` and ``tools/qsc_fastsync.py`` start
  a node from a checkpoint header + verified snapshot and continue with normal
  block validation.

Next
----

- Account-proof public API, stateless light-client verification and snapshot/
  headers-first sync (phase 3).

Version 1.3.0
=============

Tokenomics correction.

Changed
-------

- Genesis allocation is **40M QRL** (30M founders/investors + 10M treasury) and
  the miner emission pool is **60M QRL** over 200 years (max supply 100M).
- ``block_reward`` pays the full remaining-emission decay to miners; the 0.4
  factor (which left ~24M of the old pool unemitted) was removed.
- Genesis loading no longer double-credits the transfer sender. The maximum
  supply account holds 60M after the genesis coinbase and is drawn down by
  block rewards; tracked supply starts at 40M.
- The node enforces the 100M supply cap on every block and verifies the genesis
  invariants at startup.
- Mainnet and testnet genesis blocks were regenerated with the treasury/founder
  layout. ``tools/create_genesis.py`` now writes ``treasury`` and ``founders``
  keys plus an ``allocation`` summary.
- ``create_genesis.py`` accepts ``--founders-file`` (externally supplied
  addresses/public keys; amounts in QRL) and ``--treasury-key`` so founders'
  secret keys never leave their custody and the treasury can use an HSM/offline
  key. Imported secrets are not copied into the output.

Version 1.2.0
=============

Post-quantum signature tiering and stateless schemes.

Added
-----

- ML-DSA-44/65/87 alongside SLH-DSA-SHA2-256s (``pqcrypto``). The verifier
  dispatches on public-key length and every stateless scheme uses the QRL 2.0
  64-byte Keccak-512 address format.
- Tiered signing policy: SLH-DSA for critical/high-value use, ML-DSA-44 as the
  daily default, and XMSS-SHA2_20/2_256 as the daily fallback
  (``config.user.daily_signature_scheme`` / ``critical_signature_scheme``).
- ``tools/create_genesis.py`` regenerates the genesis block with SLH-DSA keys
  and writes the premine secrets to ``~/.qsc/genesis_keys.json`` (mode 0600).
- 64-byte stateless addresses throughout the wallet, daemon, CLI, public API,
  transactions and chain state; OTS checks are bypassed for stateless keys.
- Wallet items store the public key for stateless schemes, because ML-DSA
  public keys are not derivable from their secret key.

Changed
-------

- Genesis/premine regenerated with SLH-DSA; ``genesis_header_hash`` changed.
- New addresses default to ML-DSA-44 (previously XMSS^MT at height 20).
- ``CoinBase.max_size_limit`` accounts for 64-byte and 71-byte addresses.
- ``PublicAPIService.ParseAddress`` reports ``PQC`` for 64-byte addresses.

Fixed
-----

- Wallet, daemon and CLI can create, save, restore and sign every supported
  scheme.

Version 1.1.0
=============

Synced with upstream QRL (v4.0.5 ``df8e0cb2`` → v4.0.12 / master), preserving
the QSC renames (``qrl`` → ``qsc`` package/modules, ``_qsc_node``,
``config.user.qsc_dir``) and QSC-specific behaviour.

Added
-----

- In-tree ``address_is_well_formed`` consensus rule (qrllib v1.2.4 semantics)
  used by ``AddressState``, ``OptimizedAddressState``, ``MultiSigAddressState``
  and ``PublicAPIService.ParseAddress`` so a qrllib upgrade cannot change
  address validity.
- Transaction-pool size accounting in bytes and a pending-pool validation
  trigger; ``RequestedHash`` for message-receipt tracking.
- P2P message-ignoring and transaction rate limiting on the public API.
- ``Block.validate`` size/node validation and transaction ``max_size_limit``.
- Additional test coverage (Indexer, address rule, multisig expiry, lattice
  transactions, grpcProxy).

QSC-specific features
---------------------

- **OTS index from chain data.** ``QRLNode.get_OTS_from_signatures(address)``
  recovers the next unused OTS index from the signatures of an address's
  transactions already on-chain; ``PublicAPIService.GetOTS`` uses it as a
  fallback when the on-chain bitfield lookup yields nothing. Covered by new
  tests in ``tests/core/test_qscnode.py``.
- **OTS concurrency safety.** ``get_OTS_from_signatures``, ``QRLNode.get_ots``
  and ``ChainManager.get_unused_ots_index2`` now run under the chain lock so OTS
  index reads are a single consistent snapshot (previously they could interleave
  with block application, risking a stale index and one-time-key reuse). The
  chain-derived index also counts submitted-but-unmined transactions via
  ``TransactionPool.get_pending_ots_index``; the pool is node-local, so it
  remains a reconciliation aid rather than a standalone allocator (documented).
- **TransactionPool thread safety.** The pool (both the pending and validated
  heaps) is now guarded by an ``RLock``; previously it had no lock despite being
  touched from the reactor, miner and gRPC/p2p threads. ``check_stale_txn``
  broadcasts outside the lock.
- **Wallet daemon OTS signing lock.** ``WalletD`` serializes OTS access with a
  reentrant ``ots_locked`` lock: the ``relay_*`` methods and
  ``add_new_address_with_slaves`` hold it across *select index -> verify ->
  sign -> persist*. Without it, two concurrent requests for the same address
  shared the ``lru_cache``-d XMSS and could each read the same ``ots_index``,
  signing two transactions with the same one-time key (catastrophic for
  XMSS/WOTS). Reproduced deterministically before the fix (both signed index 0);
  now distinct indices are used.
- **Reserve-ahead OTS persistence.** ``WalletD.sign_and_push_transaction`` now
  writes the *next* OTS index to the wallet **before** signing (previously it
  persisted only after signing). A crash or validation failure between signing
  and persisting can no longer leave a just-used index on disk as "next unused"
  (which would reuse the one-time key on the next start).
- **Atomic wallet persistence.** Wallet files are written to a temporary file in
  the same directory, flushed+fsync'd (data and directory), then ``os.replace``d
  into place (``qsc.core.misc.fileutils.atomic_write``), in both
  ``qsc.core.Wallet`` and the daemon wallet. A crash mid-write can no longer
  truncate the wallet and lose the persisted OTS index; existing file permissions
  are preserved.
- **Final "transfer all" sweep (funds can no longer be locked by OTS
  exhaustion).** An XMSS address can only sign ``2**tree_height`` transactions
  (4096 at the default height 12); once every one-time key is used the coins are
  unspendable. The top ``config.RESERVED_OTS_KEYS`` (default ``3``) keys of
  each address are now kept in reserve, and normal transactions refuse to
  consume them (walletd ``verify_ots`` and the CLI's ``validate_ots_index``).
  The new ``tx_transfer_all`` CLI command and ``WalletD.transfer_all`` sweep the
  entire balance to a target address using the reserved key, so funds can always
  be rescued before the key space runs out.
- **The sweep walks several reserved keys.** ``config.RESERVED_OTS_KEYS`` is now
  ``3`` and ``transfer_all`` consumes the *next* reserved key on each attempt
  instead of always using the last one. XMSS cannot rewind, so previously a
  single failed/raced sweep (e.g. the balance changed before mining, so the
  consensus drain check rejected it) left the wallet index past the reserve and
  the funds could no longer be swept. A transient failure now consumes one
  reserved key and the next attempt uses a fresh one.
- **The sweep reconciles the reserved key with the chain.** ``transfer_all`` now
  reads the address's full on-chain OTS bitfield (``GetAddressState``) and picks
  the lowest reserved key that is neither used on-chain nor below the wallet's
  local index. Previously it trusted the local index, so a restored or stale
  wallet could sign with an already-used reserved key - leaking the private key.
  It also refuses to sweep an address to itself. Added
  ``AddressState.is_ots_key_used`` (full-bitfield check, also correct above
  ``max_ots_tracking_index``).
- **GetOTS is rate-limited.** The unauthenticated ``GetOTS`` endpoint is now
  throttled per IP (``public_api_ots_rate_limit``, default 600 per 60 s) and
  returns ``RESOURCE_EXHAUSTED`` when exceeded. The signature-derived fallback
  scans an address's whole transaction history, so unthrottled calls were a
  CPU/DB denial-of-service vector. The PushTransaction limiter was generalised
  into a shared helper used by both.
- **Higher throughput (larger block byte budget).** The block-size controller's
  floor is raised from 1 MiB to 8 MiB and the hard cap from 2 MiB to 16 MiB.
  Block time (60 s), difficulty and emission are unchanged. At roughly 2.7 KiB
  per transfer this raises the steady-state ceiling from ~6-13 TPS to
  ~50-100 TPS. This does not change signature size (see the XMSS^MT entry for
  the large-tree signature reduction).
- **CLI OTS index defaults and persistence (key-leak fix).** The ``tx_*``
  commands previously defaulted ``--ots_key_index`` to ``1`` and never persisted
  the advanced index, so running a command twice could sign two transactions
  with the same one-time key and leak the XMSS private key. The index now
  defaults to the wallet's stored next index, the advanced index is persisted
  after signing, and explicitly requesting an already-used index is refused with
  a clear error.
- **Node-level OTS reservation.** ``QRLNode.get_ots`` and the public API
  ``GetOTS`` never advertise a reserved key as the next normal OTS index (the
  bitfield result *and* the signature-derived fallback are clamped), so a custom
  client cannot obtain the sweep reserve through the node. The reserve size is
  the protocol constant ``config.RESERVED_OTS_KEYS`` rather than per-node
  settings, so every node agrees on the boundary; walletd's ``verify_ots`` also
  rejects an explicitly requested reserved index, closing the daemon bypass.
- **OTS reconciliation no longer holds the chain lock during the scan.**
  ``QRLNode.get_OTS_from_signatures`` now snapshots the address's
  transaction-hash list under the chain lock (a cheap read) and scans the
  immutable committed transactions outside it, re-snapshotting if the chain tip
  moved. Previously the whole O(n) scan held the chain lock, so an
  unauthenticated ``GetOTS`` call for an exhausted address with a long history
  could stall block application.
- **Consensus rule for reserved keys (genesis regenerated).** Because the QSC
  genesis is being regenerated, the reserve is now a protocol rule rather than
  an advisory wallet/API policy: ``Transaction.validate_all`` rejects any
  transaction that uses a reserved OTS key unless it drains the spending account
  (``sum(amounts) + fee == balance``), i.e. unless it is a final "transfer all".
  A buggy or custom client can therefore no longer burn the sweep key with a
  normal transaction. ``config.RESERVED_OTS_KEYS`` is the protocol constant; the
  wallet-side ``reserved_ots_keys`` may be larger but is clamped to at least the
  protocol value.
- **XMSS^MT (very large tree height).** ``qsc.crypto.xmssmt`` (height 20,
  ≈1M one-time keys) is now usable with the released ``pyqrllib``: the address
  and descriptor are computed in Python (``XMSSMT.address_from_extended_pk`` /
  ``XMSSMTDescriptor``) and ``XMSS.validate_signature_shape`` handles XMSS^MT
  signatures. Enabled by ``WITH_XMSSMT`` (off by default, as it changes
  addresses). Covered by ``tests/crypto/test_xmssmt.py``. It uses
  ``XMSSMT-SHA2_20/2_256`` (two layers of height 10): ~4,966 B signatures
  instead of ~9,254 B for ``20/4``, and verification is faster (~1.2 ms vs
  ~2.2 ms), at the cost of slower signing/key generation (~2.5 s / ~1.5 s vs
  ~0.15 s / ~0.04 s).
- **SLH-DSA migration (in progress).** Stateless SLH-DSA-SHA2-256s signing
  (FIPS 205, ~29.8 KB signatures) and QRL-2.0 64-byte Keccak-512 addresses are
  wired into transactions, consensus, the wallet, daemon and CLI. It is opt-in
  via ``hash_function=slh_dsa_sha2_256s``; XMSS remains the default until the
  XMSS/OTS machinery is removed and the genesis is regenerated. The 128-byte
  SLH-DSA secret key is backed up as a hexseed (it is not a multiple of 3, so
  the mnemonic encoder cannot represent it directly).
- **NIST Level 5 large-tree default.** New addresses are XMSS^MT
  ``XMSSMT-SHA2_20/2_256``: 2^20 (1,048,576) OTS keys, SHA-256 (256-bit,
  NIST Level 5), an SP 800-208 approved set, with ~4,966 B signatures.
  Address creation builds the XMSS^MT key directly from the seed, avoiding the
  single-tree keygen cost (~1.5 s instead of ~1.7 h at height 20).
  ``XMSS.from_height(20)`` selects this backend; explicit lower heights still
  use standard XMSS. ``qsc.crypto.misc.address_from_pk`` derives type-1
  (XMSS^MT) addresses so the node can validate transactions sent from them, and
  ``XMSS.validate_signature`` dispatches on the descriptor. The 192-bit
  (Level 3) parameter sets are intentionally not used.

Changed
-------

- ``pyqrllib`` pinned to 1.3.2.
- ``XMSS.validate_signature_shape`` added as the cheap structural check used by
  ``PushTransaction`` and p2p transaction handling; ``XMSS.validate_signature``
  remains the full cryptographic check used by ``Transaction.validate``.
- New configuration defaults from upstream (transaction pool sizes, block
  buffer, message buffer, TX push rate limits).
- Test genesis data (``tests/data/core/genesis.yml`` and ``config.yml``) now
  mirrors the QSC genesis instead of the old QRL one (60M reward / 100M balance
  / QSC keys), and test block timestamps were moved past the new genesis
  timestamp so the suite no longer depends on the stale QRL genesis.

Version 1.0.0
=============

Fixed
-----

- Regenerated the genesis block with a valid XMSS key so the chain can load
  with current ``pyqrllib`` builds.
- ``Block.validate`` now preserves an already-set seed hash instead of
  overwriting it, so the header hash computed at creation matches validation.
- ``Block.validate`` now validates slave transactions against the master
  address, including slaves registered earlier in the same block.
- ``ChainManager.load`` seeds the genesis transfer sender's balance.
- ``PublicAPIService.GetOTS`` only substitutes the signature-derived OTS index
  when the chain lookup returns nothing.
- ``Miner.prepare_next_unmined_block_template`` now starts mining.
- ``QRXPoWValidator`` reverses the target for ``pyqrandomx`` and defaults
  ``None`` seed hash/height.
- Wallet address handling is case-insensitive and consistently uses the ``Q``
  prefix.
- ``DependencyChecker`` verifies versionless requirements are installed.
- Fixed a ``SIGBUS`` during CryptoNight mining by allocating the 2 MB
  scratchpad on the heap (``-DFORCE_USE_HEAP``).

Changed
-------

- Disabled XMSS^MT signing by default (``WITH_XMSSMT = False``); the released
  ``pyqrllib`` does not expose an XMSSMT signature type.
- Replaced the default peer list with an empty list.
- Modernised tooling: ``unittest.mock``, ``logging``, ``importlib.metadata``,
  and updated packaging metadata.

Added
-----

- Development and build documentation, including native dependency build
  instructions and testing guidance.
