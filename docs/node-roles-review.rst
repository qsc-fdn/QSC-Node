Node roles and QSC_web commands check
=====================================

Checked on 2026-12-15 against the main checkout (commit 6f35289).

Roles
-----

``python -m qsc.run_node`` supports three roles: ``validator``, ``attester``
and ``follower``. The ``qsc-run-node`` console script starts the same code.

* Follower: ``--role follower --no-start`` wrote ``config.yml`` and
  ``p2p_identity.json`` and printed the fingerprint. A follower started with
  ``--peer 127.0.0.1:1`` reached ``synced`` in the log.
* Validator: ``--role validator --no-start`` created the key with mode 0600,
  wrote the config and printed the address. A second call with ``--register
  --force`` reused the same key and home and stopped with "bond the address
  needs 1000.000000000 QSC before registration" (exit 1). The funded path was
  not run.
* Attester: ``--role attester --register --no-start`` against a local node API
  returned ``error_code: SUBMITTED`` and exit 0. Registration is free above
  ``ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT = 2420``. Mainnet was at height 2,899
  on that day, so free join is active.

Other checks
------------

* Seed peers ``151.145.54.229:19009`` and ``34.41.7.29:19009`` were reachable
  at height 2,899 (finalized 2,898/2,899).
* The seed API answered ``GetAddressState`` and ``GetOptimizedAddressState``
  for a fresh address (nonce 0, balance 0).
* ``tests/core/test_OpenMembership.py`` passed: 20 tests.
* ``python -m qsc.deploy --help`` runs; the ``qsc-deploy`` entry point exists
  in ``setup.cfg``.

Web page correction
-------------------

QSC_web said the free attester cap is 64. The code sets
``MAX_FREE_ATTESTERS = 1000``. The 64 is ``ATTESTER_COMMITTEE_SIZE``: 64
attesters are drawn each epoch to sign. The text in
``/Users/jimhe/Documents/QSC_web/index.html`` and
``/Users/jimhe/Documents/QSC_web/zh/index.html`` was corrected, and a stale
comment in ``RegisterValidatorTransaction.py`` was fixed.

Not tested
----------

No real mainnet registration transaction was sent. The funded validator
success path was not run.
