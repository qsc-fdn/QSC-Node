Stress testing
==============

``tools/stress_test.py`` is a live test harness. It does not modify node code.

Basic burst
-----------

.. code-block:: sh

    PYTHONPATH=src python tools/stress_test.py \
      --count 500 --senders 8 \
      --funding-key ~/.qsc/genesis_keys.json.d/treasury.json \
      --follow-port 20109

The harness:

* generates ephemeral ML-DSA-44 senders (or loads ``--key-file``),
* funds senders from a founder key,
* signs and pushes transfers in parallel,
* waits for nonce progress and an empty mempool,
* checks follower height/hash convergence,
* reports push/confirm throughput, latency, and state-size growth,
* returns non-zero on rejected transactions or a failed convergence check.

Use ``--json-out`` to retain the machine-readable result. Large bursts can
require a follower catch-up time above the default timeout; increase
``--timeout`` for multi-thousand-transaction runs.

Existing funded sender
----------------------

.. code-block:: sh

    PYTHONPATH=src python tools/stress_test.py \
      --count 1000 --senders 1 \
      --key-file /tmp/qsc-sender.json \
      --fund-amount 0 \
      --follow-port 20109

``--keys-out`` saves generated sender keys for reuse. Never commit a key file
containing a secret key.

Rate limiting
-------------

The default public API allows 20 transaction pushes per minute per IP. A
stress run that exceeds this will report rejected pushes. For a disposable
testnet, raise the limit in the node config:

.. code-block:: yaml

    public_api_tx_push_rate_limit: 20000
    public_api_tx_push_rate_limit_window: 60

Keep the production default enabled on reachable nodes.

What to watch
-------------

* ``accepted`` must equal the requested count.
* ``unconfirmed_after`` must be zero.
* ``height_after`` must increase and the follower must report the same tip.
* ``state_mb_after`` should stay bounded as the retention window advances.
* Monitor the node logs for ``Chain-state monitor failed``, bans, or P2P
  encryption errors.
* Blocks larger than gRPC's default 4 MiB require the shared 32 MiB message
  limits in ``qsc.core.misc.grpc_config`` on both node servers and clients.

A failed convergence check usually means the follower missed a block or a
peer connection was dropped. Restarting the follower should trigger catch-up;
if it does not, inspect the peer's secure-channel state and the P2P logs.
