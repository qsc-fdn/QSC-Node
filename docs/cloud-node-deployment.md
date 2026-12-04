# QSC Cloud Nodes — Requirements & Deployment

Two cloud validators extend the local PoS cluster:

| Node | Provider | Shape | Region | Public P2P | Runtime |
|---|---|---|---|---|---|
| `validator-e` | Google Cloud (GCP) | `e2-micro` | `us-central1-a` | `203.0.113.20:19001` | Docker |
| `validator-f` | Oracle Cloud (OCI) | `VM.Standard.E2.1.Micro` | `ca-montreal-1` (home) | `203.0.113.30:19001` | Podman |

The explorer runs on the Oracle VM and queries `validator-f` locally.

```
                    home (behind NAT)
 ┌─────────────────────────────────────────────┐
 │ validator-a  validator-b  validator-c  d     │
 │  :19001       :19101       :19201     :19301 │
 └───────────────┬─────────────────────────────┘
                 │ node-b dials cloud P2P
      ┌──────────┴───────────┐
      ▼                      ▼
 validator-e (GCP)      validator-f (Oracle)
 203.0.113.20:19001       203.0.113.30:19001
                        └─ qsc-explorer :8080
```

Cloud nodes **never dial in**; a local validator (`node-b`) must list the cloud
public P2P endpoints.

---

## Free-tier requirements

### GCP — `validator-e`

| Item | Free allowance | This deployment |
|---|---|---|
| Machine | 1 non-preemptible `e2-micro`/month in `us-central1`, `us-west1`, `us-east1` | `e2-micro`, `us-central1-a` ✅ |
| Disk | 30 GB-months standard PD | 30 GB `pd-standard` ✅ |
| Egress | 1 GB/month from North America (excl. China/Australia) | ~0.4–0.5 GB/month ✅ |
| **External IPv4** | **Not included** — `$0.005/hr` in use (~US$3.65/mo) | One ephemeral IP ⚠️ |
| Artifact Registry | 0.5 GB/month (per billing account) | kept empty after rollouts ✅ |
| Cloud Build | 2,500 build-minutes/month | a few minutes per build ✅ |
| Cloud Storage | 5 GB free | Cloud Build bucket only ✅ |

Net: the node itself costs **~US$3.65/month** (public IPv4 only). Keep monthly
egress under 1 GB and avoid creating other paid resources to stay below $4.

A project budget alert is configured at **30 HKD (~US$3.85)** with 80%/100%
thresholds. Budgets are **notification-only** — they do not cap spend.

### Oracle — `validator-f`

| Item | Always Free allowance | This deployment |
|---|---|---|
| Compute | up to 2 × `VM.Standard.E2.1.Micro` (AMD), home region | 1 running ✅ |
| Block storage | 200 GB combined boot+block | 47 GB boot ✅ |
| Public IP | one included with the micro VNIC | included ✅ |
| Egress | 10 TB/month | ~1–2 GB/month ✅ |
| Region | must be the tenancy home region | `ca-montreal-1` ✅ |

Caveat: Oracle may reclaim **idle** Always Free instances (95th-percentile CPU
< 20%). A live validator normally stays active enough to avoid this.

On small cloud validators (1 GB), periodic state-history pruning can block the
node’s main thread and make the API unresponsive. Disable it in the node config:

```yaml
state_prune_interval_blocks: 0
prune_state_history_on_load: false
```

---

## Prerequisites

- **GCP**: `gcloud` authenticated to the project, with Compute, Cloud Build and
  Artifact Registry permissions.
  - Project: `your-gcp-project-id`
  - Image: `us-central1-docker.pkg.dev/your-gcp-project-id/qsc/qsc-node:mainnet`
- **Oracle**: SSH access as `opc` to `203.0.113.30`.
  - Key: `$HOME/.ssh/your-oracle-key` (override with `QSC_ORACLE_KEY`)
  - OCI instance: `your-oracle-instance` (`VM.Standard.E2.1.Micro`, `ca-montreal-1`)
- **Container runtimes**: Docker on GCP, Podman on Oracle.
- **Firewall**: TCP `19001` (P2P) from `0.0.0.0/0`; `8080` (explorer) on Oracle.
  The node API stays on `127.0.0.1:19009`.
- **SELinux** on Oracle: bind mounts must use `:Z`.
- Local tooling: `tools/update_nodes.sh`, `tools/qsc_network.py`, `deploy/nodes.yml`.

---

## First-time provisioning

### GCP node

```sh
# e2-micro, 30 GB pd-standard, ephemeral external IP
gcloud compute instances create your-vm-name \
  --project your-gcp-project-id \
  --zone us-central1-a --machine-type e2-micro \
  --boot-disk-size=30GB --boot-disk-type=pd-standard \
  --tags=qsc-node --image-family=debian-12 --image-project=debian-cloud
```

`deploy/gcp/startup.sh` installs Docker and a 2 GB swap file. Open `tcp:19001`
in the VPC firewall for the `qsc-node` tag.

### Oracle node

Create a `VM.Standard.E2.1.Micro` in your **home region**, 50 GB boot volume,
assign a public IPv4, and add your SSH key. Then:

```sh
sudo dnf install -y podman
```

Kubernetes/Container-Optimized images already include Podman; on a plain Oracle
Linux image the install can be slow on a 1 GB micro, so use a preinstalled
runtime image when possible.

---

## Build & deploy the image

The updater builds a linux/amd64 image on Cloud Build (and recreates the `qsc`
Artifact Registry repo if it was pruned):

```sh
tools/update_nodes.sh build
```

### GCP (`docker`)

```sh
sudo docker pull IMAGE
sudo docker rm -f qsc-node
sudo docker run -d --name qsc-node --restart unless-stopped \
  -e QSC_NETWORK=mainnet -e QSC_DIR=/data \
  -e QSC_LOG_JSON=1 -e QSC_METRICS_PORT=0 \
  -v /var/lib/qsc:/data \
  -p 19001:19001 -p 19009:19009 \
  IMAGE
```

### Oracle (`podman` + SELinux)

```sh
gcloud auth print-access-token |
  ssh -i "$QSC_ORACLE_KEY" opc@203.0.113.30 \
    'sudo podman login -u oauth2accesstoken --password-stdin us-central1-docker.pkg.dev'

ssh -i "$QSC_ORACLE_KEY" opc@203.0.113.30 '
  sudo podman pull IMAGE
  sudo podman rm -f qsc-node
  sudo podman run -d --name qsc-node --restart unless-stopped \
    -e QSC_NETWORK=mainnet -e QSC_DIR=/data \
    -e QSC_LOG_JSON=1 -e QSC_METRICS_PORT=0 \
    -v /var/lib/qsc:/data:Z \
    -p 19001:19001 -p 19009:19009 -p 8080:8080 \
    IMAGE'
```

Notes:
- `:Z` is required on Oracle Linux (SELinux); otherwise the entrypoint fails
  with `cannot create /data/config.yml: Permission denied`.
- `/var/lib/qsc` holds config, genesis, keyring, validator key and chain data.
  Preserve it across updates.
- `8080` is published on Oracle for the explorer sidecar (see below).

---

## Peering

Cloud nodes do not initiate connections to the NATed local cluster. Make a local
validator dial them:

```yaml
# ~/.qsc-mainnet-validators/node-b/config.yml
peer_list:
  - 127.0.0.1:19001
  - 127.0.0.1:19201
  - 127.0.0.1:19301
  - 203.0.113.20:19001      # validator-e (GCP)
  - 203.0.113.30:19001  # validator-f (Oracle)
```

Also add the endpoints to `node-b/data/known_peers.json`, then restart node-b
(or the local set):

```sh
tools/qsc_network.py restart
```

`validator-f` may also dial `validator-e` (`203.0.113.20:19001`) as a direct peer.

**If a cloud peer is rejected:** after a cloud-node outage, node-b may log
`did not negotiate PQ P2P` and ban the address. Clear `203.0.113.30` from
`~/.qsc-mainnet-validators/node-b/banned_peers.qrl` (or write `{}`) and restart
node-b.

---

## Explorer (on Oracle `validator-f`)

The node API is bound to `127.0.0.1:19009` **inside** its container, so a
host/bridge-networked explorer cannot reach it. Run the dashboard as a
**network-namespace sidecar** sharing the node container, and expose `8080`
through the node container’s published port:

```sh
# inventory of all validators (a–f) shown on the Peers page
scp deploy/nodes.yml opc@203.0.113.30:/tmp/nodes.yml
ssh -i "$QSC_ORACLE_KEY" opc@203.0.113.30 '
  sudo cp /var/lib/qsc/config.yml /etc/qsc-explorer-config.yml
  sudo chmod 644 /etc/qsc-explorer-config.yml
  sudo mv /tmp/nodes.yml /etc/qsc-nodes.yml
  sudo podman rm -f qsc-explorer
  sudo podman run -d --name qsc-explorer --restart unless-stopped \
    --network container:qsc-node \
    -e PYTHONUNBUFFERED=1 \
    -v /etc/qsc-explorer-config.yml:/config.yml:ro,Z \
    -v /etc/qsc-nodes.yml:/nodes.yml:ro,Z \
    --entrypoint /usr/local/bin/python IMAGE \
    -m qsc.dashboard --rpc-host 127.0.0.1 --rpc-port 19009 \
      --config /config.yml --nodes /nodes.yml \
      --allow-wallet-create \
      --bind 0.0.0.0 --port 8080'
```

Open OCI security-list TCP `8080` and the host firewall:

```sh
sudo firewall-cmd --permanent --add-port=8080/tcp
sudo firewall-cmd --reload
```

URL: `http://203.0.113.30:8080`.

Important:
- `--config` is what puts the dashboard in **PoS mode**; without it the explorer
  falls back to showing PoW panels (Difficulty / Network hash rate).
- `--nodes` lists all validators from `deploy/nodes.yml`. Nodes behind NAT are
  listed with a status but have no live height from the cloud’s view.
- `--nodes` (and the PoS-aware `--config` behavior) requires the current
  dashboard code. Build the image with `tools/update_nodes.sh build` first; the
  currently running container was hot-patched with this code. An older image
  rejects the `--nodes` flag.
- The sidecar shares the node’s network namespace. **If `qsc-node` is recreated,
  recreate `qsc-explorer` afterwards.**
- The transfer signer asset is served at `/assets/qsc_pq.js` and is bundled into
  the image (`dashboard_assets/qsc_pq.js`, included via `package_data`). A fresh
  `tools/update_nodes.sh build` includes it; the currently running container was
  hot-patched.
- The explorer is read-only except for wallet creation and local wallet import;
  it can query accounts, blocks and transactions but never signs or sends.

### Wallet creation (Wallet tab)

With `--allow-wallet-create`, the **Wallet** tab shows a **Create wallet** form:

- Scheme: `ml_dsa_44` (default), `ml_dsa_65`, `ml_dsa_87`, or
  `slh_dsa_sha2_256s`. Legacy `xmss_mt` is no longer offered.
- An optional passphrase encrypts the wallet file.
- The wallet is generated in a temporary directory and streamed back as a
  download (`Content-Disposition: attachment`); the temporary file is then
  deleted. **Nothing is stored on the server.**
- The browser saves it locally (`qsc-wallet-YYYYmmdd-HHMMSS.json`). Back it up
  and keep the passphrase safe.

Security: the wallet (including secret keys) is returned in the HTTP response.
This explorer serves plain HTTP, so the download crosses the network
unencrypted — put it behind **HTTPS** (reverse proxy) before generating real
wallets, and restrict who can reach the explorer.

### Wallet import (Wallet tab)

The Wallet tab also accepts an existing `wallet.json` upload:

- The file is parsed **in the browser**; it is never uploaded to or stored on the
  server.
- Imported addresses are listed locally. Clicking one opens the normal balance
  lookup in a new tab, so only that public address is sent to the server.
- Supported format: `wallet.json` v1 (`{"addresses": [...]}`), which contains
  the public `address`, `hashFunction`, and `signatureType`. Encrypted wallets
  still expose their public addresses; only the secret fields are encrypted.
- The imported list is not persisted — reloading the page clears it; re-import
  the file when needed.

Import is for viewing addresses/balances only; signing for transfers is done
in the browser as described below.

### Transfer (Wallet tab)

Import an **unencrypted ML-DSA** wallet (`ml_dsa_44/65/87`), then use the
Transfer form:

1. Choose the source address from the imported wallet.
2. Enter the recipient Q address, amount (QSC) and optional fee (QSC).
3. **Sign & send**.

Signing happens entirely in the browser using the bundled noble ML-DSA signer
served at `/assets/qsc_pq.js` (`src/qsc/dashboard_assets/qsc_pq.js`); the secret
key never leaves the browser. The explorer server only:

- builds the unsigned transaction through the node’s `TransferCoins` RPC
  (nonce, balance check, base fee),
- returns the signable hash,
- validates and pushes the signed transaction (`PushTransaction`).

Only public data (public key, addresses, amounts, signature) is sent to the
server.

Limitations:
- ML-DSA wallets only. SLH-DSA uses a SPHINCS+ variant that the FIPS 205
  browser signer does not match.
- Encrypted wallets cannot be signed in-browser yet; use an unencrypted wallet
  for transfers.
- The source account must have funds (the server reports “Not enough funds”).
- The server constructs the unsigned tx, so trust the explorer host for the
  transaction contents; the secret key itself stays client-side.
- Amounts are entered in QSC (`1 QSC = 1e9` shor). A zero fee is accepted; a
  non-zero network base fee is applied if configured.

---

## Updates

```sh
tools/update_nodes.sh status                  # local + cloud health
tools/update_nodes.sh update                  # build + roll out everything
tools/update_nodes.sh update --no-build       # reuse the current image
tools/update_nodes.sh update --target cloud   # e + f only
tools/update_nodes.sh update --target oracle  # f only
tools/update_nodes.sh update --keep-image     # keep the AR image (for --no-build)
tools/update_nodes.sh restart-local           # local a–d only
```

The updater:
- rebuilds/pushes the amd64 image (recreating the `qsc` repo if needed);
- pulls before recreating containers, preserving `/var/lib/qsc`;
- keeps the local dialer’s `peer_list` pointed at the cloud endpoints;
- restarts locals and prints status;
- prunes the image from Artifact Registry after a successful rollout to keep
  storage at $0 (unless `--keep-image`).

Caveats:
- A cloud restart can pause **one block height** if that node is the elected
  proposer. Keep restarts brief and avoid all-node restarts at once.
- The updater **recreates `qsc-explorer` automatically** for Oracle targets,
  using `--allow-wallet-create` and no wallet mount (wallets are downloaded, not
  stored). `--no-build` requires an image that already contains the current
  dashboard and signer asset.
- Image pulls are ~557 MB; pulling to Oracle is GCP egress — keep updates
  infrequent to stay within free egress.

---

## Verification

```sh
# local heights / finality / peers
tools/qsc_network.py status

# Node state inside a cloud container
sudo podman exec qsc-node python3.12 -c "
import grpc
from qsc.generated import qsc_pb2, qsc_pb2_grpc as g
s=g.PublicAPIStub(grpc.insecure_channel('127.0.0.1:19009'))
i=s.GetNodeState(qsc_pb2.GetNodeStateReq(),timeout=5).info
print(i.block_height, i.finalized_height, i.num_connections)"

# Explorer
curl -fsS http://203.0.113.30:8080/ | grep -o 'PoS (validator)'
curl -fsS http://203.0.113.30:8080/peers
```

A healthy network shows a rising height with `finalized` tracking it.

---

## Cost controls

- GCP: the only recurring charge is the **external IPv4 (~US$3.65/mo)**. Compute,
  30 GB disk and (under 1 GB) egress are free. Keep the `qsc` registry empty
  after rollouts and avoid extra VMs/buckets/IPs.
- Oracle: Always Free (2 micros, 200 GB, 10 TB egress).
- Budget: 30 HKD (~US$3.85) at 80%/100% — notification only.
- If a truly $0 QSC footprint is required, move `validator-e` off GCP (Oracle
  Always Free or locally) and delete `your-vm-name`; a public IPv4 on GCP cannot be
  free.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Explorer shows all `-` / `RPC unavailable` | API is loopback-only inside the node container. Run the explorer with `--network container:qsc-node`, not host/bridge networking. |
| `cannot create /data/config.yml: Permission denied` | SELinux on Oracle. Mount `/var/lib/qsc:/data:Z`. |
| Node hangs after a hard restart, huge disk I/O | State DB needs recovery/corruption. Stop the container, move `/var/lib/qsc/data` aside (keep config/keys/genesis), start and resync from a peer. |
| `Banned 203.0.113.30` / `did not negotiate PQ P2P` | Cloud node was down during handshake. Clear `node-b/banned_peers.qrl` and restart node-b. |
| Explorer shows Difficulty / Network hash rate | Dashboard launched without `--config`; it defaults to “unknown” consensus. Pass `--config /config.yml`. |
| Explorer lists only 1–2 peers | The explorer reflects `validator-f`’s peers only. Cloud nodes see peers that connect to them; use `deploy/nodes.yml` to list the full validator set, or query the local hub `node-b`. |

---

## Reference (current deployment)

| Item | Value |
|---|---|
| GCP project | `your-gcp-project-id` |
| GCP VM / zone | `your-vm-name` / `us-central1-a` |
| GCP P2P | `203.0.113.20:19001` |
| Oracle host | `203.0.113.30` (`opc`) |
| Oracle instance | `your-oracle-instance` |
| Oracle shape / region | `VM.Standard.E2.1.Micro` / `ca-montreal-1` |
| Oracle P2P | `203.0.113.30:19001` |
| Explorer | `http://203.0.113.30:8080` |
| Image | `us-central1-docker.pkg.dev/your-gcp-project-id/qsc/qsc-node:mainnet` |
| Node data dir | `/var/lib/qsc` (mounted as `/data`) |
| Node API | `127.0.0.1:19009` (loopback) |
| Node P2P port | `19001` |
| Updater | `tools/update_nodes.sh` |
| Node inventory | `deploy/nodes.yml` |
