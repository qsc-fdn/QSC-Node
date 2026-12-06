Cloud test deployment
=====================

This is a testnet topology for validating a local miner with cloud peers. It is
not a production mainnet deployment.

Reference topology
------------------

Two Compute Engine VMs on a dedicated VPC:

* ``qsc-public`` — small public/sync node with the public API.
* ``qsc-miner`` — dedicated miner; API bound to loopback.

Use a private subnet and restrict ingress:

* SSH only from the operator IP.
* P2P (``19001``) only from local infrastructure or the private subnet.
* Public API (``19009``) only from the operator IP or a TLS reverse proxy.

Artifact image
--------------

Build the image with Cloud Build and publish it to Artifact Registry:

.. code-block:: sh

    gcloud artifacts repositories create qsc \
      --repository-format=docker --location=us-central1
    gcloud builds submit \
      --tag us-central1-docker.pkg.dev/PROJECT/qsc/qsc-node:cloud .

The repository can be public for a disposable test environment; use IAM for
private production images.

Local-to-cloud sync
-------------------

For a testnet where the local nodes are behind NAT, forward the local P2P ports
to the cloud public node with a reverse SSH tunnel:

.. code-block:: sh

    ssh -N -R 127.0.0.1:19002:127.0.0.1:20001 \
           -R 127.0.0.1:19003:127.0.0.1:20101 \
           USER@CLOUD_PUBLIC_IP

Configure the cloud public node to peer with the tunnel endpoints and the
cloud miner to peer with the public node. Local nodes should peer with the
cloud public node's P2P address.

The tunnel is only a test mechanism. For longer-lived deployments use
WireGuard or another managed VPN, or run the local miner on a public seed node.

Dashboard peer aliases
----------------------

Tunneled peers otherwise appear as ``127.0.0.1``. Map them to real infrastructure
labels:

.. code-block:: sh

    qsc-dashboard --rpc-port 20009 \
      --peer-alias '127.0.0.1:20101=local-b 192.168.1.50:20101' \
      --peer-default-alias 'cloud-public 34.1.2.3:19001'

Use ``--peer-alias`` for stable peers and ``--peer-default-alias`` for tunnel
endpoints with ephemeral source ports.

Cleanup
-------

Test VMs and the Artifact Registry repository incur charges. Stop or remove them
when finished:

.. code-block:: sh

    gcloud compute instances stop qsc-public qsc-miner --zone=us-central1-a
    gcloud compute instances delete qsc-public qsc-miner --zone=us-central1-a --quiet
    gcloud compute firewall-rules delete qsc-ssh qsc-p2p qsc-p2p-admin qsc-api --quiet
    gcloud compute networks subnets delete qsc-us-central1 --region=us-central1 --quiet
    gcloud compute networks delete qsc-net --quiet
