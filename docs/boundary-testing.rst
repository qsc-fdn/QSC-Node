Boundary testing
================

``tools/boundary_test.py`` is a live harness for transaction and API edges.

Covered cases
-------------

* exact ``amount + fee == balance``
* balance exceeded by one shor
* zero-fee transfer
* two different transfers sharing the same nonce
* state-snapshot paging with a tiny page size
* follower convergence

Run with fresh funded accounts:

.. code-block:: sh

    PYTHONPATH=src python tools/boundary_test.py \
      --funding-key ~/.qsc/genesis_keys.json.d/treasury.json \
      --follow-port 20109

Or reuse four funded sender records and skip funding:

.. code-block:: sh

    PYTHONPATH=src python tools/boundary_test.py \
      --funding-key ~/.qsc/genesis_keys.json.d/treasury.json \
      --key-file /tmp/stress-senders.json \
      --fund-amount 0 \
      --follow-port 20109

Expected behavior
-----------------

* An exact-balance transfer leaves a zero balance.
* A transfer exceeding the balance is accepted by the push API but is not
  mined and does not advance the nonce.
* Zero-fee transfers are valid while the base fee is zero.
* Duplicate-nonce transfers cannot both apply.
* Snapshot pages have a single root, no duplicate accounts, and terminate with
  ``done``.
* The follower reaches the primary node's tip.

A non-zero exit means one of the boundary assertions failed.
