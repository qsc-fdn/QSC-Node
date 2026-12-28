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
* ``qscctl`` – one-command build/start/status/logs/stop/restart/reset helper.
* ``Makefile`` – shortcuts for the common ``qscctl`` commands.
* ``build_docker.sh`` / ``start_docker.sh`` – compatibility wrappers around ``qscctl``.

Quick start
-----------

Build if needed, start the node and wait for health with one command::

    qsc-deploy up

``qsc-deploy`` is installed with the package and works on Windows, macOS and
Linux. The repository also has a POSIX wrapper, ``./qscctl up``. The first run
creates ``.env`` from ``.env.example``. The command prints the P2P, public API
and metrics endpoints after the container becomes healthy.

Common commands::

    qsc-deploy status
    qsc-deploy logs
    qsc-deploy restart
    qsc-deploy stop
    qsc-deploy down       # keeps the qsc-data volume
    qsc-deploy reset      # removes the container and qsc-data volume; destructive
    qsc-deploy testnet    # switch .env to testnet and start
    qsc-deploy build
    qsc-deploy config

On POSIX, ``./qscctl <command>`` and ``make up/status/logs/down`` are
equivalent shortcuts. Windows users should use ``qsc-deploy`` or
``py qscctl <command>`` from the repository.

Direct Compose usage remains available::

    docker compose up -d --build

Building the image requires access to Docker Hub, the Debian package
repositories and PyPI.

The node stores chain state, wallets and logs in the ``qsc-data`` volume and
listens on:

* ``19001/tcp`` – P2P
* ``19009/tcp`` – public gRPC API
* ``9101/tcp`` – Prometheus metrics

Check status and follow logs::

    ./qscctl status
    ./qscctl logs

Stop the node while keeping the data volume::

    ./qscctl down

Use ``./qscctl reset`` only when you intentionally want to remove the chain
database and wallet volume.

Platform notes
--------------

* **Linux/macOS:** use ``qsc-deploy``, ``./qscctl``, or ``make``.
* **Windows:** use Docker Desktop with ``qsc-deploy up`` (or
  ``py qscctl up`` from the repository). The native ``start.sh`` and Makefile
  targets are POSIX-only.
* The Compose service uses ``QSC_CPUS`` (default ``2.0``) to limit container
  CPU. Override it in ``.env`` for dedicated miners.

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
    QSC_METRICS_PORT=9101

Pass the file to Compose::

    docker compose --env-file .env up -d

Testnet
-------

Run::

    qsc-deploy testnet

or set ``QSC_NETWORK=testnet`` in ``.env`` and run ``./qscctl up``. An explicitly
supplied ``--qscdir`` (which the container always supplies) is used exactly as
given, so the testnet state also lives under ``/data`` rather than a separate
``-testnet`` suffix.

Genesis and bootstrap validators
--------------------------------

The image ships the pinned mainnet genesis and the bootstrap validator registry
(``network/mainnet/validators.yml``), and the node loads the registry itself when
``config.yml`` does not set ``pos_validators``. Without it a fresh container
computes a different genesis state root and refuses to start — and because the
image's own ``/data/config.yml`` is hidden by a bind mount, the registry is read
from the package rather than from that file. Relative to genesis, ``QSC_DIR``
must be writable by the container user (``qsc``, uid 999).

The node refuses a public API bound to a non-loopback address without TLS.
Compose publishes ``19009`` and leaves ``QSC_ALLOW_INSECURE_API`` empty. The
entrypoint sets it to ``1`` on testnet and devnet, so ``qsc-deploy testnet``
starts with a plain API. On mainnet the variable stays unset and the node
refuses to start until you set ``QSC_ALLOW_INSECURE_API=1`` or configure the
TLS files. Terminate TLS in front of the published port, or configure the TLS
files, before exposing it to the internet.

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

The image and Compose service use the standard ``grpc.health.v1`` service on
``qsc.PublicAPI``. If the container reports unhealthy, run::

    qsc-deploy status
    qsc-deploy logs

Security notes
--------------

* The image runs as the non-root ``qsc`` user.
* The Compose service uses a read-only root filesystem, drops all Linux
  capabilities, enables ``no-new-privileges`` and sets a PID limit.
* Only P2P, public API and metrics ports are published by default.
* Admin, mining and debug APIs remain bound inside the container.
* Use a reverse proxy or firewall if you expose the public API publicly.
* Keep manifest/finality key files read-only and backed up outside the volume.
