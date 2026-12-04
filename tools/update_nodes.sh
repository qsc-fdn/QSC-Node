#!/usr/bin/env bash
# One-command build + rollout for the QSC node fleet (local validators + cloud).
#
# Encodes the lessons from manual updates so they don't have to be repeated:
#   * build linux/amd64 on Cloud Build (Apple Silicon cross-build is slow/fragile)
#   * pull before recreate (docker/podman won't refresh a cached :tag)
#   * preserve /var/lib/qsc (config, keys, genesis, chain data) across updates
#   * Oracle runs podman on SELinux -> bind mount with :Z; Artifact Registry login
#     uses a short-lived access token (Oracle has no gcloud)
#   * cloud nodes never dial in; a local validator (<DIALER>) must list their P2P
#     endpoints. That is applied idempotently here.
#
# Usage:
#   tools/update_nodes.sh status
#   tools/update_nodes.sh build
#   tools/update_nodes.sh update
#   tools/update_nodes.sh update --no-build --target cloud
#   tools/update_nodes.sh update --target oracle
#   tools/update_nodes.sh update --keep-image      # don't prune the registry image
#   tools/update_nodes.sh restart-local
#
# After a successful rollout the image is pruned from Artifact Registry so
# free-tier storage stays at $0. Use --keep-image to retain it.
#
# Everything is overridable via the environment (see usage).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${QSC_GCP_PROJECT:-your-gcp-project-id}"
ZONE="${QSC_GCP_ZONE:-us-central1-a}"
GCP_VM="${QSC_GCP_VM:-your-vm-name}"
GCP_VM_IP="${QSC_GCP_VM_IP:-203.0.113.20}"
IMAGE="${QSC_IMAGE:-us-central1-docker.pkg.dev/$PROJECT/qsc/qsc-node:mainnet}"
ORACLE_HOST="${QSC_ORACLE_HOST:-203.0.113.30}"
ORACLE_USER="${QSC_ORACLE_USER:-opc}"
ORACLE_KEY="${QSC_ORACLE_KEY:-$HOME/.ssh/your-oracle-key}"
NET_DIR="${QSC_NET_DIR:-$HOME/.qsc-mainnet-validators}"
DIALER="${QSC_DIALER:-node-b}"
PY="${QSC_NET_PYTHON:-$HOME/.qsc-longtest/venv/bin/python}"
NODES_FILE="${QSC_NODES_FILE:-$REPO/deploy/nodes.yml}"

# Cloud P2P endpoints added to the local dialer's peer_list.
CLOUD_ENDPOINTS=("$GCP_VM_IP:19001" "$ORACLE_HOST:19001")

RUN_ENV=(-e QSC_NETWORK=mainnet -e QSC_DIR=/data -e QSC_LOG_JSON=1 -e QSC_METRICS_PORT=0)

log() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

usage() { awk 'NR>1 && /^set -euo/{exit} NR>1{sub(/^# ?/,""); print}' "${BASH_SOURCE[0]}"; }

gcp_ssh() { gcloud compute ssh "$GCP_VM" --zone "$ZONE" --quiet --command "$1"; }
oracle_ssh() { ssh -i "$ORACLE_KEY" -o BatchMode=yes -o ConnectTimeout=10 "$ORACLE_USER@$ORACLE_HOST" "$1"; }

build_image() {
  log "build+push $IMAGE (Cloud Build, amd64)"
  # The image is pruned after rollout, and the repo is removed when decommissioning;
  # recreate the Artifact Registry repo if it is missing.
  gcloud artifacts repositories describe qsc --location=us-central1 --project "$PROJECT" >/dev/null 2>&1 || \
    gcloud artifacts repositories create qsc --repository-format=docker --location=us-central1 \
      --project "$PROJECT" --description="QSC node images" >/dev/null
  gcloud builds submit --project "$PROJECT" --tag "$IMAGE" --timeout=40m "$REPO"
}

prune_image() {
  [ "$do_prune" = 1 ] || { log "keeping registry image (--keep-image)"; return 0; }
  local digest
  digest=$(gcloud artifacts docker images describe "$IMAGE" \
             --format='value(image_summary.digest)' --project "$PROJECT" 2>/dev/null || true)
  if [ -n "$digest" ]; then
    repo="${IMAGE%:*}"
    gcloud artifacts docker images delete "$repo@$digest" --delete-tags --quiet \
      --project "$PROJECT" >/dev/null 2>&1 || true
    log "pruned $IMAGE ($digest) - free-tier storage stays \$0"
  fi
}

update_gcp() {
  log "update GCP node e ($GCP_VM)"
  # The VM's service account has no registry reader role; authenticate docker
  # with the caller's short-lived token, same as the Oracle/podman path.
  gcloud auth print-access-token | \
    gcloud compute ssh "$GCP_VM" --zone "$ZONE" --quiet \
      --command "sudo docker login -u oauth2accesstoken --password-stdin us-central1-docker.pkg.dev" >/dev/null
  gcp_ssh "set -e
sudo docker pull $IMAGE >/dev/null
sudo docker rm -f qsc-node >/dev/null 2>&1 || true
# Bans are persisted across restarts; a stale one keeps the dialer out for ban_minutes.
sudo sh -c 'printf \"{}\n\" > /var/lib/qsc/banned_peers.qrl' || true
sudo docker run -d --name qsc-node --restart unless-stopped ${RUN_ENV[*]} \
  -v /var/lib/qsc:/data -p 19001:19001 -p 19009:19009 $IMAGE >/dev/null
sleep 5
sudo docker ps --format '{{.Image}} {{.Status}}'"
}

update_oracle() {
  log "update Oracle node f ($ORACLE_HOST)"
  [ -r "$ORACLE_KEY" ] || die "Oracle SSH key not found: $ORACLE_KEY (set QSC_ORACLE_KEY)"
  gcloud auth print-access-token | oracle_ssh \
    "sudo -n podman login -u oauth2accesstoken --password-stdin us-central1-docker.pkg.dev" >/dev/null
  oracle_ssh "set -e
sudo -n podman pull $IMAGE >/dev/null
sudo -n podman rm -f qsc-explorer >/dev/null 2>&1 || true
sudo -n podman rm -f qsc-node >/dev/null 2>&1 || true
sudo -n sh -c 'printf \"{}\n\" > /var/lib/qsc/banned_peers.qrl' || true
# 8080 is published here because the explorer shares this container's network
# namespace (the node's gRPC only listens on 127.0.0.1 inside it).
sudo -n podman run -d --name qsc-node --restart unless-stopped ${RUN_ENV[*]} \
  -v /var/lib/qsc:/data:Z -p 19001:19001 -p 19009:19009 -p 8080:8080 $IMAGE >/dev/null
sleep 5
sudo -n podman ps --format '{{.Image}} {{.Status}}'"
}

update_explorer() {
  [ -f "$NODES_FILE" ] || { log "no node inventory ($NODES_FILE); skipping explorer"; return 0; }
  log "update Oracle explorer"
  scp -i "$ORACLE_KEY" -o BatchMode=yes "$NODES_FILE" \
    "$ORACLE_USER@$ORACLE_HOST:/tmp/qsc-nodes.yml" >/dev/null
  scp -i "$ORACLE_KEY" -o BatchMode=yes "$REPO/tools/qsc_explorer_reconcile.sh" \
    "$ORACLE_USER@$ORACLE_HOST:/tmp/qsc-explorer-reconcile" >/dev/null
  oracle_ssh "set -e
sudo -n install -m 755 /tmp/qsc-explorer-reconcile /usr/local/bin/qsc-explorer-reconcile
printf '%s\n' '* * * * * root /usr/local/bin/qsc-explorer-reconcile' | sudo -n tee /etc/cron.d/qsc-explorer-reconcile >/dev/null
sudo -n chmod 644 /etc/cron.d/qsc-explorer-reconcile
sudo -n systemctl enable --now crond >/dev/null 2>&1 || true
sudo -n cp /var/lib/qsc/config.yml /etc/qsc-explorer-config.yml
sudo -n chmod 644 /etc/qsc-explorer-config.yml
sudo -n mv /tmp/qsc-nodes.yml /etc/qsc-nodes.yml
sudo -n podman rm -f qsc-explorer >/dev/null 2>&1 || true
# The explorer must share the node's netns (gRPC is loopback-only there), so a
# node restart that recreates the namespace strands it; qsc_explorer_reconcile.sh
# (installed into cron below) restarts the explorer when that happens.
# k8s-file keeps stdout so a dashboard crash leaves a traceback.
sudo -n podman run -d --name qsc-explorer --restart unless-stopped \
  --network container:qsc-node --log-driver k8s-file \
  -e PYTHONUNBUFFERED=1 \
  -e QSC_NODES_PUSH_TOKEN="${QSC_NODES_PUSH_TOKEN:-}" \
  -v /etc/qsc-explorer-config.yml:/config.yml:ro,Z \
  -v /etc/qsc-nodes.yml:/nodes.yml:ro,Z \
  --entrypoint /usr/local/bin/python $IMAGE \
  -m qsc.dashboard --rpc-host 127.0.0.1 --rpc-port 19009 \
    --config /config.yml --nodes /nodes.yml --allow-wallet-create \
    --bind 0.0.0.0 --port 8080 >/dev/null
sleep 4
sudo -n podman ps --format '{{.Names}} {{.Status}}' | grep qsc-explorer || true"
}

ensure_cloud_peers() {
  log "ensure $DIALER dials cloud endpoints"
  "$PY" - "$NET_DIR/$DIALER" "${CLOUD_ENDPOINTS[@]}" <<'PY'
import json, os, sys
node_dir, endpoints = sys.argv[1], sys.argv[2:]
cfg = os.path.join(node_dir, 'config.yml')
cache = os.path.join(node_dir, 'data', 'known_peers.json')
text = open(cfg).read()
missing = [e for e in endpoints if e not in text]
if missing:
    out, inserted = [], False
    for line in text.splitlines(True):
        out.append(line)
        if not inserted and line.strip() == 'peer_list:':
            out.extend('- %s\n' % e for e in missing)
            inserted = True
    if not inserted:
        raise SystemExit('peer_list not found in %s' % cfg)
    open(cfg, 'w').write(''.join(out))
    print('  added to', cfg, missing)
else:
    print('  peer_list already current')
try:
    peers = json.load(open(cache))
except Exception:
    peers = []
for e in endpoints:
    if e not in peers:
        peers.append(e)
json.dump(peers, open(cache, 'w'))
PY
}

restart_local() {
  log "restart local validators"
  "$PY" "$REPO/tools/qsc_network.py" restart
}

show_status() {
  log "local validators"
  "$PY" "$REPO/tools/qsc_network.py" status || true
  log "cloud nodes"
  gcp_ssh "sudo docker ps --format '  e {{.Image}} {{.Status}}'; sudo docker logs --tail 60 qsc-node 2>&1 | grep -a 'Finalized block' | tail -1 || true" || true
  oracle_ssh "sudo -n podman ps --format '  f {{.Image}} {{.Status}}'; sudo -n grep -a 'Finalized block' /var/lib/qsc/qsc.log | tail -1 || true" || true
  log "cloud explorer"
  curl -s --max-time 10 -o /dev/null -w '  http://%{remote_ip}:8080/ -> %{http_code}\n' \
    "http://$ORACLE_HOST:8080/" || log "  explorer not answering on $ORACLE_HOST:8080"
}

cmd="${1:-help}"; shift || true
target="all"; do_build=1; do_prune=1
while [ $# -gt 0 ]; do
  case "$1" in
    --no-build) do_build=0 ;;
    --keep-image) do_prune=0 ;;
    --target) shift; target="${1:-}" ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

case "$cmd" in
  status) show_status ;;
  build) build_image ;;
  restart-local) restart_local; show_status ;;
  update)
    case "$target" in
      all)    [ "$do_build" = 1 ] && build_image; update_gcp; update_oracle; update_explorer; ensure_cloud_peers; restart_local; prune_image ;;
      cloud)  [ "$do_build" = 1 ] && build_image; update_gcp; update_oracle; update_explorer; prune_image ;;
      gcp)    [ "$do_build" = 1 ] && build_image; update_gcp; prune_image ;;
      oracle) [ "$do_build" = 1 ] && build_image; update_oracle; update_explorer; prune_image ;;
      local)  restart_local ;;
      *) die "invalid --target: $target" ;;
    esac
    show_status ;;
  help|-h|--help) usage ;;
  *) usage; die "unknown command: $cmd" ;;
esac
