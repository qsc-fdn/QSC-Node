.. _development:

Development
===========

This page covers setting up a development environment, building the native
cryptography dependencies, and running the test suite.

Development environment
-----------------------

QSC targets Python 3.8+ (tested on 3.12). Create a virtual environment and
install the project in editable mode::

    python3.12 -m venv .venv
    source .venv/bin/activate
    pip install --upgrade pip setuptools wheel
    pip install -e .

Installing the test extras::

    pip install -e ".[testing]"

Quality checks
--------------

Install the local hooks and run the quality gates::

    pip install pre-commit ruff mypy
    pre-commit install
    pre-commit run --all-files

The repository also provides a ``buf`` module for protobuf validation::

    buf lint
    buf breaking --against '.git#branch=main'

Ruff runs critical correctness rules only; mypy checks the extracted production
modules. CI runs both plus ``buf lint``.

Native dependencies
-------------------

QSC relies on one native/compiled dependency:

* ``plyvel`` — LevelDB bindings used for the state store

Difficulty bookkeeping uses ``qsc.core.uint256`` (pure Python), so no
Proof-of-Work library is needed.

Pre-built wheels are available for most platforms, but on macOS / Apple
Silicon they frequently need to be built from source with the adjustments
below.

Build prerequisites (macOS)::

    brew install cmake swig openssl@3

Build prerequisites (Debian/Ubuntu)::

    sudo apt -y install swig python3-dev build-essential cmake ninja-build \
        pkg-config libssl-dev

plyvel
~~~~~~

``plyvel`` links a system ``libleveldb`` and publishes no macOS or Windows
wheels. LevelDB's own CMake build disables RTTI for every compiler
(``-fno-rtti`` on GCC/Clang, ``/GR-`` on MSVC) and rewrites flags you pass in,
which omits the RTTI symbols (e.g. ``__ZTIN7leveldb10ComparatorE``) that
CPython extension modules require at load time. Patch the flag, build a static
library, then point ``plyvel`` at it::

    sed -i.bak 's/-fno-rtti/-frtti/' leveldb-1.23/CMakeLists.txt  # /GR- -> /GR on MSVC
    cmake -S leveldb-1.23 -B leveldb-build -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DLEVELDB_BUILD_TESTS=OFF \
        -DLEVELDB_BUILD_BENCHMARKS=OFF
    cmake --build leveldb-build -j 4
    CPPFLAGS="-Ileveldb-1.23/include" LDFLAGS="-Lleveldb-build" \
    pip install --no-binary=:all: plyvel

Use ``CPPFLAGS``, not ``CFLAGS``: ``plyvel``'s extension is C++, and
setuptools only forwards the C preprocessor flags to those sources. A static
LevelDB also avoids needing an rpath.

Post-quantum schemes
--------------------

``SLH-DSA`` and ``ML-DSA`` come from the ``pqcrypto`` package (FIPS 205/204);
``pycryptodome`` provides the legacy Keccak-512 used by the 64-byte address
format. The ``oqs`` package on PyPI is an unrelated interpreter, not liboqs -
do not install it. The scheme is selected by public-key length (SLH-DSA 64 B;
ML-DSA 1,312/1,952/2,592 B), so a transaction carries whichever scheme the
sender used. SLH-DSA and ML-DSA addresses are ``Q`` + 128 hex characters (a
64-byte Keccak-512 hash).

Regenerate the genesis block (SLH-DSA critical tier)::

    PYTHONPATH=src python tools/create_genesis.py --dry-run   # preview
    PYTHONPATH=src python tools/create_genesis.py --force     # write
    PYTHONPATH=src python tools/create_genesis.py --network testnet  # testnet
    PYTHONPATH=src python tools/create_genesis.py \
        --founders-file founders.txt --treasury-key treasury.json     # imported keys

Mainnet genesis/premine use the critical SLH-DSA tier; testnet uses the daily
default (ML-DSA-44). The genesis allocation is 40M QSC (30M founders/investors
+ 10M treasury) and the miner emission pool is 60M QSC (see
:ref:`tokenomics`). Development signing tools write key files with mode
``0600`` and refuse to put them inside the repository.

The tool rewrites ``src/qsc/core/genesis.pb`` (a serialized block, not YAML) and
``tests/data/core/genesis.yml`` (or ``src/qsc/network/testnet/genesis.yml``),
updates the hardcoded ``base64_string`` in
``src/qsc/core/config.py``, writes public key material plus the ``allocation``
summary to ``~/.qsc/genesis_keys.json``, and writes each ``treasury`` and
``founder`` secret key to its own ``0600`` file under
``~/.qsc/genesis_keys.json.d/``. Keep those per-key files private and backed
up, and keep them out of node backups: any one of them alone can only move its
own balance.

Useful PQ test subsets::

    pytest tests/crypto/test_slhdsa.py tests/crypto/test_address.py
    pytest tests/core/txs/test_SLHDSA_transaction.py
    pytest tests/core/test_Wallet_SLHDSA.py
    pytest tests/blockchain/test_SLHDSA_block.py

Running the tests
-----------------

Run the full suite with pytest::

    pytest tests/

.. note::

    The default ``addopts`` in ``setup.cfg`` enables coverage
    (``--cov qsc --cov-report term-missing``). To run without coverage, override
    it::

        pytest tests/ -o addopts=""

Useful subsets::

    pytest tests/core/test_ChainManager.py     # chain/state logic
    pytest tests/blockchain/                    # end-to-end block building
    pytest tests/crypto/                        # SLH-DSA and ML-DSA

SLH-DSA and ML-DSA are provided by ``pqcrypto`` (required). Two tests covering
the optional ``oqs`` bindings are skipped when ``oqs`` is not installed.

Smoke test (end-to-end)
-----------------------

The test suite mocks the peer-to-peer network, so it is worth confirming a real
node boots and serves its APIs::

    qsc-node --qscdir /tmp/qsc-node -l INFO

The log should show it loading the genesis block and then producing and adding
blocks when the node is configured as a validator (see
``docs/pos-production.rst``)::

    INFO : Mining Block #6
    INFO : Added Block #6 f83b98c5...

With the node running, query the public API (default ``127.0.0.1:19009``)::

    from grpc import insecure_channel
    from qsc.generated import qsc_pb2, qsc_pb2_grpc

    stub = qsc_pb2_grpc.PublicAPIStub(insecure_channel("127.0.0.1:19009"))
    print(stub.GetNodeState(qsc_pb2.GetNodeStateReq()))   # state: SYNCED, block_height: ...

Exercise the wallet and a real transaction end-to-end::

    qsc-cli --wallet_dir /tmp/qsc-wallet wallet_gen --height 4
    qsc-cli --wallet_dir /tmp/qsc-wallet wallet_ls      # balances via the node
    qsc-cli --wallet_dir /tmp/qsc-wallet tx_transfer \
        --src 0 --master "" --dsts Q<address> --amounts 5 \
        --message_data "" --fee 0 --ots_key_index 1     # -> SUBMITTED

Finally, the wallet-as-a-service daemon listens on ``19010``::

    qsc-walletd --qscdir /tmp/qsc-walletd

Troubleshooting
---------------

* **Bus error / SIGBUS on import of a native module** — the extension is
  linking ``libpython`` or overflowing a thread stack (see
  ``-DFORCE_USE_HEAP``).
