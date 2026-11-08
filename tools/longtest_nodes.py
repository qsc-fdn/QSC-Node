#!/usr/bin/env python3
"""Manage a two-node local QSC testnet for long-running validation."""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.expanduser(os.environ.get('QSC_LONGTEST_DIR', '~/.qsc-longtest'))
NET_CONFIG = os.path.join(REPO, 'src', 'qsc', 'network', 'testnet', 'config.yml')
MINERS = {'a'}

NODES = {
    'a': {'p2p': 20001, 'api': 20009, 'mining_api': 20007, 'admin': 20008,
          'debug': 20006, 'grpc_proxy': 20090, 'wallet_daemon': 20091,
          'wallet_api': 20010, 'peer': 'b', 'mining': True},
    'b': {'p2p': 20101, 'api': 20109, 'mining_api': 20107, 'admin': 20108,
          'debug': 20106, 'grpc_proxy': 20190, 'wallet_daemon': 20191,
          'wallet_api': 20110, 'peer': 'a', 'mining': False},
}


def node_dir(name):
    return os.path.join(BASE, 'node-' + name)


def pid_path(name):
    return os.path.join(node_dir(name), 'node.pid')


def log_path(name):
    return os.path.join(node_dir(name), 'node.log')


def python_path():
    candidates = [os.environ.get('QSC_LONGTEST_PYTHON'),
                  os.path.join(BASE, 'venv', 'bin', 'python'),
                  '/tmp/qsc-run-env/bin/python',
                  sys.executable]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    raise RuntimeError('no usable Python interpreter found')


def mining_address(name='a'):
    path = os.path.join(BASE, 'mining_address-%s.txt' % name)
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    keys_path = os.path.expanduser('~/.qsc/genesis_keys.json')
    with open(keys_path) as f:
        founders = json.load(f)['founders']
    index = 0 if name == 'a' else 1
    address = founders[index]['qaddress']
    with open(path, 'w') as f:
        f.write(address + '\n')
    return address


def write_config(name):
    cfg = NODES[name]
    directory = node_dir(name)
    os.makedirs(directory, exist_ok=True)
    config_path = os.path.join(directory, 'config.yml')
    if os.path.exists(config_path):
        with open(config_path) as f:
            data = yaml.safe_load(f) or {}
    else:
        with open(NET_CONFIG) as f:
            data = yaml.safe_load(f) or {}
    data.update({
        'p2p_local_port': cfg['p2p'],
        'p2p_public_port': cfg['p2p'],
        'public_api_port': cfg['api'],
        'public_api_server': '127.0.0.1:%d' % cfg['api'],
        'mining_api_port': cfg['mining_api'],
        'admin_api_port': cfg['admin'],
        'debug_api_port': cfg['debug'],
        'grpc_proxy_port': cfg['grpc_proxy'],
        'wallet_daemon_port': cfg['wallet_daemon'],
        'wallet_api_port': cfg['wallet_api'],
        'peer_list': ['127.0.0.1:%d' % NODES[cfg['peer']]['p2p']],
        'p2p_pq_enabled': True,
        'p2p_pq_required': True,
        'p2p_pq_handshake_timeout': 5.0,
    })
    with open(config_path, 'w') as f:
        yaml.safe_dump(data, f, sort_keys=False)


def read_pid(name):
    try:
        with open(pid_path(name)) as f:
            return int(f.read().strip())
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


def stop(name, quiet=False):
    pid = read_pid(name)
    if alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 15
        while time.time() < deadline and alive(pid):
            time.sleep(0.2)
        if alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        os.remove(pid_path(name))
    except OSError:
        pass
    if not quiet:
        print('%s stopped' % name)


def start(name):
    stop(name, quiet=True)
    write_config(name)
    env = os.environ.copy()
    env['PYTHONPATH'] = os.path.join(REPO, 'src') + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['PYTHONUNBUFFERED'] = '1'
    cmd = [python_path(), '-m', 'qsc.main', '--network-type', 'testnet',
           '--qrldir', node_dir(name)]
    if name in MINERS:
        cmd += ['--miningAddress', mining_address(name), '--mining_thread_count', '2']
    log = open(log_path(name), 'ab')
    process = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=log,
                               stderr=subprocess.STDOUT, start_new_session=True)
    log.close()
    with open(pid_path(name), 'w') as f:
        f.write(str(process.pid) + '\n')
    time.sleep(1)
    if process.poll() is not None:
        with open(log_path(name)) as f:
            detail = f.read()[-3000:]
        raise RuntimeError('%s exited during startup\n%s' % (name, detail))
    return process.pid


def status():
    try:
        import grpc
        from qsc.generated import qsc_pb2, qsc_pb2_grpc
    except Exception as exc:
        grpc = None
        print('gRPC status unavailable: %s' % exc)
    for name, cfg in NODES.items():
        pid = read_pid(name)
        if not alive(pid):
            print('%s: stopped  p2p=%d api=%d log=%s' %
                  (name, cfg['p2p'], cfg['api'], log_path(name)))
            continue
        detail = ''
        if grpc is not None:
            try:
                stub = qsc_pb2_grpc.PublicAPIStub(
                    grpc.insecure_channel('127.0.0.1:%d' % cfg['api']))
                info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=2).info
                detail = ' height=%d finalized=%d state=%s connections=%d uptime=%ds' % (
                    info.block_height, info.finalized_height,
                    qsc_pb2.NodeInfo.State.Name(info.state),
                    info.num_connections, info.uptime)
            except Exception as exc:
                detail = ' rpc_error=%s' % exc
        print('%s: pid=%d%s p2p=%d api=%d log=%s' %
              (name, pid, detail, cfg['p2p'], cfg['api'], log_path(name)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('start', 'stop', 'restart', 'status'))
    parser.add_argument('--miners', default=os.environ.get('QSC_LONGTEST_MINERS', 'a'),
                        help='comma-separated mining nodes, e.g. a,b')
    args = parser.parse_args()
    global MINERS
    MINERS = {name.strip() for name in args.miners.split(',') if name.strip()}
    unknown = MINERS - set(NODES)
    if unknown:
        raise SystemExit('unknown miner(s): %s' % ', '.join(sorted(unknown)))
    os.makedirs(BASE, exist_ok=True)
    if args.command in ('start', 'restart'):
        if args.command == 'restart':
            for name in NODES:
                stop(name)
        for name in ('a', 'b'):
            pid = start(name)
            print('%s started pid=%d p2p=%d api=%d log=%s' %
                  (name, pid, NODES[name]['p2p'], NODES[name]['api'], log_path(name)))
        print('base=%s' % BASE)
    elif args.command == 'stop':
        for name in NODES:
            stop(name)
    else:
        status()


if __name__ == '__main__':
    main()
