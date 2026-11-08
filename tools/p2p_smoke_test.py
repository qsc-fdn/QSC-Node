# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Run two local QSC nodes and verify the P2P transport behaviour.

Usage:
    PYTHONPATH=src python tools/p2p_smoke_test.py
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode fallback
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode required
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode pin
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODES = ('secure', 'fallback', 'required', 'pin')


def _free_port(used):
    while True:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        finally:
            sock.close()
        if port not in used:
            used.add(port)
            return port


def _ports(count):
    used = set()
    return [_free_port(used) for _ in range(count)]


def _write_config(path, values):
    with open(path, 'w') as config_file:
        for key, value in values.items():
            if isinstance(value, list):
                config_file.write('%s:\n' % key)
                for item in value:
                    config_file.write('  - "%s"\n' % item)
            elif isinstance(value, dict):
                config_file.write('%s:\n' % key)
                for sub_key, sub_value in value.items():
                    config_file.write('  "%s": "%s"\n' % (sub_key, sub_value))
            elif isinstance(value, bool):
                config_file.write('%s: %s\n' % (key, 'true' if value else 'false'))
            else:
                config_file.write('%s: %s\n' % (key, value))


def _read(path):
    try:
        with open(path) as log_file:
            return log_file.read()
    except OSError:
        return ''


def _secure_traffic_ok(text):
    return ('PQ P2P handshake complete' in text and
            'version:' in text and
            'P2P frame authentication failed' not in text)


def _wait_for(processes, log_paths, predicates, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for process in processes:
            if process.poll() is not None:
                detail = '\n'.join('--- %s ---\n%s' % (path, _read(path))
                                   for path in log_paths)
                raise RuntimeError('node exited early (rc=%s)\n%s' %
                                   (process.returncode, detail))
        if all(predicate(None) for predicate in predicates):
            return
        time.sleep(0.2)
    detail = '\n'.join('--- %s ---\n%s' % (path, _read(path)) for path in log_paths)
    raise TimeoutError('timed out waiting for P2P condition\n%s' % detail)


def run(mode, timeout, keep):
    ports = _ports(10)
    a_p2p, b_p2p, a_api, b_api, a_mining, b_mining, a_admin, b_admin, a_debug, b_debug = ports
    base = tempfile.mkdtemp(prefix='qsc-p2p-smoke-')
    dir_a = os.path.join(base, 'a')
    dir_b = os.path.join(base, 'b')
    os.makedirs(dir_a)
    os.makedirs(dir_b)
    log_a = os.path.join(dir_a, 'node.log')
    log_b = os.path.join(dir_b, 'node.log')

    a_enabled = True
    b_enabled = mode not in ('fallback', 'required')
    a_required = mode == 'required'
    pins = {'127.0.0.1': '00' * 1793} if mode == 'pin' else {}

    _write_config(os.path.join(dir_a, 'config.yml'), {
        'p2p_local_port': a_p2p,
        'p2p_public_port': a_p2p,
        'public_api_port': a_api,
        'mining_api_port': a_mining,
        'admin_api_port': a_admin,
        'debug_api_port': a_debug,
        'peer_list': ['127.0.0.1:%d' % b_p2p],
        'p2p_pq_enabled': a_enabled,
        'p2p_pq_required': a_required,
        'p2p_pq_handshake_timeout': 1.0,
        'p2p_pq_pins': pins,
    })
    _write_config(os.path.join(dir_b, 'config.yml'), {
        'p2p_local_port': b_p2p,
        'p2p_public_port': b_p2p,
        'public_api_port': b_api,
        'mining_api_port': b_mining,
        'admin_api_port': b_admin,
        'debug_api_port': b_debug,
        'peer_list': ['127.0.0.1:%d' % a_p2p],
        'p2p_pq_enabled': b_enabled,
        'p2p_pq_required': False,
        'p2p_pq_handshake_timeout': 1.0,
    })

    env = os.environ.copy()
    env['PYTHONPATH'] = os.path.join(REPO_ROOT, 'src') + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    processes = []
    files = []
    try:
        for directory, log_path in ((dir_a, log_a), (dir_b, log_b)):
            log_file = open(log_path, 'w')
            files.append(log_file)
            processes.append(subprocess.Popen(
                [sys.executable, '-m', 'qsc.main', '--network-type', 'mainnet',
                 '--qrldir', directory],
                cwd=REPO_ROOT, env=env, stdout=log_file, stderr=subprocess.STDOUT))

        logs = {}
        def current_logs(_):
            logs['a'] = _read(log_a)
            logs['b'] = _read(log_b)
            return logs

        if mode == 'secure':
            predicates = [
                lambda _: _secure_traffic_ok(current_logs(None)['a']),
                lambda _: _secure_traffic_ok(current_logs(None)['b']),
            ]
        elif mode == 'fallback':
            predicates = [
                lambda _: 'using plaintext fallback' in current_logs(None)['a'],
            ]
        elif mode == 'required':
            predicates = [
                lambda _: 'did not negotiate PQ P2P' in current_logs(None)['a'],
            ]
        else:
            predicates = [
                lambda _: 'does not match configured pin' in current_logs(None)['a'],
            ]

        _wait_for(processes, [log_a, log_b], predicates, timeout)
        if mode == 'secure':
            for name, text in current_logs(None).items():
                if 'P2P frame authentication failed' in text:
                    raise RuntimeError('encrypted frame authentication failed on node %s\n%s' %
                                       (name, text))
        print('P2P smoke test passed: %s' % mode)
        print('  node A: p2p=%d api=%d' % (a_p2p, a_api))
        print('  node B: p2p=%d api=%d' % (b_p2p, b_api))
        if mode == 'secure':
            print('  handshake: Falcon-1024 + ML-KEM-1024')
        elif mode == 'fallback':
            print('  secure peer rejected by PQ-disabled peer, plaintext fallback used')
        elif mode == 'required':
            print('  required mode refused the PQ-disabled peer')
        else:
            print('  pinned-key mismatch rejected')
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        for log_file in files:
            log_file.close()
        if keep:
            print('kept logs: %s' % base)
        else:
            shutil.rmtree(base, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description='QSC two-node P2P smoke test.')
    parser.add_argument('--mode', choices=MODES, default='secure')
    parser.add_argument('--timeout', type=float, default=60.0)
    parser.add_argument('--keep', action='store_true', help='keep temporary node directories')
    args = parser.parse_args()
    run(args.mode, args.timeout, args.keep)


if __name__ == '__main__':
    main()
