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
