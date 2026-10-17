=========
Changelog
=========

Version 1.0.0
=============

Fixed
-----

- Regenerated the genesis block with a valid XMSS key so the chain can load
  with current ``pyqrllib`` builds.
- ``Block.validate`` now preserves an already-set seed hash instead of
  overwriting it, so the header hash computed at creation matches validation.
- ``Block.validate`` now validates slave transactions against the master
  address, including slaves registered earlier in the same block.
- ``ChainManager.load`` seeds the genesis transfer sender's balance.
- ``PublicAPIService.GetOTS`` only substitutes the signature-derived OTS index
  when the chain lookup returns nothing.
- ``Miner.prepare_next_unmined_block_template`` now starts mining.
- ``QRXPoWValidator`` reverses the target for ``pyqrandomx`` and defaults
  ``None`` seed hash/height.
- Wallet address handling is case-insensitive and consistently uses the ``Q``
  prefix.
- ``DependencyChecker`` verifies versionless requirements are installed.
- Fixed a ``SIGBUS`` during CryptoNight mining by allocating the 2 MB
  scratchpad on the heap (``-DFORCE_USE_HEAP``).

Changed
-------

- Disabled XMSS^MT signing by default (``WITH_XMSSMT = False``); the released
  ``pyqrllib`` does not expose an XMSSMT signature type.
- Replaced the default peer list with an empty list.
- Modernised tooling: ``unittest.mock``, ``logging``, ``importlib.metadata``,
  and updated packaging metadata.

Added
-----

- Development and build documentation, including native dependency build
  instructions and testing guidance.
