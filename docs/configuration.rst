.. _configuration:

Configuration
=============

Configuration is loaded from ``~/.qsc/config.yml`` (YAML). Any setting not
present in the YAML file falls back to the defaults defined in
``src/qsc/core/config.py``.

Network
-------

The default peer list is empty. Add known peers to ``config.yml`` under
``peer_list``. ``block_download_window`` (default 64) controls how many blocks
a syncing node requests ahead while applying them in order.
``block_download_max_buffered_bytes`` (default 8388608, 8 MiB) caps the memory
used by the download window; the window stops requesting new blocks until
the buffered blocks are applied. P2P traffic uses an opportunistic
Falcon-1024 + ML-KEM-1024 encrypted transport; see :ref:`p2p-encryption` for
``p2p_pq_*`` settings::

    peer_list:
      - 1.2.3.4
      - 5.6.7.8

Snapshot archive
----------------

A node can archive a state snapshot at configured checkpoint heights and at
regular intervals. Fast-sync serving and snapshot export need these files::

    checkpoint_archive_interval_blocks: 1000
    checkpoint_archive_keep: 2

``checkpoint_archive_interval_blocks`` (default 1000) sets the block interval
between interval snapshots. A value of 0 turns interval snapshots off. On a
node with a small disk, set it to 0 if the node does not need to serve fast
sync. ``checkpoint_archive_keep`` (default 2) sets how many snapshots are
kept. The node keeps at least two interval snapshots so the previous archive
stays available until the new one is verified. Old archives that are not in
the interval index are also pruned under this limit. Snapshots at configured
checkpoint heights are never deleted.

The node writes interval snapshots as binary files named
``<height>.snapshot``. Old nodes cannot read this format. To roll back to an
old build, remove the ``.snapshot`` files and their ``.pages`` and
``.pages.idx`` sidecars first. Old ``.json.zst`` and ``.json`` files stay
readable by the new build and by old builds.

API ports
---------

+---------------+-----------+----------+
| API           | Port      | Enabled  |
+===============+===========+==========+
| Public        | 19009     | yes      |
| Admin         | 19008     | no       |
| Mining        | 19007     | no       |
| Debug         | 52134     | no       |
| Wallet        | 19010     | no       |
+---------------+-----------+----------+

Each API has ``enabled``, ``host``, ``port``, ``threads`` and
``max_concurrent_rpc`` settings in ``config.yml``.

Public API TLS and rate limits
------------------------------

The public API can serve TLS directly instead of relying on a reverse proxy.
Set both files in ``config.yml``::

    public_api_tls_cert: /etc/qsc/public.crt
    public_api_tls_key: /etc/qsc/public.key
    public_api_auth_token: change-me


If only one is set the node refuses to start. Clients use the same CA through::

    QSC_GRPC_TLS_CA=/etc/qsc/ca.crt
    QSC_GRPC_TLS_SERVER_NAME=qsc.example.org
    QSC_GRPC_AUTH_TOKEN=change-me

Block and snapshot responses have independent per-IP limits::

    public_api_block_rate_limit: 120
    public_api_snapshot_rate_limit: 30
    public_api_block_rate_limit_window: 60
    public_api_snapshot_rate_limit_window: 60

The limits protect large-response paths from memory/CPU exhaustion. If
``public_api_auth_token`` is set, every non-health RPC requires an
``authorization: Bearer <token>`` metadata entry. A non-loopback public API
binding without both TLS files is rejected at startup unless
``QSC_ALLOW_INSECURE_API=1`` is explicitly set for development. Health checks
remain unauthenticated for load balancers.

The admin, debug and wallet servers use the same pattern. Each has
``<name>_api_tls_cert``, ``<name>_api_tls_key`` and
``<name>_api_auth_token`` (for example ``admin_api_tls_cert``). A non-loopback
admin or debug bind needs TLS; a non-loopback admin or wallet bind also needs a
token. With a token set, every non-health RPC on that server requires
``authorization: Bearer <token>``. Keep the loopback defaults unless a
specific deployment needs remote access, and put the certificate files where
the node user can read them but other users cannot.

Wallet daemon
-------------

The wallet daemon connects to the public API server (default
``127.0.0.1:19009``). Configure ``public_api_server`` in ``config.yml`` if the
API runs on a different host or port.


Transaction signing domain
-------------------------

New chains sign ``QSC-TX-V2 || network/chain ID || transaction type || nonce ||
type-specific payload``. This binds signatures to the network, transaction type
and nonce, preventing cross-network/type replay and nonce mutation.

``tx_signing_domain_enabled`` defaults to ``true``. Set it only on a legacy
chain that still contains pre-V2 signatures; the two formats are not
interchangeable. Upgrading an existing chain requires a coordinated reset or
a hard-fork migration. Offline signers and test tools must load the same
network identity as the node (the testnet tools accept ``--network-type``).

Signature schemes
-----------------

QSC uses a tiered post-quantum signing policy:

* **Daily (default):** ``ml_dsa_44`` - fast, small (2,420 B signatures), NIST
  Level 2. Used for every new address unless overridden.
* **Critical/high-value:** ``slh_dsa_sha2_256s`` - conservative hash-based
  scheme, NIST Level 5 (29,792 B signatures). Selected per address.

Set the defaults in ``config.yml``::

    daily_signature_scheme: ml_dsa_44
    critical_signature_scheme: slh_dsa_sha2_256s

All supported schemes can also be chosen on the CLI with
``--hash_function=...`` (see :ref:`usage`); the aliases ``daily`` and
``critical`` resolve to the two settings above. SLH-DSA and ML-DSA are stateless,
so their addresses are 64-byte hashes and have no one-time-key (OTS) index.

Genesis and premine keys
~~~~~~~~~~~~~~~~~~~~~~~~

The mainnet genesis block and premine addresses use the critical scheme
(``slh_dsa_sha2_256s``); the testnet genesis uses the daily default
(``ml_dsa_44``). The genesis allocation is 40M QSC - 30M founders/investors and
10M treasury - with 60M emitted to miners over 200 years (100M max); see
:ref:`tokenomics`. ``tools/create_genesis.py`` regenerates the block and
re-signs the premine transfer; the secret keys are written one file per key
(mode ``0600``) under ``~/.qsc/genesis_keys.json.d/``, **outside** the
repository, while ``genesis_keys.json`` itself keeps public material only.
Never collate them back into one file: a file that can sign as the treasury
and every founder is one theft away from the whole premine, and such a file
must not be in a node backup either. Back the per-key files up individually:
without them the premine funds cannot be spent. Regenerating the
genesis changes ``genesis_header_hash`` and therefore the chain identity. The
signing chain ID is derived from the loaded genesis block, so a regenerated
chain does not need any constant edited: see :ref:`chain-id`.


State retention
---------------

``state_root_retention_blocks`` (default ``1000``) controls how many recent
blocks' state roots remain provable. ``state_prune_interval_blocks`` (default
``500``, ``0`` disables) runs mark-and-sweep pruning while the node is running,
so state-tree history does not grow until restart. ``ChainManager.prune_state_history``
retains genesis, signed checkpoints and this window, then removes
content-addressed SMT nodes outside it.

Block and transaction bodies are retained by default. For a pruned node, stop
the node and run::

    PYTHONPATH=src python tools/qsc_snapshot.py prune-blocks --qscdir ~/.qsc --keep 1000
    PYTHONPATH=src python tools/qsc_snapshot.py compact --qscdir ~/.qsc

``prune-blocks`` replaces bodies older than the retention window with
header-only records and removes their transaction metadata; the node can no
longer serve those historical transactions to peers. Keep at least the reorg
window (default 300 blocks). ``compact`` reclaims the LevelDB space.

Finality certificates follow the same split. From
``pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT`` (the certificate activation height,
2) a block header commits only the certificate digest and the certificate
bytes live in the block body, so a node can drop old certificates without
touching a header hash, a transaction or a state root. Each certificate is
roughly 2,420 B per ML-DSA-44 signer, so a 100-signer committee costs about
243 kB per block (398,754 B with 64 ML-DSA-44 attesters): at a 60-second block
target that is ~1.28 TB over ten years for the committee alone if kept. From
``pos.PARAMETER_FIX_ACTIVATION_HEIGHT`` a certificate above
``pos.MAX_CERTIFICATE_BYTES`` (1 MiB) is rejected.
versus ~30 GB for the rest of the chain.

``certificate_retention_blocks`` (default ``0``) selects the cutoff. ``0`` means
"follow the lowest signed checkpoint": certificates below it are dropped and
verification of those blocks skips them (see ``docs/finality.rst``), because the
checkpoint hash already fixes that history. A positive value keeps that many
blocks behind the tip instead, which is the right setting for a node that must
re-validate history from genesis and is not given a checkpoint. Either way
``ChainManager.prune_block_certificates`` runs on the same schedule as state
pruning and protects genesis, the finalized height, every configured checkpoint
and the reorg window.

LevelDB uses the user-level ``db_cache_size`` (default 64 MiB),
``db_write_buffer_size`` (default 32 MiB) and ``db_max_open_files`` (default
1000).

``--metrics-port`` (default 0, disabled) and ``--metrics-bind`` (default
127.0.0.1) expose a Prometheus-format text endpoint.

Genesis bootstrap
-----------------

Genesis data is not shipped with the node. A data directory without a genesis
file fetches block 0 from a peer, authenticates it against the compiled-in
``genesis_header_hashes`` pin and its own transaction state root, and caches it
as ``<qsc_dir>/genesis.pb``.

.. code-block:: yaml

    genesis_from_peers: true          # false = require a local genesis file
    genesis_peers: ["seed.example:19001"]   # default: peer_list
    genesis_fetch_timeout: 30.0

The serving peer must be running a node version that serves block 0; older
nodes reject the request. Later starts read the cached file and need no peers.

Proof-of-Stake proposer
-----------------------

``pos_enabled`` enables the pure proof-of-stake consensus. With PoW removed,
this is the only block-production path.

.. code-block:: yaml

    pos_enabled: true
    pos_block_interval: 60

``pos_enabled`` only controls whether this node tries to produce blocks. Block
validity is not configurable: activation, the minimum bond and the attester
share are protocol constants in ``qsc.core.pos`` (``SIGNED_ACTIVATION_HEIGHT``,
``MIN_STAKE``, ``ATTESTER_FRACTION_BPS``). Every node must agree on them, so they
are not read from local config. ``pos_activation_height``, ``pos_min_stake``,
``pos_attester_fraction``, ``pos_bootstrap_id``, ``pos_proposer_public_key`` and
``pos_proposer_algorithm`` remain accepted for compatibility but are ignored.
The bond is ``pos.min_stake_at(height)``: 1,000 QSC below height 4,800 and
100,000 QSC from height 4,800.

The proposer key file (``pos_proposer_key``) contains this node's secret key and
must remain private. The initial validator registry is seeded into the genesis
state from ``pos_validators``::

    pos_validators:
      - key_id: validator-a
        address: Q...
        public_key: hex
        algorithm: ml_dsa_44
    pos_proposer_id: validator-a

The registry reads each validator's staked balance at the parent block's
committed state root and selects a proposer, weighted by stake, using
``qsc.core.pos``. Only validators bonded with at least
``pos.min_stake_at(height)`` are eligible. The module also provides attestation signing/verification, 2/3
justification and finalization, and LMD-GHOST fork choice.

Attester rewards are a fixed protocol share (``ATTESTER_FRACTION_BPS``, 20% by
default) of each block reward, split by stake over the bonded validator set of
the parent block. The coinbase is validated against that split, so a proposer
cannot redirect the pool or pay unbonded keys.

Block interval
--------------

Block production is proof-of-stake with no proof-of-work phase. The target
block interval is ``pos_block_interval`` (60 s, shared by testnet and
mainnet). There is no mining cost or hashrate to configure; ``mining_*``
settings are vestigial.

Bonded staking uses ``stake_activation_height`` and ``stake_unbonding_blocks``
(default 20,160). The minimum bond is the protocol floor
``pos.min_stake_at(height)`` (1,000 QSC below height 4,800, 100,000 QSC from
height 4,800). The state
commitment includes ``staked_balance``, ``unbonding_balance`` and
``unbonding_height`` per account. ``prune_state_history_on_load`` (default
true) prunes stale tree nodes at startup, retaining the last
``state_root_retention_blocks`` roots plus genesis/checkpoints/tip. Verified
snapshots are archived under
``<qsc_dir>/state_snapshots/<height>.snapshot`` when a signed checkpoint
height is reached.


Fees
----

The protocol base fee is per transaction byte and is committed in each block
header. ``config.dev.base_fee_max`` (10^9 shor/byte) is the ceiling; there is no
local minimum-fee setting because the base fee is consensus. See
:ref:`fee-market`.
