#!/usr/bin/env bash
#
# Provision a QSC mainnet full node on Compute Engine.
#
#   tools/gcloud_node.sh --dry-run     # print every gcloud call, change nothing
#   tools/gcloud_node.sh               # create/refresh the VM and start the node
#
# The node is a plain full node: it syncs the mainnet chain, serves the public
# API on loopback (127.0.0.1:19009) and listens for P2P on TCP 19001. It is not
# a validator; validator status needs a staked, registered key and is opt-in.
#
# Local nodes reach it by adding "<public-ip>:19001" to their peer_list. The
# cloud node never dials in to the locals, so home NAT is not a problem.
set -euo pipefail

# Account-specific values live in deploy/host.env (untracked).
if [ -f "$(dirname "${BASH_SOURCE[0]}")/../deploy/host.env" ]; then
  set -a; . "$(dirname "${BASH_SOURCE[0]}")/../deploy/host.env"; set +a
fi
PROJECT="${QSC_GCP_PROJECT:-}"
[ -n "$PROJECT" ] || { echo 'ERROR: set QSC_GCP_PROJECT in deploy/host.env' >&2; exit 1; }
ZONE="${QSC_GCP_ZONE:-us-central1-a}"
INSTANCE="${QSC_GCP_INSTANCE:-qsc-node}"
MACHINE="${QSC_GCP_MACHINE:-e2-small}"
DISK_GB="${QSC_GCP_DISK_GB:-20}"
NETWORK_TAG="qsc-node"
P2P_PORT=19001

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 64 ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
say() { printf '\n==> %s\n' "$*"; }
run() { if (( DRY_RUN )); then printf '+ %s\n' "$*"; else "$@"; fi; }

say "preflight: gcloud, auth, billing"
if (( DRY_RUN )); then
  run gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)'
else
  gcloud auth list --filter=status:ACTIVE --format='value(account)' | grep -q . || {
    echo "no active gcloud account; run: gcloud auth login" >&2
    exit 2
  }
  billing="$(gcloud billing projects describe "$PROJECT" \
               --format='value(billingEnabled)' 2>/dev/null || echo False)"
  if [[ "$billing" != "True" ]]; then
    cat >&2 <<EOF
Billing is not enabled on $PROJECT, so Compute Engine rejects every call with
"This API method requires billing to be enabled".

Reopen or create a billing account for the Google account that owns the
project, then link it:

  https://console.cloud.google.com/billing/enable?project=$PROJECT

Rerun this script afterwards; it is idempotent.
EOF
    exit 2
  fi
fi

OPERATOR_IP="$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)"
[[ -n "$OPERATOR_IP" ]] || OPERATOR_IP="0.0.0.0/0"
say "operator IP for SSH allowlist: $OPERATOR_IP"

say "firewall: $P2P_PORT from anywhere, 22 from the operator"
if [[ "$(gcloud compute firewall-rules describe qsc-p2p --project "$PROJECT" \
          --format='value(name)' 2>/dev/null || true)" != "qsc-p2p" ]]; then
  run gcloud compute firewall-rules create qsc-p2p --project "$PROJECT" \
    --direction=INGRESS --action=ALLOW --rules="tcp:$P2P_PORT" \
    --source-ranges=0.0.0.0/0 --target-tags="$NETWORK_TAG" \
    --description="QSC peer-to-peer traffic"
fi
# Named distinctly from the older qsc-ssh rule, which lives on the qsc-net
# network and therefore does not apply to this instance.
if [[ "$(gcloud compute firewall-rules describe qsc-node-ssh --project "$PROJECT" \
          --format='value(name)' 2>/dev/null || true)" != "qsc-node-ssh" ]]; then
  run gcloud compute firewall-rules create qsc-node-ssh --project "$PROJECT" \
    --direction=INGRESS --action=ALLOW --rules=tcp:22 \
    --source-ranges="$OPERATOR_IP/32" --target-tags="$NETWORK_TAG" \
    --description="QSC operator SSH"
fi

say "instance: $INSTANCE ($MACHINE, debian-12, $ZONE)"
instance_status="$(gcloud compute instances describe "$INSTANCE" --project "$PROJECT" \
  --zone "$ZONE" --format='value(status)' 2>/dev/null || true)"
if [[ -z "$instance_status" ]]; then
  startup="$(mktemp)"
  cat > "$startup" <<'EOF'
#!/bin/bash
set -eux
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3-venv python3-dev build-essential cmake ninja-build swig \
  libleveldb-dev libssl-dev pkg-config curl rsync
EOF
  run gcloud compute instances create "$INSTANCE" --project "$PROJECT" \
    --zone "$ZONE" --machine-type "$MACHINE" \
    --image-family=debian-12 --image-project=debian-cloud \
    --boot-disk-size="${DISK_GB}GB" --tags="$NETWORK_TAG" \
    --metadata-from-file startup-script="$startup"
  rm -f "$startup"
elif [[ "$instance_status" != "RUNNING" ]]; then
  run gcloud compute instances start "$INSTANCE" --project "$PROJECT" --zone "$ZONE"
fi

if (( DRY_RUN )); then
  say "dry run: stopping before touching the VM"
  exit 0
fi

say "waiting for SSH on the VM"
for attempt in $(seq 1 20); do
  if gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet \
       --command true >/dev/null 2>&1; then
    break
  fi
  [[ "$attempt" == 20 ]] && { echo "SSH did not come up" >&2; exit 3; }
  sleep 10
done

say "uploading the node source"
tar -C "$REPO_ROOT" -czf - src tools requirements.txt \
  | gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet \
      --command 'sudo mkdir -p /opt/qsc && sudo tar -xzf - -C /opt/qsc && sudo chown -R "$(id -un)": /opt/qsc'

say "installing dependencies and configuring the node"
gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet \
  --command 'bash -s' <<'REMOTE'
set -eux
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-dev \
  build-essential cmake ninja-build swig libleveldb-dev libssl-dev pkg-config
cd /opt/qsc
python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt

sudo mkdir -p /var/lib/qsc
sudo chown "$(id -un)": /var/lib/qsc
chmod 700 /var/lib/qsc
cat > /var/lib/qsc/config.yml <<'CFG'
p2p_local_port: 19001
p2p_public_port: 19001
public_api_port: 19009
public_api_server: 127.0.0.1:19009
admin_api_port: 19008
mining_api_port: 19007
debug_api_port: 19006
grpc_proxy_port: 19090
wallet_daemon_port: 19091
wallet_api_port: 19010
peer_list: []
p2p_pq_enabled: true
p2p_pq_required: true
enable_peer_discovery: false
pos_enabled: true
pos_activation_height: 0
pos_block_interval: 60
mining_enabled: false
CFG

sudo tee /etc/systemd/system/qsc-node.service >/dev/null <<'UNIT'
[Unit]
Description=QSC mainnet node
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/opt/qsc
Environment=PYTHONPATH=/opt/qsc/src
ExecStart=/opt/qsc/venv/bin/python -m qsc.main --network-type mainnet --qrldir /var/lib/qsc
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable qsc-node
sudo systemctl restart qsc-node
REMOTE

say "checking the node (first start syncs from genesis)"
sleep 30
gcloud compute ssh "$INSTANCE" --project "$PROJECT" --zone "$ZONE" --quiet \
  --command 'cd /opt/qsc && { PYTHONPATH=src ./venv/bin/python - <<PY
import grpc
from qsc.generated import qsc_pb2, qsc_pb2_grpc
stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel("127.0.0.1:19009"))
info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=10).info
print("height", info.block_height, "state", qsc_pb2.NodeInfo.State.Name(info.state))
PY
} || sudo journalctl -u qsc-node -n 40 --no-pager'

IP="$(gcloud compute instances describe "$INSTANCE" --project "$PROJECT" \
       --zone "$ZONE" --format='value(networkInterfaces[0].accessConfigs[0].natIP)')"
cat <<EOF

Cloud node is running at $IP.

Wire the local nodes to it (add to each local config.yml peer_list):
    - $IP:19001

Then restart them, e.g.:
    kill <pid>  # one per local node, then start it again

Node logs:  gcloud compute ssh $INSTANCE --zone $ZONE --command 'sudo journalctl -fu qsc-node'
Stop it:    gcloud compute instances stop $INSTANCE --zone $ZONE
Remove it:  gcloud compute instances delete $INSTANCE --zone $ZONE --quiet
            gcloud compute firewall-rules delete qsc-p2p qsc-ssh --quiet
EOF
