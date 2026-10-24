.. _usage:

Usage
=====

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
* ``tx-transfer`` — send a transfer transaction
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

Wallet daemon
-------------

Start the wallet-as-a-service daemon::

    qsc-walletd

gRPC/JSON-RPC proxy (mining pool bridge)
----------------------------------------

Start the proxy that exposes gRPC APIs as JSON-RPC for mining pool
integration::

    qsc-grpcproxy

PoW measurement
---------------

Measure hashrate across thread counts::

    qsc-measure
