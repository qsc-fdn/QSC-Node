QSC Node
========

QSC (Quantum Safe Coin) is a quantum-resistant cryptocurrency node implementation.
It uses stateless post-quantum signatures, designed to remain secure against
attacks by quantum computers that would break ECDSA/RSA used by Bitcoin and
Ethereum: **SLH-DSA-SHA2-256s** for critical/high-value use, **ML-DSA-44** for
daily use, and **XMSS / XMSS^MT** as the stateful fallback.

QSC Node is a fork of the `QRL <https://github.com/theQRL/QRL>`_ node. See
``docs/upstream.rst`` for the fork point, our deliberate differences, and the
upstream changes that have been merged in.

Features
--------

* Full blockchain node with peer-to-peer networking (Twisted)
* Optional Falcon-1024 + ML-KEM-1024 authenticated P2P encryption
* Tiered post-quantum signing (SLH-DSA critical, ML-DSA-44 daily,
  XMSS/XMSS^MT fallback) with 64-byte stateless addresses
* Proof-of-Stake block production: deterministic proposer rotation with signed
  headers (no Proof-of-Work mining)
* gRPC-based APIs: Public, Admin, Mining, Debug, Wallet
* Click-based CLI wallet for addresses, transactions, multi-sig, and tokens
* Wallet daemon (``walletd``) for wallet-as-a-service
* gRPC/JSON-RPC proxy for mining pool integration
* State management with LevelDB (``plyvel``), chain management, transaction pool,
  and difficulty tracking

Installation
------------

Install from source::

    git clone https://github.com/jimheapps/QSC-Node.git
    cd QSC-Node
    pip install -e .

This installs the ``qsc-node``, ``qsc-cli``, ``qsc-walletd``,
``qsc-grpcproxy``, ``qsc-measure``, ``qsc-deploy`` and ``qsc-dashboard``
console scripts.

Quick start
-----------

One command builds (if needed), starts, waits for health and prints endpoints::

    ./qscctl up          # POSIX wrapper
    qsc-deploy up        # installed cross-platform command

Other commands::

    ./qscctl status
    ./qscctl logs
    ./qscctl restart
    ./qscctl down
    ./qscctl reset      # removes the data volume; destructive
    ./qscctl testnet

``qsc-deploy`` works on Windows, macOS and Linux. ``make up``, ``make status``,
``make logs`` and ``make test`` are optional POSIX shortcuts. The first ``up``
creates ``.env`` from ``.env.example``.

For a native POSIX process::

    ./start.sh                    # mainnet, ~/.qsc
    QSC_NETWORK=testnet ./start.sh
    ./start.sh --miningAddress Q<address>

On Windows use Docker Desktop with ``qsc-deploy up`` or run ``qsc-node``
directly with an explicit ``--qrldir``.

Mining auto mode uses half the available cores, capped at four. Docker Compose
limits the container with ``QSC_CPUS`` (default ``2.0``).

Docker
------

The node stores data in the ``qsc-data`` volume and exposes P2P (19001),
public gRPC (19009) and Prometheus metrics (9101). Edit ``.env`` to configure
the network, mining address and other settings. See ``docs/docker.rst`` for
details.

Requirements: Python 3.8+

A few dependencies are compiled native extensions
(``plyvel`` and the mining libraries). Pre-built wheels work on most platforms,
but on macOS / Apple Silicon they may need to be built from source with
specific flags. See ``docs/development.rst`` for details.

Testing
-------

Run the test suite with pytest::

    pip install -e ".[testing]"
    pytest tests/

The suite runs with ``unittest``-style tests discovered by pytest. SLH-DSA and
ML-DSA come from the ``pqcrypto`` package (a required dependency); two tests
covering the optional Open Quantum Safe (``oqs``) bindings are skipped when
``oqs`` is not installed.

Running the node
----------------

Start a mining node::

    qsc-node --mining --miningAddress Q<address>

Start the CLI wallet::

    qsc-cli --help

Start the wallet daemon::

    qsc-walletd

Node dashboard
--------------

For testing, start the read-only web dashboard against a running node::

    qsc-dashboard --rpc-port 19009 --port 8080

Open ``http://127.0.0.1:8080``. Tabs show Status, Blocks, Transactions,
Unconfirmed, Rich list, Peers and Wallet lookup. The status view includes
height, difficulty, hash rate, block time, finality, supply and SVG charts;
``/api/stats`` returns JSON. Wallet creation is opt-in:

    qsc-dashboard --allow-wallet-create --wallet-dir ~/.qsc-dashboard-wallets

Secrets are never displayed in the browser; back up the wallet file and
passphrase offline. The dashboard binds to loopback by default; do not expose it
publicly without authentication and TLS.

Tokenomics
----------

QSC has a fixed **100,000,000 QRL** supply: **40M at genesis**
(30M founders/investors + 10M treasury) and **60M emitted to miners** over
200 years. See ``docs/tokenomics.rst``.

Configuration
-------------

Configuration is loaded from ``~/.qsc/config.yml`` (YAML). Peer addresses and
other network settings can be overridden there. The default peer list is empty;
add known peers to ``config.yml`` under ``peer_list``.

Project structure
-----------------

* ``src/qsc/`` - source code (namespace package ``qsc``)
* ``tests/`` - pytest test suite
* ``docs/`` - Sphinx documentation
* ``protos/`` - Protocol Buffer definitions

License
-------

MIT License. See ``LICENSE.txt``.
