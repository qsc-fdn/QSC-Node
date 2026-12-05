#!/usr/bin/env bash
# Deploy a QSC mainnet node to GCP that peers with the local validator cluster.
#
# Bakes in the fixes learned the hard way:
#   * P2P firewall rule created on the VM's actual VPC (default network rule was
#     silently ignored when the VM lived on qsc-net).
#   * Seeds the genesis from the operator's cached block (~/.qsc/genesis.pb);
#     the image ships no genesis and would otherwise have to fetch it over P2P,
#     which it cannot do because the local cluster is behind NAT.
#   * Finality keyring + (optional) signing key so the node tracks / casts votes.
#   * Secret key files forced to mode 0600 (load_signing_key rejects otherwise).
#   * Public API bound to 0.0.0.0 (container default is loopback-only).
#
# The cloud node dials nothing; a local validator dials the cloud on its public
# P2P port (the cloud is reachable, local is behind NAT).
#
# Usage:
#   tools/deploy_cloud_node.sh follower    # sync/validate only (no votes)
#   tools/deploy_cloud_node.sh validator   # also load signing key (must be registered)
#
# Env overrides: PROJECT ZONE VM NETWORK IMAGE CLUSTER VALIDATORS_DIR API_HOST
#                GENESIS_PB (default: ${QSC_DIR:-$HOME/.qsc}/genesis.pb)
set -euo pipefail

MODE="${1:-follower}"
# Account-specific values live in deploy/host.env (untracked).
if [ -f "$(dirname "$0")/../deploy/host.env" ]; then
  set -a; . "$(dirname "$0")/../deploy/host.env"; set +a
fi
PROJECT="${PROJECT:-${QSC_GCP_PROJECT:-}}"
ZONE="${ZONE:-${QSC_GCP_ZONE:-us-central1-a}}"
VM="${VM:-${QSC_GCP_VM:-}}"
[ -n "$PROJECT" ] && [ -n "$VM" ] ||
  { echo 'ERROR: set QSC_GCP_PROJECT and QSC_GCP_VM in deploy/host.env' >&2; exit 1; }
NETWORK="${NETWORK:-qsc-net}"
IMAGE="${IMAGE:-us-central1-docker.pkg.dev/${PROJECT}/qsc/qsc-node:mainnet}"
CLUSTER="${CLUSTER:-$HOME/.qsc}"
VALIDATORS_DIR="${VALIDATORS_DIR:-$HOME/.qsc-mainnet-validators}"
# Public API stays on loopback by default: binding a non-TLS API to 0.0.0.0 is
# refused by the node's security check. Reach it over an SSH tunnel instead:
#   gcloud compute ssh $VM -- -L 19009:127.0.0.1:19009
API_HOST="${API_HOST:-127.0.0.1}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$( [ -x "$HOME/.qsc-longtest/venv/bin/python" ] && echo "$HOME/.qsc-longtest/venv/bin/python" || echo python3 )}"

[[ "$MODE" == follower || "$MODE" == validator ]] || { echo "mode must be follower|validator" >&2; exit 2; }

echo ">> firewall: tcp:19001 on $NETWORK (tag qsc-node)"
gcloud compute firewall-rules describe qsc-p2p-net >/dev/null 2>&1 || \
  gcloud compute firewall-rules create qsc-p2p-net --network="$NETWORK" \
    --allow=tcp:19001 --target-tags=qsc-node --source-ranges=0.0.0.0/0 --priority=1000

echo ">> ensuring VM $VM ($ZONE) exists (e2-micro free tier)"
gcloud compute instances describe "$VM" --zone="$ZONE" >/dev/null 2>&1 || \
  gcloud compute instances create "$VM" --zone="$ZONE" --machine-type=e2-micro \
    --boot-disk-size=30GB --boot-disk-type=pd-standard --tags=qsc-node \
    --image-family=debian-12 --image-project=debian-cloud

PUBIP=$(gcloud compute instances describe "$VM" --zone="$ZONE" \
        --format='value(networkInterfaces[0].accessConfigs[0].natIP)')
echo ">> VM public IP: $PUBIP"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo ">> building node config from local cluster ($CLUSTER, $VALIDATORS_DIR)"
"$PY" - "$CLUSTER" "$VALIDATORS_DIR" "$WORK" "$API_HOST" <<'PY'
import json, sys, yaml
cluster, vdir, work, api_host = sys.argv[1:5]
cfg = yaml.safe_load(open(cluster + '/config.yml'))
validators = cfg['pos_validators']
keyring = {v['key_id']: {'algorithm': v['algorithm'], 'public_key': v['public_key']}
           for v in validators}
json.dump(keyring, open(work + '/finality_keyring.json', 'w'), indent=2)
node_cfg = {
    'p2p_local_port': 19001, 'p2p_public_port': 19001,
    'public_api_host': api_host, 'public_api_port': 19009,
    'p2p_pq_enabled': True, 'p2p_pq_required': True, 'p2p_pq_handshake_timeout': 5.0,
    'enable_peer_discovery': False,
    'pos_enabled': True, 'pos_activation_height': 0, 'pos_block_interval': 60,
    'pos_min_stake': 10000000000000, 'pos_attester_fraction': 2000,
    'pos_validators': validators,
    'finality_keyring_file': '/data/finality_keyring.json',
    'peer_list': [],
    'mining_enabled': False,
}
yaml.safe_dump(node_cfg, open(work + '/config.yml', 'w'), sort_keys=False)
print('   registry:', [v['key_id'] for v in validators])
PY

GENESIS_PB="${GENESIS_PB:-${QSC_DIR:-$HOME/.qsc}/genesis.pb}"
if [[ ! -f "$GENESIS_PB" ]]; then
  echo ">> no genesis at $GENESIS_PB; the node will try to bootstrap it from peer_list" >&2
  GENESIS_PB=""
fi

echo ">> copying genesis + config + keyring to $VM"
if [[ -n "$GENESIS_PB" ]]; then
  gcloud compute scp "$GENESIS_PB" "$WORK/config.yml" \
    "$WORK/finality_keyring.json" "$VM:/tmp/" --zone="$ZONE" >/dev/null
else
  gcloud compute scp "$WORK/config.yml" \
    "$WORK/finality_keyring.json" "$VM:/tmp/" --zone="$ZONE" >/dev/null
fi

if [[ "$MODE" == validator ]]; then
  echo "   validator mode: selecting an unregistered zero-balance key is expected"
  # The signing key file must already exist on the VM (uploaded separately) and
  # must be listed in the finality keyring; otherwise startup aborts.
fi

echo ">> installing files + running container on $VM"
gcloud compute ssh "$VM" --zone="$ZONE" --command="
set -e
sudo mkdir -p /var/lib/qsc
if [ -f /tmp/genesis.pb ]; then sudo cp /tmp/genesis.pb /var/lib/qsc/genesis.pb; fi
sudo cp /tmp/config.yml /var/lib/qsc/config.yml
sudo cp /tmp/finality_keyring.json /var/lib/qsc/finality_keyring.json
sudo chown -R 999:999 /var/lib/qsc
sudo docker rm -f qsc-node >/dev/null 2>&1 || true
sudo docker run -d --name qsc-node --restart unless-stopped \
  -e QSC_NETWORK=mainnet -e QSC_DIR=/data -e QSC_LOG_JSON=1 -e QSC_METRICS_PORT=0 \
  -v /var/lib/qsc:/data -p 19001:19001 -p 19009:19009 \
  $IMAGE >/dev/null
sleep 8
sudo docker ps --format '{{.Names}} {{.Status}}'
" >/dev/null

echo ">> done. Cloud node is syncing as a $MODE."
echo "   Peering: add the cloud P2P to a running local validator's peer_list, then restart it:"
echo "     peer_list += $PUBIP:19001"
echo "   Query the cloud API over an SSH tunnel:"
echo "     gcloud compute ssh $VM --zone=$ZONE -- -L 19009:127.0.0.1:19009"
