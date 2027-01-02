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
* Before rolling back to a build that predates binary snapshots, delete the
  ``<height>.snapshot`` files and their ``.pages`` and ``.pages.idx`` sidecars
  under ``state_snapshots``. Old builds cannot read the binary format.
* Verify the genesis hash and network manifest before starting a new network.

Security hardening (audit, December 2026)
-----------------------------------------

These changes answer the findings in ``docs/audit-report.rst``. Most are on by
default; the two log and API settings below are opt-in for hosts that need
them.

**Local gRPC surfaces (H-01).** The admin, debug and wallet servers now support
TLS and a bearer token, like the public API. A server that binds a
non-loopback address refuses to start without TLS, and the admin and wallet
servers also refuse without a token. Set ``admin_api_tls_cert``,
``admin_api_tls_key``, ``admin_api_auth_token``, and the matching
``debug_api_*`` and ``wallet_api_*`` keys. Keep the loopback defaults unless you
have a specific need. ``QSC_ALLOW_INSECURE_API=1`` exists for a lab only and
prints the reason it is unsafe.

**Signature work per block (H-03).** From block 1,200 a block may force at most
``pos.MAX_BLOCK_SIGNATURE_CHECKS`` (8,192) signature checks: one per
transaction signature (a slash checks two, so it counts two), plus one per
finality certificate signer and attester. A block above the budget is invalid. This bounds the verification
work in a 16 MiB block to about 0.5 s. It does not delay the gRPC threads
(L-05): a measured second thread waited at most 0.7 ms while one thread
verified signatures without a pause, and at most 9.4 ms during pure-Python
work, which is the interpreter switch interval and not the block size.

**Admission checks (M-01).** ``ChainManager.add_block`` now runs the header
consensus checks itself, so fast sync, RPC paths and tools cannot add a block
that skipped them. Transaction and coinbase rules still run while state is
applied.

**Mempool (M-04).** A full pool evicts the entry with the worst fee per byte
when the new transaction pays a better rate. The replacement rule (a 10% fee
bump and no lower fee per byte) is unchanged. ``transaction_minimum_fee`` is
enforced at pool entry; raise it above 0 to set a relay floor.

**Supply chain (M-05).** ``requirements.lock`` pins every Python dependency by
sha256 and CI installs it with ``--require-hashes``. A fixed ML-DSA-44 vector
in ``tests/crypto/data/signature_vectors.json`` fails a test when a library
change stops an existing signature or address from verifying. Native builds
still use the host OpenSSL; build the image from the pinned base image and keep
the SBOM (``deploy/sbom``) with the release.

**Second review (R-01 to R-06).** From block 1,200 the chain applies these
rules. Delegated stake counts once: weight is own stake minus stake delegated
out plus stake delegated in (R-01). Fork choice scores a branch from the
certificates committed in its blocks, not from local votes (R-02). The epoch
seed walk follows the parent branch to the anchor (R-03). A free attester needs
``pos.ATTESTER_MIN_STAKE`` (50 QSC) and its reward is paid out to the spendable
balance instead of auto-staked (R-04); from ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT``
(1,460) it stays spendable. From block 2,420
(``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT``) that stake check ends, so an
ordinary user with no QSC can register and be drawn again. A liveness penalty
pays a named reporter a capped share of the charge (R-05). A slash charges two
signature checks (R-06).

**Coverage gate (M-06).** CI fails when coverage of ``src/qsc/core`` drops
below the measured floor. Add tests with a consensus change; do not lower the
floor to land one.

**Logs (L-07).** Set ``log_redaction: true`` to mask peer IP addresses, 64-byte
addresses and hashes in log lines, or set ``QSC_LOG_REDACT=1``. A log may
contain: heights, block and transaction hashes, peer IP addresses and ports,
account addresses, amounts, and error text. It must not contain secret keys,
seed phrases, or the body of a signed transaction. Redaction is a last line of
defence; do not log secrets at all.

**Other low findings.** The dead fee check in ``SlashTransaction`` is removed
(L-01). The admin and debug servers already had a concurrency cap (L-02).
State version 4 has an explicit migration step (L-03). The chain-ID height is
committed in the upgrade schedule, so a node that disagrees fails at startup
(L-04). A draft consensus specification is in :doc:`consensus-spec` (L-06).


Known launch blockers
---------------------

The following cannot be completed by repository changes alone:

* Public seed nodes and DNS seed infrastructure.
* Validator key ceremony (ML-DSA-44 / SLH-DSA) and minimum-stake deposits.
* Multi-validator public testnet with fault injection (downtime, equivocation).
* Independent security audit, legal review and treasury approval.
* Finality and fork-choice vector verification on x86-64 and ARM64.
