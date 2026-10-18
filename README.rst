QSC Node
========

QSC (Quantum Safe Coin) is a quantum-resistant cryptocurrency node implementation.
It uses **XMSS (eXtended Merkle Signature Scheme)** for post-quantum digital
signatures, designed to remain secure against attacks by quantum computers that
would break ECDSA/RSA used by Bitcoin and Ethereum.

QSC Node is a fork of the `QRL <https://github.com/theQRL/QRL>`_ node. See
``docs/upstream.rst`` for the fork point, our deliberate differences, and the
upstream changes that have been merged in.

Features
--------

* Full blockchain node with peer-to-peer networking (Twisted)
* Proof-of-Work mining (Qryptonight / QRandomX algorithms)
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
``qsc-grpcproxy`` and ``qsc-measure`` console scripts.

Requirements: Python 3.8+

A few dependencies are compiled native extensions
(``pyqrllib``, ``pyqryptonight``, ``pyqrandomx``, ``plyvel``, and the XMSSMT
wrapper). Pre-built wheels work on most platforms, but on macOS / Apple Silicon
they may need to be built from source with specific flags. See
``docs/development.rst`` for details.

Testing
-------

Run the test suite with pytest::

    pip install -e ".[testing]"
    pytest tests/

The suite runs with ``unittest``-style tests discovered by pytest. Two tests
covering optional Open Quantum Safe (``oqs``) schemes are skipped when the
``oqs`` package is not installed.

Running the node
----------------

Start a mining node::

    qsc-node --mining --miningAddress Q<address>

Start the CLI wallet::

    qsc-cli --help

Start the wallet daemon::

    qsc-walletd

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
