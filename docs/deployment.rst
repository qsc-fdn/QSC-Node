Deployment
==========

QSC runs a pure proof-of-stake network. This page covers the two supported
deployment paths and the parameters they share:

* **Local validator network** — a multi-validator chain on one host, for
  development and integration testing (``tools/qsc_network.py``).
* **Cloud node** — a single node on GCP that peers with the local validators
  (``tools/deploy_cloud_node.sh``).

Both assume the node's genesis already contains the validator registry (see
:ref:`pos-production`). The economic and consensus parameters are identical on
testnet and mainnet; see :ref:`pos-production` for the parity table.


Prerequisites
-------------

* Python 3.12 and the node installed/importable (``PYTHONPATH=src`` or an
  installed package).
* Validator keys and a genesis that pre-stakes them (``tools/create_genesis.py``
  with ``--validators-file`` and ``--stake-file``).
* For the cloud path: ``gcloud`` authenticated and a project with billing
  enabled.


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
``pkill``s any process launched with that node's exact ``--qrldir``. This matters
because a node started manually with ``nohup`` may hold its LevelDB lock after a
pid file goes stale; without the extra ``pkill`` the next ``up`` fails with
``lock ... LOCK: Resource temporarily unavailable``.


Cloud node
----------

``tools/deploy_cloud_node.sh`` deploys one node to GCP that syncs from the local
validators. Because the local host is behind NAT, the cloud node does not dial the
local nodes; a local validator dials the cloud node's public P2P port.

.. code-block:: sh

    tools/deploy_cloud_node.sh follower    # sync/validate, tracks finality
    tools/deploy_cloud_node.sh validator   # also load a signing key (see below)

The script:

* creates the P2P firewall rule ``qsc-p2p-net`` (tcp ``19001``) on the VM's
  **actual** VPC — a rule created on the default network is silently ignored when
  the VM lives on another network such as ``qsc-net``;
* copies the operator's cached genesis (``~/.qsc/genesis.pb``, override with
  ``GENESIS_PB``) into the node dir: the image ships no genesis, and a cloud
  node cannot fetch one because the local cluster is behind NAT;
* ships the validator keyring so a follower tracks finality;
* forces secret key files to mode ``0600`` (``load_signing_key`` rejects anything
  group/other readable);
* keeps the public API on **loopback** — binding a non-TLS API to ``0.0.0.0`` is
  refused by the node's security check. Reach it over an SSH tunnel:

.. code-block:: sh

    gcloud compute ssh <vm> --zone=<zone> -- -L 19009:127.0.0.1:19009

After it is running, connect it to the chain by adding the cloud P2P endpoint to a
running local validator's ``peer_list`` and restarting that validator:

.. code-block:: yaml

    peer_list:
      - 127.0.0.1:19101
      - $QSC_GCP_VM_IP:19001   # cloud node

Environment overrides: ``PROJECT``, ``ZONE``, ``VM``, ``NETWORK``, ``IMAGE``,
``CLUSTER``, ``VALIDATORS_DIR``, ``API_HOST``.


Parameters
----------

Both paths use the same consensus/economic parameters (see :ref:`pos-production`
for the full parity list). The node config sets:

.. code-block:: yaml

    pos_enabled: true
    pos_activation_height: 0
    pos_block_interval: 60
    pos_min_stake: 10000000000000        # 10,000 QSC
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

Proposers are chosen **by stake** and validators below ``MIN_STAKE`` (10,000 QSC)
are not eligible (``qsc.core.pos.proposer_for``). A freshly registered validator
with zero balance therefore **attests** (earning into its Mode-2 pending pool) but
does **not** propose until it accrues 10,000 QSC. The equal-turn helper
``pos.select_proposer_equal`` is not wired into the live selection path; enabling
it for zero-stake proposers is a consensus change and would need a versioned fork
height.


Updating a running network
--------------------------

``tools/update_nodes.sh`` is the single entry point for rolling out code. It builds
the amd64 image on Cloud Build, recreates each cloud container (preserving
``/var/lib/qsc``), keeps the local dialer's ``peer_list`` pointed at the cloud P2P
endpoints, restarts the local validators, then prints status.

.. code-block:: sh

    tools/update_nodes.sh status                 # local + cloud health
    tools/update_nodes.sh update                 # build + roll out everything
    tools/update_nodes.sh update --no-build      # reuse the current image
    tools/update_nodes.sh update --target cloud  # cloud nodes only
    tools/update_nodes.sh update --target oracle # one node
    tools/update_nodes.sh restart-local          # local validators only

Provider/runtime details are handled internally: GCP uses Docker; Oracle uses
Podman with an SELinux ``:Z`` bind mount and a short-lived Artifact Registry
login token. Endpoints are overridable via ``QSC_*`` environment variables (see
``tools/update_nodes.sh help``).

After a successful rollout the image is removed from Artifact Registry so the
free-tier storage allowance stays at $0. Pass ``--keep-image`` to retain it;
that is required if you intend a later ``--no-build`` rollout.

A cloud node restart can briefly pause one block height if that node is the
elected proposer; it resumes as soon as the container is back. Keeping the local
quorum (4/6) healthy while updating cloud nodes keeps finality live.


Verifying a deployment
----------------------

Query any node's public API (loopback locally, or over an SSH tunnel for the
cloud node):

.. code-block:: python

    import grpc
    from qsc.generated import qsc_pb2, qsc_pb2_grpc
    stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('127.0.0.1:19009'))
    info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=3).info
    print(info.block_height, info.finalized_height, info.num_connections)

A healthy network shows a rising ``block_height`` with ``finalized_height``
tracking it and at least one peer. ``finalized_height == 0`` while the height grows
means finality signing is misconfigured.
