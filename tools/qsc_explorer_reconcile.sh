#!/usr/bin/env bash
# Keep the Oracle explorer attached to the node's *current* network namespace.
#
# The explorer shares the node's netns because the node's gRPC only listens on
# 127.0.0.1:19009 inside its container. A node restart that recreates the
# namespace strands the explorer in the old one: its 8080 listener keeps running,
# but the host port publish now points into the new namespace, so the explorer
# answers nobody and its health check fails (gRPC refused in the stale netns).
#
# Run from cron on the node host every minute. Restarts the explorer when the
# namespaces diverge or when nothing listens on 8080 in the node's namespace,
# throttled so a start-up failure cannot loop.
#
# Cron runs with PATH=/usr/bin:/bin, so everything is called by absolute path or
# by reading /proc: relying on `ss` (in /usr/sbin) made this script restart the
# explorer on every single run.
set -u

PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
export PATH

STAMP=/run/qsc-explorer-reconcile.stamp
LOG=/var/log/qsc-explorer-reconcile.log
PODMAN=/usr/bin/podman
PORT_HEX=1F90  # 8080

log() {
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG" 2>/dev/null || true
}

# Is anything LISTENing on 8080 inside the namespace of pid $1 (read from /proc,
# so this works without ss/iproute in the container image)?
listening_8080() {
  local pid=$1
  awk -v port=":$PORT_HEX" 'NR > 1 && $4 == "0A" && index($2, port) { found = 1 }
                            END { exit found ? 0 : 1 }' "/proc/$pid/net/tcp" 2>/dev/null
}

now=$(date +%s)
last=$(cat "$STAMP" 2>/dev/null || echo 0)
[ $((now - last)) -ge 180 ] || exit 0

node_pid=$("$PODMAN" inspect -f '{{.State.Pid}}' qsc-node 2>/dev/null || true)
explorer_pid=$("$PODMAN" inspect -f '{{.State.Pid}}' qsc-explorer 2>/dev/null || true)
[ -n "$node_pid" ] && [ -n "$explorer_pid" ] || exit 0
[ "$node_pid" -gt 0 ] && [ "$explorer_pid" -gt 0 ] || exit 0

reason=''
node_ns=$(readlink "/proc/$node_pid/ns/net" 2>/dev/null || true)
explorer_ns=$(readlink "/proc/$explorer_pid/ns/net" 2>/dev/null || true)
if [ -z "$node_ns" ] || [ "$node_ns" != "$explorer_ns" ]; then
  reason="namespace mismatch (node $node_ns, explorer $explorer_ns)"
elif ! listening_8080 "$node_pid"; then
  reason='nothing listening on 8080 in the node namespace'
fi
[ -n "$reason" ] || exit 0

echo "$now" >"$STAMP"
log "restarting qsc-explorer: $reason"
"$PODMAN" restart qsc-explorer >/dev/null 2>&1 || log 'podman restart failed'
