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

::

    cp .env.example .env
    docker compose build
    docker compose up -d

The image runs as the non-root ``qsc`` user and stores state in the
``qsc-data`` volume. The container entrypoint writes a minimal ``config.yml``
when ``/data/config.yml`` does not exist. For production, mount a reviewed
config file instead of relying on the generated one. When using the Docker
image, the public API must bind ``0.0.0.0`` inside the container and remain
restricted by the host firewall or a TLS reverse proxy; the systemd example
binds it to loopback on the host.

P2P
---

Set ``p2p_pq_required: true`` only when every peer runs a PQ-capable release.
Use ``p2p_pq_pins`` for trusted infrastructure peers. Keep ``19001`` reachable
inbound; keep the APIs private.

APIs
----

Expose only the public API through a TLS reverse proxy. Keep the default
rate limits and enable request-size limits at the proxy. Admin, mining, debug
and wallet endpoints are disabled or loopback-only in the production example.

Monitoring
----------

Enable metrics with::

    qsc-node --network-type mainnet --qrldir /var/lib/qsc \
      --metrics-port 9101 --metrics-bind 127.0.0.1

Use ``deploy/prometheus/qsc-scrape.example.yml`` and
``deploy/prometheus/qsc-node.rules.yml``. Alert on zero peers, unsynced state,
stalled height, finality lag, equivocation and a large mempool.

Backups
-------

Cold backup::

    sudo deploy/backup_qsc.sh /var/backups/qsc

The script stops the service, archives the complete QSC directory, writes a
SHA-256 checksum and restarts the service. Backups contain node keys and must
be encrypted and stored offline. Optional GPG encryption is enabled with
``QSC_BACKUP_GPG_RECIPIENT``.

Restore::

    sudo QSC_RESTORE_REPLACE=1 deploy/restore_qsc.sh /var/backups/qsc/qsc-...tar.gz

The old data directory is moved aside before extraction.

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
* Mainnet hashrate measurement and multi-day soak testing.
* Native legacy Qryptominer test execution on the production Linux target.
  The macOS ARM64 test is skipped because the legacy backend crashes there;
  QRandomX is the active production algorithm.
* Independent security audit, legal review and treasury/key-ceremony approval.
* Mainnet launch hashrate confirmation for ``genesis_difficulty``.
