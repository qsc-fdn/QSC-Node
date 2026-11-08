.. _development:

Development
===========

This page covers setting up a development environment, building the native
cryptography/PoW dependencies, and running the test suite.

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

QSC relies on four native/compiled dependencies:

* ``pyqrllib`` — XMSS signatures, addresses and hashing
* ``pyqryptonight`` — CryptoNight v1 proof-of-work
* ``pyqrandomx`` — RandomX proof-of-work
* ``plyvel`` — LevelDB bindings used for the state store

Pre-built wheels are available for most platforms, but on macOS / Apple
Silicon they frequently need to be built from source with the adjustments
below.

Build prerequisites (Windows)::

    # Install OpenSSL and set its installation prefix
    set OPENSSL_DIR=C:\Program Files\OpenSSL-Win64

The ``xmssmt`` setup script uses ``OPENSSL_DIR`` on Windows. Prefer WSL or
Docker Desktop for reproducible native builds.

Build prerequisites (macOS)::

    brew install cmake swig openssl@3

Build prerequisites (Debian/Ubuntu)::

    sudo apt -y install swig python3-dev build-essential cmake ninja-build \
        pkg-config libhwloc-dev libboost-dev libssl-dev

pyqrllib
~~~~~~~~

``pyqrllib`` **must not link against ``libpython``**. Pre-built wheels and a
naive source build link an absolute-path ``libpython3.x.dylib``; on systems
where Python is statically linked (e.g. uv-managed interpreters) this loads a
second, uninitialized Python runtime and crashes with a bus error inside
``PyModuleDef_Init``.

Build the extension as a bundle with dynamic symbol lookup instead::

    # In pyqrllib's CMakeLists.txt, do not link libpython:
    #   set(SWIG_LANG_LIBRARIES "")
    # and add for Apple:
    #   set(CMAKE_MODULE_LINKER_FLAGS "${CMAKE_MODULE_LINKER_FLAGS} -undefined dynamic_lookup")

    pip install --no-build-isolation pyqrllib

pyqryptonight
~~~~~~~~~~~~~

Two source adjustments are required:

1. Pass ``Python_EXECUTABLE`` through to CMake so it targets the active
   interpreter (otherwise CMake may discover an unrelated Python and reference
   symbols such as ``_PyDict_GetItemStringRef`` that do not exist).
2. Compile with ``-DFORCE_USE_HEAP``. The bundled CryptoNight implementation
   otherwise declares a 2 MB ``long_state[MEMORY]`` scratchpad **on the worker
   thread stack**, which overflows the default thread stack and terminates the
   process with ``SIGBUS`` (``EXC_BAD_ACCESS`` in ``___chkstk_darwin``).
   ``FORCE_USE_HEAP`` moves that scratchpad to ``malloc``.

Add to the top of ``CMakeLists.txt``::

    add_definitions(-DFORCE_USE_HEAP)

and for Apple, link the module with ``-undefined dynamic_lookup`` as above.

pyqrandomx
~~~~~~~~~~

Same ``Python_EXECUTABLE`` / ``-undefined dynamic_lookup`` adjustments as
``pyqryptonight``.

.. note::

    The ``pyqrandomx`` ``PoWHelper.getTarget`` and ``PoWHelper.verifyInput``
    APIs use opposite byte order for the target. QSC reverses the target before
    calling ``verifyInput`` (see ``qsc/core/miners/qrandomx/QRXPoWValidator.py``).

plyvel
~~~~~~

``plyvel`` bundles LevelDB, whose upstream CMake build compiles with
``-fno-rtti``. That omits the RTTI symbols (e.g.
``__ZTIN7leveldb10ComparatorE``) that CPython extension modules require at
load time. Build LevelDB with RTTI enabled and point ``plyvel`` at it::

    # Build LevelDB with -frtti, then:
    CFLAGS="-I<prefix>/include" \
    LDFLAGS="-L<prefix>/lib -Wl,-rpath,<prefix>/lib" \
    pip install --no-build-isolation plyvel

xmssmt wrapper (Cython extension)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``qsc.crypto.xmssmt`` Cython extension wraps an XMSS reference
implementation that must be present under
``src/qsc/crypto/xmssmt/xmss-reference/``. On macOS the build also needs the
OpenSSL include/library paths. After populating the reference sources::

    cd src/qsc/crypto/xmssmt
    pip install Cython
    python setup.py build_ext --inplace

The parameter set is selected by ``_param_str`` in ``xmssmt.py``; the default is
``XMSSMT-SHA2_20/2_256`` (2²⁰ OTS keys, ~4.9 KB signatures). The reference
``params.c`` table in the pinned sources provides the ``20/2`` and ``20/4``
variants (SHA-2/SHAKE, 192/256/512-bit). Building a different height or hash
width requires extending that table first (e.g. the measured height-24 sets are
not part of the pinned table).

.. note::

    The released ``pyqrllib`` reserves descriptor signature type ``1`` for
    multi-sig and does not expose a dedicated XMSS^MT type, so
    ``QRLHelper.getAddress`` / ``QRLDescriptor.fromBytes`` reject the XMSS^MT
    descriptor. ``qsc.crypto.xmssmt`` works around this by computing the address
    and descriptor in Python (``XMSSMT.address_from_extended_pk`` /
    ``XMSSMTDescriptor``); the algorithm is checked against pyqrllib in
    ``tests/crypto/test_xmssmt.py``.

    ``WITH_XMSSMT`` (``src/qsc/crypto/xmss.py``) is **off by default** because
    enabling it changes every address (a hard fork). With the wrapper built you
    can exercise it directly::

        from qsc.crypto.xmssmt.xmssmt import XMSSMT
        m = XMSSMT(bytes(range(48)))     # height 20 -> 2**20 OTS keys
        m.getAddress(); m.sign(b'msg'); m.getRemainingSignatures()

Post-quantum schemes
--------------------

``SLH-DSA`` and ``ML-DSA`` come from the ``pqcrypto`` package (FIPS 205/204);
``pycryptodome`` provides the legacy Keccak-512 used by the 64-byte address
format. The ``oqs`` package on PyPI is an unrelated interpreter, not liboqs -
do not install it. The scheme is selected by public-key length (SLH-DSA 64 B;
ML-DSA 1,312/1,952/2,592 B; XMSS/XMSS^MT 67 B), so a transaction carries
whichever scheme the sender used. SLH-DSA and ML-DSA addresses are ``Q`` + 128
hex characters (a 64-byte Keccak-512 hash); XMSS/XMSS^MT keep the legacy
descriptor addresses.

Regenerate the genesis block (SLH-DSA critical tier)::

    PYTHONPATH=src python tools/create_genesis.py --dry-run   # preview
    PYTHONPATH=src python tools/create_genesis.py --force     # write
    PYTHONPATH=src python tools/create_genesis.py --network testnet  # testnet
    PYTHONPATH=src python tools/create_genesis.py \
        --founders-file founders.txt --treasury-key treasury.json     # imported keys

Mainnet genesis/premine use the critical SLH-DSA tier; testnet uses the daily
default (ML-DSA-44). The genesis allocation is 40M QRL (30M founders/investors
+ 10M treasury) and the miner emission pool is 60M QRL (see
:ref:`tokenomics`). Development signing tools write key files with mode
``0600`` and refuse to put them inside the repository.

The tool rewrites ``src/qsc/core/genesis.yml`` and
``tests/data/core/genesis.yml`` (or ``src/qsc/network/testnet/genesis.yml``),
updates the hardcoded ``base64_string`` in
``src/qsc/core/config.py``, and writes the ``treasury`` and ``founders``
secret keys plus the ``allocation`` summary to ``~/.qsc/genesis_keys.json``
(keep that file private and backed up).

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
    pytest tests/crypto/                        # XMSS and PoW

SLH-DSA and ML-DSA are provided by ``pqcrypto`` (required). Two tests covering
the optional ``oqs`` bindings are skipped when ``oqs`` is not installed.

Smoke test (end-to-end)
-----------------------

The test suite mocks the peer-to-peer network, so it is worth confirming a real
node boots, mines, and serves its APIs. ``--mocknet`` enables local, low
difficulty settings and requires no peers::

    qsc-node --qrldir /tmp/qsc-node --mocknet -l INFO

The log should show it loading the genesis block and then continuously mining
and adding blocks::

    INFO : Mining Block #6
    INFO : Block #6 nonce: 18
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

    qsc-walletd --qrldir /tmp/qsc-walletd

Troubleshooting
---------------

* **Bus error / SIGBUS on import of a native module** — the extension is
  linking ``libpython`` (see the ``pyqrllib`` section) or overflowing a thread
  stack (see ``-DFORCE_USE_HEAP``).
* **``ValueError: Multi-sig descriptor height must be zero`` /
  ``XMSS height must be even...``** — the genesis key descriptor is invalid, or
  a custom XMSSMT descriptor is being used with the released ``pyqrllib``.
* **``TypeError: invalid null reference ... std::vector<uint8_t>``** — a
  ``None`` was passed where a byte vector is expected; seed hash/height default
  to ``bytes(32)`` / ``0`` in ``qsc/crypto/QRandomX.py``.
