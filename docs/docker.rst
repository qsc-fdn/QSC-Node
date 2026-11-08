.. _docker:

Docker deployment
=================

QSC ships a production Docker image and a Compose file for a single node.

Files
-----

* ``Dockerfile`` – multi-stage build for Python 3.12 on Debian Bookworm.
* ``docker-compose.yml`` – node service, persistent volume, ports and health check.
* ``docker/entrypoint.sh`` – maps environment variables to ``qsc-node`` arguments.
* ``docker/config.yml`` – container default configuration; binds the public gRPC API to ``0.0.0.0``.
* ``build_docker.sh`` – builds the image.
* ``start_docker.sh`` – starts the Compose service.

Quick start
-----------

Build and start the node::

    ./build_docker.sh
    ./start_docker.sh

Or directly with Compose::

    docker compose up -d --build

Building the image requires access to Docker Hub, the Debian package
repositories and PyPI.

The node stores chain state, wallets and logs in the ``qsc-data`` volume and
listens on:

* ``19001/tcp`` – P2P
* ``19009/tcp`` – public gRPC API
* ``9101/tcp`` – Prometheus metrics

Check status::

    docker compose ps
    docker compose logs -f qsc-node

Stop the node::

    docker compose down

Keep the data volume when stopping; it contains the chain database and wallet
files.

Configuration
-------------

The container entrypoint maps environment variables to ``qsc-node`` options.

.. list-table::
   :header-rows: 1

   * - Variable
     - Default
     - Meaning
   * - ``QSC_NETWORK``
     - ``mainnet``
     - ``mainnet`` or ``testnet``.
   * - ``QSC_MINING_ADDRESS``
     - empty
     - Mining reward address. Setting this enables mining.
   * - ``QSC_MINING_THREADS``
     - empty
     - Mining thread count. Empty uses the config-file default.
   * - ``QSC_METRICS_PORT``
     - ``9101``
     - Prometheus metrics port inside the container. Set to ``0`` to disable.
   * - ``QSC_METRICS_BIND``
     - ``0.0.0.0``
     - Metrics bind address.
   * - ``QSC_MANIFEST``
     - empty
     - Signed network manifest path or HTTPS URL.
   * - ``QSC_MANIFEST_KEYRING``
     - empty
     - Path to the manifest keyring JSON file.
   * - ``QSC_MANIFEST_THRESHOLD``
     - empty
     - Required number of manifest signatures.
   * - ``QSC_FINALITY_KEY``
     - empty
     - Path to a mode-0600 finality signing key.
   * - ``QSC_EXTRA_ARGS``
     - empty
     - Additional ``qsc-node`` arguments.

Example ``.env`` file (see ``.env.example``)::

    QSC_NETWORK=mainnet
    QSC_MINING_ADDRESS=Q...
    QSC_MINING_THREADS=4
    QSC_METRICS_PORT=9101

Pass the file to Compose::

    docker compose --env-file .env up -d

Testnet
-------

Set ``QSC_NETWORK=testnet``. An explicitly supplied ``--qrldir`` (which the
container always supplies) is used exactly as given, so the testnet state also
lives under ``/data`` rather than a separate ``-testnet`` suffix.

Mining
------

Set ``QSC_MINING_ADDRESS`` to a valid QSC address. Mining is disabled when this
variable is empty.

Metrics
-------

The default Compose file enables Prometheus metrics on ``9101``. Disable the
metrics server with::

    QSC_METRICS_PORT=0

The Compose port mapping remains ``9101:9101``; remove that mapping if you do
not want the port published.

Manifests and finality keys
---------------------------

Mount the signed manifest, keyring and finality key into the container and set
the corresponding environment variables. For example::

    volumes:
      - qsc-data:/data
      - ./network.json:/data/network.json:ro
      - ./manifest-keys.json:/data/manifest-keys.json:ro
      - ./finality-key.json:/data/finality-key.json:ro

    environment:
      QSC_MANIFEST: /data/network.json
      QSC_MANIFEST_KEYRING: /data/manifest-keys.json
      QSC_MANIFEST_THRESHOLD: 2
      QSC_FINALITY_KEY: /data/finality-key.json

Keep key files read-only and never commit them.

The node also creates a Falcon-1024 P2P identity at
``/data/p2p_identity.json``. It is not a financial key, but back it up if you
use ``p2p_pq_pins`` for peer identity continuity. P2P encryption settings can be
placed in the mounted ``/data/config.yml``; see :ref:`p2p-encryption`.

Manual Docker run
-----------------

Build the image::

    docker build -t qsc-node:latest .

Run a temporary node::

    docker run --rm \
      -p 19001:19001 \
      -p 19009:19009 \
      -p 9101:9101 \
      -v qsc-data:/data \
      qsc-node:latest

Run testnet::

    docker run --rm \
      -e QSC_NETWORK=testnet \
      -p 19001:19001 \
      -p 19009:19009 \
      -p 9101:9101 \
      -v qsc-testnet-data:/data \
      qsc-node:latest

Persistent storage
------------------

Compose creates a named volume, ``qsc-data``. To inspect it::

    docker volume inspect qsc_node_qsc-data

To use a host directory instead, replace the volume mapping with::

    volumes:
      - /your/host/path:/data

Ensure the directory is writable by the container's ``qsc`` user (UID 999 by
default). On Linux::

    sudo chown 999:999 /your/host/path

Health check
------------

Compose checks that the public gRPC API is listening on ``QSC_PUBLIC_API_PORT``.
If the container reports unhealthy, inspect logs::

    docker compose logs qsc-node

Security notes
--------------

* The image runs as the non-root ``qsc`` user.
* Only P2P, public API and metrics ports are published by default.
* Admin, mining and debug APIs remain bound inside the container.
* Use a reverse proxy or firewall if you expose the public API publicly.
* Keep manifest/finality key files read-only and backed up outside the volume.
