.. _installation:

Installation
============

Requirements
------------

* Python 3.8+
* CMake, SWIG, and a C++ compiler (for native PoW libraries)

Install from source::

    git clone https://github.com/jimheapps/QSC-Node.git
    cd QSC-Node
    pip install -e .

This installs the following console scripts:

* ``qsc-node`` — run the QSC blockchain node
* ``qsc-cli`` — Click-based CLI wallet
* ``qsc-walletd`` — wallet daemon (wallet-as-a-service)
* ``qsc-grpcproxy`` — gRPC/JSON-RPC proxy for mining pools
* ``qsc-measure`` — PoW hashrate measurement utility
* ``qsc-deploy`` — cross-platform Docker node lifecycle helper
* ``qsc-dashboard`` — read-only local web dashboard for node statistics

Installing dependencies manually
--------------------------------

If you prefer to install dependencies yourself::

    pip install -r requirements.txt

Windows
-------

Use Docker Desktop with the cross-platform ``qsc-deploy`` command, or install
Python natively and run ``qsc-node`` with an explicit ``--qrldir``. For native
XMSSMT builds set ``OPENSSL_DIR`` to the OpenSSL installation, for example
``C:\Program Files\OpenSSL-Win64``.

Native libraries (``pyqrllib``, ``pyqryptonight``, ``pyqrandomx``, ``plyvel``)
require CMake, SWIG, and build tools. On macOS::

    brew install cmake swig openssl@3
    pip install pyqrllib pyqryptonight pyqrandomx plyvel

.. warning::

    Pre-built wheels of these libraries are not always compatible with the host
    interpreter. On macOS / Apple Silicon (and statically linked Pythons such as
    uv-managed interpreters) they may crash at import or during mining. These
    packages must then be built from source with specific flags. See
    :ref:`development` for the exact steps.

The ``qsc.crypto.xmssmt`` Cython extension additionally requires an XMSS
reference implementation under
``src/qsc/crypto/xmssmt/xmss-reference/`` plus OpenSSL headers; see
:ref:`development`.
