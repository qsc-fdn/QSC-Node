.. _usage:

Usage
=====

Easy startup
------------

Docker (recommended, Windows/macOS/Linux)::

    qsc-deploy up
    qsc-deploy status
    qsc-deploy logs
    qsc-deploy down

On POSIX the repository wrapper is equivalent: ``./qscctl up``. The first
``up`` creates ``.env`` from ``.env.example`` and waits for gRPC health. Use
``qsc-deploy reset`` only to delete the data volume.

Native POSIX process (runs at nice priority 10 by default)::

    ./start.sh
    QSC_NETWORK=testnet ./start.sh
    ./start.sh --miningAddress Q<address>

Set ``QSC_NICE=0`` to run at normal priority. Block production is
Proof-of-Stake, so there are no hashing threads to tune.

Running the node
----------------

Start a mining node::

    qsc-node --mining --miningAddress Q<your-address>

Start a non-mining node::

    qsc-node

Run on testnet::

    qsc-node --network-type testnet

Run with a custom data directory::

    qsc-node --qrldir ~/.qsc-testnet

Enable fault handler (debug)::

    qsc-node --debug

CLI wallet
----------

The CLI wallet is a Click-based tool for wallet and transaction operations::

    qsc-cli --help

Common commands:

* ``wallet-gen`` — generate a new wallet
* ``wallet-ls`` — list wallet addresses
* ``wallet-add`` — add an address from a seed
* ``wallet-recover`` — recover a wallet from a mnemonic
* ``wallet-encrypt`` / ``wallet-decrypt`` — encrypt/decrypt the wallet
* ``tx-transfer`` — send a transfer transaction (the wallet daemon raises the
  fee to cover the per-byte base fee; offline signing must pass ``--fee``)
* ``tx-message`` — send a message transaction
* ``tx-token`` — create a token
* ``tx-transfertoken`` — transfer tokens
* ``tx-multi-sig-create`` / ``tx-multi-sig-spend`` — multi-sig operations
* ``slave-tx-generate`` — generate a slave transaction
* ``token-list`` — list tokens
* ``tx-push`` — push a raw transaction
* ``tx-inspect`` — inspect a transaction blob

Signature schemes
~~~~~~~~~~~~~~~~~

``wallet_gen`` / ``wallet_add`` accept ``--hash_function`` with any of:

* ``daily`` / ``critical`` - resolve to ``config.user.daily_signature_scheme`` /
  ``config.user.critical_signature_scheme``
* ``ml_dsa_44`` - daily default (fast, 64-byte address)
* ``slh_dsa_sha2_256s`` - critical/high-value use (NIST Level 5, 64-byte address)
* ``ml_dsa_65`` / ``ml_dsa_87`` - larger ML-DSA parameter sets
* ``xmss_mt`` - stateful XMSS-SHA2_20/2_256 fallback (2^20 signatures)
* legacy XMSS hash functions (``sha2_256``, ``shake128``, ``shake256``) with
  ``--height``

Examples::

    qsc-cli wallet_add                                   # ML-DSA-44 (daily)
    qsc-cli wallet_gen --hash_function slh_dsa_sha2_256s # SLH-DSA (critical)
    qsc-cli wallet_add --hash_function xmss_mt           # XMSS^MT fallback
    qsc-cli wallet_add --height 10 --hash_function sha2_256  # legacy XMSS

Recovery
~~~~~~~~

``wallet_recover`` restores XMSS / XMSS^MT from a 102-character hexseed (or the
34-word mnemonic), SLH-DSA from a 256-character hexseed, and ML-DSA from its
hexseed **plus** ``--public_key`` (an ML-DSA public key cannot be derived from
its secret key)::

    qsc-cli wallet_recover --seed-type hexseed
    qsc-cli wallet_recover --seed-type hexseed --public_key <pk-hex>

``wallet_secret`` also prints the public key for stateless addresses, which is
what makes an ML-DSA backup recoverable.

Local multi-node testnet
------------------------

The repository includes a small harness for two local testnet nodes. By default
node A mines and node B follows::

    PYTHONPATH=src python tools/longtest_nodes.py restart
    PYTHONPATH=src python tools/longtest_nodes.py status

Run both nodes as miners (competing forks converge through normal chain
selection)::

    PYTHONPATH=src python tools/longtest_nodes.py restart --miners a,b

The nodes use ``~/.qsc-longtest`` by default and expose APIs on ports
``20009`` and ``20109``. Set ``QSC_LONGTEST_DIR`` to use another directory.

Node dashboard
--------------

``qsc-dashboard`` serves a read-only HTML page and JSON endpoint from the public
gRPC API. It is intended for local testing and monitoring::

    qsc-dashboard --rpc-port 19009 --port 8080

Open ``http://127.0.0.1:8080``; the Status tab reports recent-window TPS
(user transactions/second) and ``/api/stats`` includes ``tps`` and ``tps_points``. Reverse-tunnel
peers can be labeled with ``--peer-alias ADDR=LABEL`` and
``--peer-default-alias LABEL``. Tabs provide
Status, Blocks, Transactions, Unconfirmed, Rich list, Peers and Wallet lookup.
The status page includes height, block time, finality,
peers, supply and SVG timeseries charts. Rich list reads paginated state
snapshots; wallet lookup accepts a Q address or hex address. The default bind
is ``127.0.0.1``. For a container, point ``--rpc-port`` at the published public API
port. Do not expose the dashboard publicly without authentication and TLS.

Wallet creation is disabled by default. Enable it explicitly for local testing::

    qsc-dashboard --allow-wallet-create --wallet-dir ~/.qsc-dashboard-wallets

The Wallet tab exposes a CSRF-protected creation form. It writes
``wallet.json`` into the selected directory. Secret keys are never displayed in
the browser; back up the file and passphrase offline. Never expose a dashboard
with wallet creation enabled to an untrusted network.

State snapshots
---------------

``tools/qsc_snapshot.py`` exports, verifies, downloads or imports a verified
state snapshot, and prunes content-addressed state history::

    PYTHONPATH=src python tools/qsc_snapshot.py export --qrldir ~/.qsc --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py verify --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py download --server 127.0.0.1:19009 --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py import --qrldir /tmp/qsc-new --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py prune --qrldir ~/.qsc --keep 1000
    PYTHONPATH=src python tools/qsc_snapshot.py prune-blocks --qrldir ~/.qsc --keep 1000
    PYTHONPATH=src python tools/qsc_snapshot.py compact --qrldir ~/.qsc

Checkpoint fast sync
--------------------

Operational metrics can be exposed in Prometheus text format on a local port::

    qsc_node --metrics-port 9101 --metrics-bind 127.0.0.1 ...

The endpoint reports height, finalized height, peers, transaction-pool size,
base fee, uptime and finality equivocations.

A signed checkpoint plus a verified state snapshot can bootstrap a node; blocks
after the checkpoint are validated normally. Validator nodes that hold a manifest keyring key can add
``--finality-key finality.json`` to sign per-block finality votes; the key file
must be mode ``0600`` and match the manifest keyring.

Nodes archive a verified snapshot
at signed checkpoint heights, so the provider may be past the checkpoint (an
unarchived checkpoint returns NOT_FOUND)::

    PYTHONPATH=src python tools/qsc_fastsync.py --qrldir /tmp/qsc-fast \
        --server 127.0.0.1:19009 --manifest network.json \
        --manifest-keyring keys.json --manifest-threshold 2 \
        --checkpoint-height 100000 --network-id qsc-mainnet

Wallet daemon
-------------

Start the wallet-as-a-service daemon::

    qsc-walletd

gRPC/JSON-RPC proxy
-------------------

Start the proxy that exposes gRPC APIs as JSON-RPC::

    qsc-grpcproxy
