#!/usr/bin/env python3
"""One-command lifecycle for the local QSC PoS validator cluster.

Replaces the manual dance (PYTHONPATH=..., nohup, kill -9, flaky SIGTERM) with:

    python tools/qsc_network.py up       # start all validators, wait for finality
    python tools/qsc_network.py down     # stop all validators
    python tools/qsc_network.py status   # heights / finalized / peers
    python tools/qsc_network.py watch    # keep them running (the offline rule)

QSC finality needs 4 of the 6 registered validators, and none of the local
four may be replaced by the two cloud nodes, so the operating rule for this
machine is to keep its validators running rather than to tolerate their
absence: ``watch`` restarts a validator whose process died, whose API stopped
answering or that fell behind the cluster, clears local peer bans, and warns
when finality itself stops advancing.

Node layout is discovered automatically:
  * <base>/node-<a|b|c|d>       preferred
  * <base>/attester-1          free attester node (votes, cannot propose)
  * ~/.qsc                     fallback for validator-a
Override the base with QSC_NET_DIR (default ~/.qsc-mainnet-validators).
Override the interpreter with QSC_NET_PYTHON.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'src'))
BASE = os.path.expanduser(os.environ.get('QSC_NET_DIR', '~/.qsc-mainnet-validators'))
NAMES = ('a', 'b', 'c', 'd', 'attester-1')
PORTS = {'a': 19009, 'b': 19109, 'c': 19209, 'd': 19309, 'attester-1': 19109}
# Start order: the hub/cloud dialer (b) joins once the others are listening.
START_ORDER = ('a', 'c', 'd', 'b', 'attester-1')
# Gap between starts. All four validators share 127.0.0.1, so a peer that is not
# listening yet fails the PQ handshake and its IP (i.e. every local peer) is
# banned for ban_minutes -- starting them at the same instant kills the mesh.
START_STAGGER_SECONDS = 10
BANNED_PEERS_FILE = 'banned_peers.qsc'
WATCHDOG_LOG = 'watchdog.log'
# ``down``/``up`` own the cluster while they run: the pause marker stops the
# watchdog from fighting an intentional shutdown or a maintenance restart.
PAUSE_FILE = 'watchdog.paused'
# A validator further behind the cluster tip than this is not catching up by
# gossip and is treated as unhealthy (blocks are ~5s apart here).
HEALTH_LAG_BLOCKS = 25
# Restart storms hide the real fault: give up after a few tries per window and
# leave a loud log line instead of flapping the validator set.
RESTART_WINDOW_SECONDS = 600
MAX_RESTARTS_PER_WINDOW = 3
# Finality needs 4 of 6 votes; if the finalized height is stuck this long the
# local set is short or the cloud peers are unreachable, which is worth
# saying out loud in the log.
FINALITY_STALL_SECONDS = 600


def python_bin():
    for cand in (os.environ.get('QSC_NET_PYTHON'),
                 os.path.expanduser('~/.qsc-longtest/venv/bin/python'),
                 sys.executable):
        if cand and os.path.exists(cand):
            return cand
    raise SystemExit('no python interpreter found')


def node_dir_name(name):
    return name if name == 'attester-1' else 'node-' + name


def node_dirs():
    dirs = {}
    for name in NAMES:
        cand = os.path.join(BASE, node_dir_name(name))
        if os.path.isdir(cand):
            dirs[name] = cand
    fallback = os.path.expanduser('~/.qsc')
    if 'a' not in dirs and os.path.isdir(fallback):
        dirs['a'] = fallback
    if not dirs:
        raise SystemExit('no node dirs found under %s (set QSC_NET_DIR)' % BASE)
    return dirs


def pid_path(d):
    return os.path.join(d, 'node.pid')


def log_path(d):
    return os.path.join(d, 'network.log')


def read_pid(d):
    try:
        return int(open(pid_path(d)).read().strip())
    except (OSError, ValueError):
        return None


def alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def stop(name, d, quiet=False):
    pid = read_pid(d)
    if alive(pid):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, sig)
            except OSError:
                pass
            for _ in range(50):
                if not alive(pid):
                    break
                time.sleep(0.2)
            if not alive(pid):
                break
    # Also kill a straggler started with this exact qscdir, e.g. an old manual
    # `nohup ...` with a stale/absent pid file. The $ anchor keeps node-a's
    # path from matching the node-b/c/d paths that share its prefix.
    # `--` keeps pkill from parsing the pattern's leading `--qscdir` as an option
    # (without it pkill exits with 'unrecognized option' and nothing is killed).
    subprocess.run(['pkill', '-9', '-f', '--', '--qscdir %s$' % re.escape(d)],
                   capture_output=True)
    try:
        os.remove(pid_path(d))
    except OSError:
        pass
    if not quiet:
        print('%s stopped' % name)


def start(name, d):
    stop(name, d, quiet=True)
    env = dict(os.environ)
    env['PYTHONPATH'] = os.path.join(REPO, 'src') + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['PYTHONUNBUFFERED'] = '1'
    cmd = [python_bin(), '-m', 'qsc.main', '--network-type', 'mainnet', '--qscdir', d]
    log = open(log_path(d), 'ab')
    proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    log.close()
    open(pid_path(d), 'w').write(str(proc.pid) + '\n')
    time.sleep(1)
    if proc.poll() is not None:
        tail = open(log_path(d)).read()[-2000:]
        raise SystemExit('%s exited during startup\n%s' % (name, tail))
    return proc.pid


def clear_bans(d):
    """Drop persisted IP bans; 127.0.0.1 bans every local peer at once."""
    path = os.path.join(d, BANNED_PEERS_FILE)
    try:
        text = open(path).read().strip()
    except OSError:
        return
    if text not in ('', '{}'):
        open(path, 'w').write('{}\n')
        print('%s bans cleared (%s)' % (os.path.basename(d), text))


def paused():
    return os.path.exists(os.path.join(BASE, PAUSE_FILE))


def set_paused(flag):
    path = os.path.join(BASE, PAUSE_FILE)
    try:
        if flag:
            open(path, 'w').write(time.strftime('%Y-%m-%dT%H:%M:%S') + '\n')
        elif os.path.exists(path):
            os.remove(path)
    except OSError as exc:
        print('cannot %s %s: %s' % ('pause' if flag else 'resume', path, exc))


def bans_pending(d):
    try:
        text = open(os.path.join(d, BANNED_PEERS_FILE)).read().strip()
    except OSError:
        return False
    return text not in ('', '{}')


def watchdog_log(message):
    line = '%s %s' % (time.strftime('%Y-%m-%dT%H:%M:%S'), message)
    print(line)
    try:
        with open(os.path.join(BASE, WATCHDOG_LOG), 'a') as handle:
            handle.write(line + '\n')
    except OSError:
        pass


def node_state(port):
    try:
        import grpc
        from qsc.generated import qsc_pb2, qsc_pb2_grpc
        stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('127.0.0.1:%d' % port))
        i = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=3).info
        return i.block_height, i.finalized_height, i.num_connections
    except Exception:
        return None


def wait_finalizing(dirs, timeout=150):
    deadline = time.time() + timeout
    while time.time() < deadline:
        states = {n: node_state(PORTS[n]) for n in dirs}
        heights = [s[0] for s in states.values() if s]
        if heights and all(s and s[1] > 0 for s in states.values()) and max(heights) > 0:
            return states
        time.sleep(5)
    return {n: node_state(PORTS[n]) for n in dirs}


def check_once(dirs, restarts, dry_run=False, last_heights=None):
    """One health pass over the local validators; returns the cluster tip.

    A validator is restarted when its process is gone, when its public API
    stops answering, or when it falls HEALTH_LAG_BLOCKS behind the best local
    height and stops advancing. A node that is still catching up is left alone:
    restarting a syncing node throws away its download progress. Bans are
    cleared before any restart so the restarted node is not immediately
    re-banned by its own peers.
    """
    if paused():
        return 0
    states = {name: node_state(PORTS[name]) for name in dirs}
    heights = [state[0] for state in states.values() if state]
    tip = max(heights) if heights else 0
    now = time.time()
    for name, d in dirs.items():
        state = states[name]
        pid = read_pid(d)
        problems = []
        previous = last_heights.get(name) if last_heights is not None else None
        advancing = previous is None or (state is not None and state[0] > previous)
        if last_heights is not None and state is not None:
            last_heights[name] = state[0]
        if not alive(pid):
            problems.append('process not running')
        elif state is None:
            problems.append('api %d not answering' % PORTS[name])
        elif tip and tip - state[0] > HEALTH_LAG_BLOCKS and not advancing:
            problems.append('behind the cluster (%d vs %d)' % (state[0], tip))
        if bans_pending(d):
            if dry_run:
                watchdog_log('%s: would clear persisted peer bans' % name)
            else:
                clear_bans(d)
                watchdog_log('%s: cleared persisted peer bans' % name)
        if not problems:
            restarts.pop(name, None)
            continue
        recent = [stamp for stamp in restarts.get(name, []) if now - stamp < RESTART_WINDOW_SECONDS]
        restarts[name] = recent
        if len(recent) >= MAX_RESTARTS_PER_WINDOW:
            watchdog_log('%s: %s, but %d restarts in %ds already; not restarting '
                         '-- inspect %s' % (name, ', '.join(problems), len(recent),
                                            RESTART_WINDOW_SECONDS, log_path(d)))
            continue
        if dry_run:
            watchdog_log('%s: would restart (%s)' % (name, ', '.join(problems)))
            continue
        watchdog_log('%s: restarting (%s)' % (name, ', '.join(problems)))
        clear_bans(d)
        try:
            start(name, d)
        except SystemExit as exc:
            watchdog_log('%s: restart failed: %s' % (name, exc))
            continue
        restarts[name] = recent + [now]
    return tip


def watch(dirs, interval=15, once=False, dry_run=False):
    restarts = {}
    last_heights = {}
    last_finalized = None
    last_progress = time.time()
    watchdog_log('watching %s (interval %ds%s)' % (
        ', '.join(sorted(dirs)), interval, ', dry run' if dry_run else ''))
    while True:
        tip = check_once(dirs, restarts, dry_run=dry_run,
                         last_heights=last_heights)
        finalized = 0
        for name in dirs:
            state = node_state(PORTS[name])
            if state:
                finalized = max(finalized, state[1])
        if finalized != last_finalized:
            last_finalized = finalized
            last_progress = time.time()
        elif time.time() - last_progress >= FINALITY_STALL_SECONDS:
            watchdog_log('finality has not advanced past %d for %ds: a voting '
                         'validator or a cloud peer is down, or its votes are '
                         'being ignored' % (finalized, time.time() - last_progress))
            last_progress = time.time()
        if once:
            return tip
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description='Local QSC PoS cluster lifecycle.')
    parser.add_argument('command', choices=('up', 'down', 'restart', 'status', 'watch'))
    parser.add_argument('--interval', type=int, default=15,
                        help='seconds between watch passes (default 15)')
    parser.add_argument('--once', action='store_true',
                        help='watch: run a single health pass and exit')
    parser.add_argument('--dry-run', action='store_true',
                        help='watch: report what would be restarted, change nothing')
    args = parser.parse_args()
    dirs = node_dirs()

    if args.command == 'watch':
        if paused() and not args.dry_run:
            watchdog_log('paused by %s: leaving the cluster alone (run "up" to resume)'
                         % PAUSE_FILE)
            return
        try:
            watch(dirs, interval=max(5, args.interval), once=args.once,
                  dry_run=args.dry_run)
        except KeyboardInterrupt:
            watchdog_log('watch stopped')
        return

    if args.command in ('down', 'restart'):
        set_paused(True)
        for name, d in dirs.items():
            stop(name, d)

    if args.command in ('up', 'restart'):
        # Hold the watchdog off until the staggered start has settled, then
        # hand the cluster back to it.
        set_paused(True)
        ordered = [n for n in START_ORDER if n in dirs] + [n for n in dirs if n not in START_ORDER]
        for index, name in enumerate(ordered):
            d = dirs[name]
            clear_bans(d)
            pid = start(name, d)
            print('%s started pid=%d api=%d dir=%s' % (name, pid, PORTS[name], d))
            if index + 1 < len(ordered):
                time.sleep(START_STAGGER_SECONDS)
        print('waiting for finality ...')
        states = wait_finalizing(dirs)
        set_paused(False)
        for name in dirs:
            s = states.get(name)
            if s:
                print('  %s height=%d finalized=%d peers=%d' % (name, s[0], s[1], s[2]))
            else:
                print('  %s not responding' % name)
        if not all(states.get(n) and states[n][1] > 0 for n in dirs):
            print('WARNING: finality not reached yet; check %s' % log_path(next(iter(dirs.values()))))
    elif args.command == 'status':
        for name, d in dirs.items():
            s = node_state(PORTS[name])
            if s:
                print('%s height=%d finalized=%d peers=%d' % (name, s[0], s[1], s[2]))
            else:
                print('%s not responding (api %d)' % (name, PORTS[name]))


if __name__ == '__main__':
    main()
