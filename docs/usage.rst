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

Run a node in a role
--------------------

One command names the role, writes the key, `config.yml` and the P2P identity,
then starts the node. The commands for each role are below.

Without ``--name`` the command reuses the latest home for that role under the
base directory; when there is none, it uses the first free ``<role>-<n>`` as the
key id and the directory name. Use ``--name`` to run a second node of a role.

Joining the live mainnet uses the same commands as the QSC web site:

Follower::

    qsc-run-node --role follower

Validator (the bond must be spendable on the printed address first: 1,000 QSC
below height 4,800, 100,000 QSC from height 4,800)::

    qsc-run-node --role validator --no-start
    qsc-run-node --role validator --register --force

Attester (no QSC, no bond, no balance)::

    qsc-run-node --role attester --register

The free attester tier needs no stake from block 2,420. From block 1,460 to
block 2,419 a new attester key had to hold 50 QSC of its own.

With no ``--peer`` the node uses the mainnet seeds (their addresses and P2P
identities are built in). ``--force`` on the validator command reuses the key
and rewrites ``config.yml``. The node imports the state snapshot the seeds
serve at the built-in checkpoint (block 2,315) and follows the chain from
there. Because a registered node claims its own public address, the seeds
accept its P2P identity through the on-chain registry; a follower, or a node
behind NAT with no public address, adds the printed identity to
``p2p_pq_trusted_identities`` on the peers instead. The node finds its public
address itself; set ``QSC_PUBLIC_IP`` to override it.

``--no-start`` writes the files and leaves the node stopped. A local testnet or
devnet passes ``--peer`` instead: then the built-in seeds and the checkpoint
are not used, and each peer needs the printed fingerprint under
``p2p_pq_trusted_identities``. See :ref:`deployment` for the files it writes
and the ports it picks.

Running the node
----------------

Start a mining node::

    qsc-node --mining --miningAddress Q<your-address>

``--miningAddress`` is the coinbase reward address and may be separate from the
staked proposer. If it holds less than the height-aware bond
(``pos.min_stake_at(height)``: 1,000 QSC below height 4,800, 100,000 QSC from
height 4,800), its proposer share accumulates in ``pending_reward`` and
auto-stakes when it reaches the bond (Mode 2). The proposer key itself must
still be staked.

Start a non-mining node::

    qsc-node

Run on testnet::

    qsc-node --network-type testnet

Run with a custom data directory::

    qsc-node --qscdir ~/.qsc-testnet

Enable fault handler (debug)::

    qsc-node --debug

CLI wallet
----------

The CLI wallet is a Click-based tool for wallet and transaction operations::

    qsc-cli --help

Common commands:

* ``wallet-gen`` — generate a new wallet
* ``wallet-ls`` — list wallet addresses
* ``wallet-add`` — add an address with a random key, or from a 24-word phrase
* ``wallet-recover`` — recover an address from a hexseed or a 24-word phrase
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

Examples::

    qsc-cli wallet_add                                   # ML-DSA-44 (daily)
    qsc-cli wallet_gen --hash_function slh_dsa_sha2_256s # SLH-DSA (critical)

Recovery
~~~~~~~~

``wallet_recover`` restores SLH-DSA from a 256-character hexseed, and ML-DSA
from its hexseed **plus** ``--public_key`` (an ML-DSA public key cannot be
derived from its secret key)::

    qsc-cli wallet_recover --seed-type hexseed
    qsc-cli wallet_recover --seed-type hexseed --public_key <pk-hex>

``wallet_secret`` also prints the public key for stateless addresses, which is
what makes an ML-DSA backup recoverable. It prints the 24-word phrase when the
address has one.

BIP39 24-word phrases
~~~~~~~~~~~~~~~~~~~~~

``wallet_add --new-phrase`` makes a new random 24-word BIP39 English phrase and
one address from it. ``wallet_add --from-phrase`` imports an existing phrase.
Use ``--hash_function`` and ``--index`` to pick the scheme and key index. The
phrase is read only from a hidden prompt. Do not pass it as an option, an
environment variable, or a file, because it would enter shell history or
process lists.

``wallet_recover --seed-type mnemonic`` recovers an address from a 24-word
phrase. The defaults are ``ml_dsa_44`` and index 0::

    qsc-cli wallet_recover --seed-type mnemonic
    qsc-cli wallet_recover --seed-type mnemonic --hash_function slh_dsa_sha2_256s --index 2

A phrase-backed address needs an encrypted wallet. The wallet refuses to save a
phrase in plain text. If the wallet is not encrypted, the command asks first
and saves nothing if you say no. A phrase can make many addresses, one for each
scheme and index. Store the phrase, the scheme names, the index list, the
passphrase (if used), and the addresses offline. A lost phrase or a forgotten
passphrase cannot be recovered. Keep random key generation as the default, and
choose ``ml_dsa_87`` or ``slh_dsa_sha2_256s`` for high-value addresses.

A QSC phrase works only in a QSC wallet with this exact rule. It does not match
Bitcoin or another BIP39 wallet. The rule is:

1. Make the 64-byte BIP39 seed from the normalized 24-word phrase and the
   optional normalized passphrase: PBKDF2-HMAC-SHA512, 2048 rounds,
   salt = ``mnemonic`` + passphrase.
2. Make the 48-byte QSC wallet seed: take the first 48 bytes of SHAKE256 of
   ``QSC-BIP39-SEED-V1`` + the 4-byte big-endian index + the 64-byte BIP39
   seed. The index range is 0 to 4294967295.
3. Make the scheme seed from the fixed tag, the one-byte scheme id, and the
   QSC wallet seed. Scheme ids are 2 for ``slh_dsa_sha2_256s``, 3 for
   ``ml_dsa_44``, 4 for ``ml_dsa_65``, and 5 for ``ml_dsa_87``.

   * ML-DSA: SHA-256 of ``QSC-BIP39-ML-DSA-V1`` + scheme id + wallet seed,
     32 bytes, used as the FIPS 204 key generation seed.
   * SLH-DSA: the first 96 bytes of SHAKE256 of ``QSC-BIP39-SLH-DSA-V1`` +
     scheme id + wallet seed, used as SK.seed || SK.prf || PK.seed.

4. Make the key pair from that scheme seed with FIPS 204 or FIPS 205 key
   generation. Addresses and signing do not change.

Do not change these tags, sizes, or scheme ids. A new rule needs a new tag.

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

Node explorer
-------------

The read-only web explorer is no longer part of this repository; it lives in
the ``QSC_explorer`` project and reads the node through its public gRPC API.
``QSC_explorer/README.md`` documents running it locally and the ``--nodes``
inventory; ``QSC_deploy/docs/explorer-deployment.md`` covers deploying it to a
cloud node.

State snapshots
---------------

``tools/qsc_snapshot.py`` exports, verifies, downloads or imports a verified
state snapshot, and prunes content-addressed state history::

    PYTHONPATH=src python tools/qsc_snapshot.py export --qscdir ~/.qsc --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py verify --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py download --server 127.0.0.1:19009 --out state.json
    PYTHONPATH=src python tools/qsc_snapshot.py import --qscdir /tmp/qsc-new --snapshot state.json
    PYTHONPATH=src python tools/qsc_snapshot.py prune --qscdir ~/.qsc --keep 1000
    PYTHONPATH=src python tools/qsc_snapshot.py prune-blocks --qscdir ~/.qsc --keep 1000
    PYTHONPATH=src python tools/qsc_snapshot.py compact --qscdir ~/.qsc

Checkpoint fast sync
--------------------

Operational metrics can be exposed in Prometheus text format on a local port::

    qsc_node --metrics-port 9101 --metrics-bind 127.0.0.1 ...

The endpoint reports height, finalized height, peers, transaction-pool size,
base fee, uptime and finality equivocations.

A signed checkpoint plus a verified state snapshot can bootstrap a node; blocks
after the checkpoint are validated normally. Validator nodes that hold a manifest keyring key can add
``--finality-key finality.json`` to sign per-block finality votes; the key file
must be mode ``0600`` and match the manifest keyring. An attester key needs no
keyring entry: it is registered on chain, and the registry decides whether its
zero-weight vote counts. A node with no keyring at all starts with
``--finality-key`` and signs as an attester.

Nodes archive a verified snapshot
at signed checkpoint heights, so the provider may be past the checkpoint (an
unarchived checkpoint returns NOT_FOUND)::

    PYTHONPATH=src python tools/qsc_fastsync.py --qscdir /tmp/qsc-fast \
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
