.. _configuration:

Configuration
=============

Configuration is loaded from ``~/.qsc/config.yml`` (YAML). Any setting not
present in the YAML file falls back to the defaults defined in
``src/qsc/core/config.py``.

Network
-------

The default peer list is empty. Add known peers to ``config.yml`` under
``peer_list``. ``block_download_window`` (default 16) controls how many blocks a
syncing node requests ahead while applying them in order. P2P traffic uses an
opportunistic Falcon-1024 + ML-KEM-1024 encrypted transport; see
:ref:`p2p-encryption` for ``p2p_pq_*`` settings::

    peer_list:
      - 1.2.3.4
      - 5.6.7.8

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

Wallet daemon
-------------

The wallet daemon connects to the public API server (default
``127.0.0.1:19009``). Configure ``public_api_server`` in ``config.yml`` if the
API runs on a different host or port.


Signature schemes
-----------------

QSC uses a tiered post-quantum signing policy:

* **Daily (default):** ``ml_dsa_44`` - fast, small (2,420 B signatures), NIST
  Level 2. Used for every new address unless overridden.
* **Critical/high-value:** ``slh_dsa_sha2_256s`` - conservative hash-based
  scheme, NIST Level 5 (29,792 B signatures). Selected per address.
* **Daily fallback:** ``xmss_mt`` - stateful ``XMSS-SHA2_20/2_256`` (2^20
  one-time keys, ~4,966 B signatures). Use it if ML-DSA-44 is judged
  insufficient.

Set the defaults in ``config.yml``::

    daily_signature_scheme: ml_dsa_44      # or xmss_mt
    critical_signature_scheme: slh_dsa_sha2_256s

All supported schemes can also be chosen on the CLI with
``--hash_function=...`` (see :ref:`usage`); the aliases ``daily`` and
``critical`` resolve to the two settings above. SLH-DSA and ML-DSA are stateless,
so their addresses are 64-byte hashes and have no one-time-key (OTS) index;
XMSS / XMSS^MT keep the OTS machinery and its reserved-key sweep.

Genesis and premine keys
~~~~~~~~~~~~~~~~~~~~~~~~

The mainnet genesis block and premine addresses use the critical scheme
(``slh_dsa_sha2_256s``); the testnet genesis uses the daily default
(``ml_dsa_44``). The genesis allocation is 40M QRL - 30M founders/investors and
10M treasury - with 60M emitted to miners over 200 years (100M max); see
:ref:`tokenomics`. ``tools/create_genesis.py`` regenerates the block and
re-signs the premine transfer; the new secret keys are written to
``~/.qsc/genesis_keys.json`` (mode ``0600``), **outside** the repository. Back
that file up: without it the premine funds cannot be spent. Regenerating the
genesis changes ``genesis_header_hash`` and therefore the chain identity.


State retention
---------------

``state_root_retention_blocks`` (default ``1000``) controls how many recent
blocks' state roots remain provable. ``ChainManager.prune_state_history``
retains genesis, signed checkpoints and this window, then removes
content-addressed SMT nodes outside it.

LevelDB uses the user-level ``db_cache_size`` (default 64 MiB),
``db_write_buffer_size`` (default 32 MiB) and ``db_max_open_files`` (default
1000).

``--metrics-port`` (default 0, disabled) and ``--metrics-bind`` (default
127.0.0.1) expose a Prometheus-format text endpoint.

Bonded staking uses ``stake_activation_height``, ``stake_unbonding_blocks``
(default 20,160) and ``finality_min_stake`` (default 10,000 QRL). The state
commitment includes ``staked_balance``, ``unbonding_balance`` and
``unbonding_height`` per account. ``prune_state_history_on_load`` (default
true) prunes stale tree nodes at startup, retaining the last
``state_root_retention_blocks`` roots plus genesis/checkpoints/tip. Verified
snapshots are archived under
``<qsc_dir>/state_snapshots/<height>.json`` when a signed checkpoint height is
reached.


Fees
----

The protocol base fee is per transaction byte and is committed in each block
header. ``config.dev.base_fee_max`` (10^9 shor/byte) is the ceiling; there is no
local minimum-fee setting because the base fee is consensus. See
:ref:`fee-market`.
