===
QSC
===

QSC (Quantum Safe Coin) is a quantum-resistant cryptocurrency node implementation.
It uses **XMSS (eXtended Merkle Signature Scheme)** for post-quantum digital
signatures, designed to remain secure against attacks by quantum computers that
would break ECDSA/RSA used by Bitcoin and Ethereum.

.. note::

    This is the main page of the QSC documentation, formatted in
    `reStructuredText`_. Add additional pages by creating ``.rst`` files in
    ``docs`` and adding them to the `toctree`_ below.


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


Contents
========

.. toctree::
   :maxdepth: 2

   Overview <readme>
   Installation <installation>
   Configuration <configuration>
   Usage <usage>
   Development <development>
   Upstream sync <upstream>
   API Reference <api/modules>
   Contributions & Help <contributing>
   License <license>
   Authors <authors>
   Changelog <changelog>


Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`

.. _toctree: https://www.sphinx-doc.org/en/master/usage/restructuredtext/directives.html
.. _reStructuredText: https://www.sphinx-doc.org/en/master/usage/restructuredtext/basics.html
