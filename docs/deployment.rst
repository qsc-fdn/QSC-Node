.. _deployment:

Deployment
==========

QSC runs a pure proof-of-stake network. This page covers the local validator
network and the parameters it shares with a deployed node:

* **Local validator network** — a multi-validator chain on one host, for
  development and integration testing (``tools/qsc_network.py``).

Cloud nodes are deployed from the separate ``QSC_deploy`` project (see its
``docs/cloud-node-deployment.md``); nothing on this page requires a cloud
provider. Both cloud and local nodes assume the genesis already contains the
validator registry (see :ref:`pos-production`). The economic and consensus parameters are
identical on testnet and mainnet; see :ref:`pos-production` for the parity
table.


Prerequisites
-------------

* Python 3.12 and the node installed/importable (``PYTHONPATH=src`` or an
  installed package).
* Validator keys and a genesis that pre-stakes them (``tools/create_genesis.py``
  with ``--validators-file`` and ``--stake-file``).


Local validator network
-----------------------

``tools/qsc_network.py`` starts, stops, and inspects the local validator set with
one command each. It discovers node directories automatically and handles the
details that are easy to get wrong by hand (``PYTHONPATH``, detached start,
reliable shutdown, finality wait).

.. code-block:: sh

    PYTHONPATH=src python tools/qsc_network.py up       # start, wait for finality
    PYTHONPATH=src python tools/qsc_network.py down     # stop all validators
    PYTHONPATH=src python tools/qsc_network.py status   # height / finalized / peers
    PYTHONPATH=src python tools/qsc_network.py restart

Node directories are read from ``QSC_NET_DIR`` (default
``~/.qsc-mainnet-validators``). For each validator ``<a|b|c|d>`` it uses
``<dir>/node-<name>`` when present and falls back to ``~/.qsc`` for ``a``. Override
the interpreter with ``QSC_NET_PYTHON``.

``up`` prints per-node ``height``, ``finalized`` and ``peers`` after finality is
reached. Peers usually reconnect within ~30 s of a restart; run ``status`` again
to confirm.

Shutdown is hard: ``stop`` sends ``SIGTERM`` then ``SIGKILL``, and additionally
``pkill``s any process launched with that node's exact ``--qscdir``. This matters
because a node started manually with ``nohup`` may hold its LevelDB lock after a
pid file goes stale; without the extra ``pkill`` the next ``up`` fails with
``lock ... LOCK: Resource temporarily unavailable``.


One command per role
--------------------

``qsc-run-node`` writes a node home for one role (the key, ``config.yml`` and
the P2P identity), then starts the node.

.. code-block:: sh

    qsc-run-node --role validator     # bonded proposer, mines
    qsc-run-node --role attester      # free key, votes only
    qsc-run-node --role follower      # no key, serves the public API

* **validator** — bonded proposer. Signs blocks and finality votes, and needs
  ``pos.REGISTRATION_BOND`` of balance before it registers.
* **attester** — free key. Signs finality votes only; no bond, no balance.
* **follower** — no key. Follows the chain and serves the public API.

Without the script installed, ``PYTHONPATH=src python -m qsc.run_node`` is the
same command.

Leave ``--name`` out and the tool takes the first free ``<role>-<n>`` from the
base directory, so the name never collides. The signer name comes from the key
file, so no id is typed twice. The command prints the fingerprint of the new
P2P identity: add it under ``p2p_pq_trusted_identities`` on every peer, or the
peers drop the new node at the handshake. Ports default to the first free pair
from 19501 (p2p) and port + 8 (API). ``--register`` also registers the key on
chain; ``--no-start`` writes the files and leaves the node stopped.


Parameters
----------

Both paths use the same consensus/economic parameters (see :ref:`pos-production`
for the full parity list). The node config sets:

.. code-block:: yaml

    pos_enabled: true
    pos_activation_height: 0
    pos_block_interval: 60
    pos_min_stake: 1000000000000         # 1,000 QSC (display only)
    pos_attester_fraction: 2000          # 20%
    pos_validators: [ ... ]              # the on-chain registry (a-d, plus any registered)
    finality_keyring_file: /data/finality_keyring.json
    finality_key_file: /data/pos-<id>.json
    peer_list: [ ... ]

Finality signing needs **both** the keyring and a per-node signing key. A node
without ``finality_key_file`` (or without a keyring) silently stops voting, so
``finalized`` stays at ``0`` even while ``height`` grows. The signing key file must
contain a ``key_id`` that is present in the keyring.


Proposer selection and zero-stake validators
--------------------------------------------

Proposers are chosen **by stake** and validators below ``MIN_STAKE`` (1,000 QSC)
are not eligible (``qsc.core.pos.proposer_for``). Registration moves the bond into
the registrant's staked balance, so a freshly registered validator starts eligible
to propose. A validator whose stake a liveness charge burns below the bond leaves
the proposer set. From block 1,200 that same block also deregisters the key, so
it cannot restake and return: rejoining needs a new key. A voluntary unstake is
not an eviction. The equal-turn helper
``pos.select_proposer_equal`` is not wired into the live selection path; enabling
it for zero-stake proposers is a consensus change and would need a versioned fork
height.


Eviction from block 1,200
-------------------------

``pos.EVICTION_ACTIVATION_HEIGHT`` is 1,200. It is a hard fork, and it covers two
rules:

* A free attester that misses 90% of its drawn slots in a window is deregistered
  when the window closes. The counters start at 1,200, so the first attester
  judgement is at height 10,080.
* A liveness charge that burns a validator's bond below ``MIN_STAKE`` deregisters
  the key at that block.

Every node must run a binary with this rule before block 1,200. An older binary
writes a different registry leaf and a different state root from that block, so
it stops following the chain. Build the image, roll it out to every validator
and every attester, and check that each node reports a ``block_height`` at or
above 1,200.

A node that ran the old code past 1,200, or that was down across it, does not
rejoin by catching up. Roll it back to a block before 1,200 and replay it with
the new code, or resync it from a peer.


Updating a running network
--------------------------

Local validators are restarted with ``tools/qsc_network.py restart`` (staggered,
clears peer bans, waits for finality). Cloud nodes are built and rolled out from
the ``QSC_deploy`` project with ``./qscdeploy``; that project's
``docs/cloud-node-deployment.md`` covers the image build, rollout, peering and
free-tier caveats.


Verifying a deployment
----------------------

Query a node's public API (it listens on loopback):

.. code-block:: python

    import grpc
    from qsc.generated import qsc_pb2, qsc_pb2_grpc
    stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('127.0.0.1:19009'))
    info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=3).info
    print(info.block_height, info.finalized_height, info.num_connections)

A healthy network shows a rising ``block_height`` with ``finalized_height``
tracking it and at least one peer. ``finalized_height == 0`` while the height grows
means finality signing is misconfigured.
