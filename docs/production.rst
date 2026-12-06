Production deployment
=====================

This page covers the repository-side production assets. Launching a public
network still requires external infrastructure, independent security review and
legal/financial approval.

Deployment layout
-----------------

Recommended Linux layout::

    /usr/local/bin/qsc-node
    /var/lib/qsc/                 # chain data, config, keys
    /etc/systemd/system/qsc-node.service
    /var/backups/qsc/             # encrypted cold backups
    /var/log/qsc/                 # optional file logs

Run the node as an unprivileged ``qsc`` user. Do not expose admin, mining,
debug or wallet APIs publicly.

Systemd
-------

::

    sudo useradd --system --home /var/lib/qsc --shell /usr/sbin/nologin qsc
    sudo install -d -o qsc -g qsc -m 0750 /var/lib/qsc
    sudo cp deploy/config.production.yml /var/lib/qsc/config.yml
    sudo cp deploy/systemd/qsc-node.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now qsc-node

Replace the documentation IP placeholders in ``config.yml`` with real numeric seed IPs before starting. Peer entries must be ``IP:port``; hostnames are rejected. The unit runs
mainnet, binds the public API to loopback and exposes Prometheus metrics on
``127.0.0.1:9101``.

Docker
------

Recommended one-command workflow::

    ./qscctl up
    ./qscctl status
    ./qscctl logs

The first run creates ``.env`` from ``.env.example``. Use ``./qscctl down`` to
keep the volume, and ``./qscctl reset`` only when intentionally deleting chain
data. Equivalent Compose commands remain available::

    cp .env.example .env
    docker compose build
    docker compose up -d

Container integration tests use ``testcontainers`` and the built image:

::

    docker build -t qsc-node:production-test .
    PYTHONPATH=src pytest tests/integration -q

The image runs as the non-root ``qsc`` user and stores state in the
``qsc-data`` volume. The container entrypoint writes a minimal ``config.yml``
when ``/data/config.yml`` does not exist. For production, mount a reviewed
config file instead of relying on the generated one. When using the Docker
image, the public API must bind ``0.0.0.0`` inside the container and remain
restricted by the host firewall or a TLS reverse proxy; the systemd example
binds it to loopback on the host.

P2P
---

PQ transport is required by default. Set ``p2p_pq_required: false`` only during
a mixed-version rollout: it re-enables the plaintext fallback, which an active
attacker can force by blocking the handshake. Use ``p2p_pq_pins`` for trusted
infrastructure peers. Keep ``19001`` reachable
inbound; keep the APIs private.

APIs
----

Expose only the public API, preferably through a TLS reverse proxy or the
native ``public_api_tls_cert``/``public_api_tls_key`` settings. Keep the default
rate limits and enable request-size limits at the proxy. Admin, mining, debug
and wallet endpoints are disabled or loopback-only in the production example.

Security checks
---------------

The node refuses to start if admin, mining or debug APIs are enabled on a
non-loopback interface. Override only for isolated development::

    QSC_ALLOW_INSECURE_API=1 qsc-node ...

Run the deployment hygiene check before starting::

    PYTHONPATH=src python tools/security_check.py --qscdir /var/lib/qsc

It checks API bindings, mixed plaintext-PQ fallback, permissions on
``genesis_keys.json``, ``p2p_identity.json`` and ``wallet.json``, and fails if
``genesis_keys.json`` still holds the premine secret keys: they belong one per
file, mode ``0600``, outside any node backup.

CPU and mining capacity
----------------------

Block production is Proof-of-Stake: proposing and attesting are cheap and
there is no hashing thread pool. A proposer node should still have CPU
headroom so consensus, P2P and API serving never compete.

* The systemd unit runs with ``Nice=10``, ``CPUWeight=50`` and best-effort I/O.
* Docker Compose caps the container at ``QSC_CPUS`` (default ``2.0``) and drops
  all capabilities.
* Native ``start.sh`` runs at ``QSC_NICE`` (default ``10``); set ``QSC_NICE=0``
  to disable.
* For sustained mining, prefer a dedicated miner and keep public/API nodes
  non-mining. A public node needs low, predictable CPU more than hash power.

Monitoring
----------

Wallet writes are protected by a cross-process lock file (``wallet.json.lock``);
back up wallets only while the wallet daemon/CLI is not mutating them.

Use ``chrony`` or ``systemd-timesyncd`` to discipline the host clock. The
node retries NTP with backoff and falls back to the system clock if all NTP
servers are unavailable; it does not terminate.

Production deployments enable JSON structured logs with ``QSC_LOG_JSON=1``.
Set ``SENTRY_DSN`` to enable error reporting; leave it empty to disable.

All gRPC servers expose the standard ``grpc.health.v1`` health service.
The Compose healthcheck probes ``qsc.PublicAPI``; use the same service name
for load balancers and orchestration checks.

For local testing, the separate ``QSC_explorer`` project serves a read-only
HTML/JSON view of the public API; keep it bound to loopback and do not use it as
a public status page. Creating, importing or spending from a wallet is a separate
app (``QSC_wallet``) and is not part of the explorer.

Enable metrics with::

    qsc-node --network-type mainnet --qscdir /var/lib/qsc \
      --metrics-port 9101 --metrics-bind 127.0.0.1

Use ``deploy/prometheus/qsc-scrape.example.yml`` and
``deploy/prometheus/qsc-node.rules.yml``. Alert on zero peers, unsynced state,
stalled height, finality lag, equivocation and a large mempool.

Image scanning
--------------

Scan the built image for actionable HIGH/CRITICAL vulnerabilities and generate
an image SBOM::

    deploy/security/scan_image.sh qsc-node:production-test

Reports are written to ``security-reports/`` (git-ignored). The scanner ignores
unfixed base-image findings; fixable findings fail the command.

After pushing the image to a registry, attach the CycloneDX attestation and
Sigstore signature with keyless OIDC::

    deploy/security/attest_image.sh registry.example/qsc-node:TAG

The CI image-security job builds the image, uploads Trivy SARIF results and the
CycloneDX image SBOM. Registry signing/attestation requires a registry push and
Sigstore identity and is intentionally kept as a release step.

Backups
-------

Encrypted, deduplicated backup with restic::

    sudo install -m 0600 deploy/backup.env.example /etc/qsc/backup.env
    sudo install -m 0600 /dev/null /etc/qsc/restic-password
    # write the repository password into /etc/qsc/restic-password
    sudo restic init
    sudo deploy/backup_qsc_restic.sh

The backup script stops the service for a consistent LevelDB snapshot,
backs up the complete QSC directory, applies daily/weekly/monthly retention,
and restarts the node. Set ``RESTIC_PASSWORD_FILE``; never place the password
in the repository.

Restore::

    sudo QSC_RESTORE_REPLACE=1 deploy/restore_qsc_restic.sh latest

The script verifies the restored files, moves the old data directory aside,
copies the verified snapshot into place and restarts the service. Use
``RESTIC_PATH`` when restoring a backup originally taken from a different
absolute path.

For scheduled daily backups install ``deploy/systemd/qsc-backup.service`` and
``deploy/systemd/qsc-backup.timer`` and place the environment in
``/etc/qsc/backup.env``.

The older tar-based ``backup_qsc.sh``/``restore_qsc.sh`` scripts remain as a
minimal fallback for hosts without restic.

Log rotation
------------

If file logging is used, install ``deploy/logrotate/qsc-node``. With systemd,
logs go to the journal and journal retention should be configured instead.

Release and rollback
--------------------

* Release only from a clean tagged commit.
* Keep the previous image/package and data backup available.
* Test restore and rollback before every upgrade.
* Verify the genesis hash and network manifest before starting a new network.

Known launch blockers
---------------------

The following cannot be completed by repository changes alone:

* Public seed nodes and DNS seed infrastructure.
* Validator key ceremony (ML-DSA-44 / SLH-DSA) and minimum-stake deposits.
* Multi-validator public testnet with fault injection (downtime, equivocation).
* Independent security audit, legal review and treasury approval.
* Finality and fork-choice vector verification on x86-64 and ARM64.
