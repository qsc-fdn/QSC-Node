# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Cross-platform Docker Compose lifecycle helper for a QSC node."""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def repo_root() -> Path:
    root = Path(os.environ.get('QSC_ROOT', Path.cwd())).resolve()
    if (root / 'docker-compose.yml').exists():
        return root
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / 'docker-compose.yml').exists():
        return candidate
    raise SystemExit('cannot find docker-compose.yml; run from the repository or set QSC_ROOT')


def compose(root, *args, capture=False):
    try:
        return subprocess.run(['docker', 'compose', *args], cwd=root,
                              check=not capture, text=True,
                              capture_output=capture)
    except FileNotFoundError:
        raise SystemExit('docker is not installed or not on PATH')


def ensure_env(root):
    env = root / '.env'
    if not env.exists():
        shutil.copyfile(root / '.env.example', env)
        print('created .env from .env.example')
    return env


def container_status(root):
    result = subprocess.run(
        ['docker', 'inspect', '-f',
         '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}',
         'qsc-node'], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ''


def wait_healthy(root, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = container_status(root)
        if status in ('healthy', 'running'):
            print('qsc-node is %s' % status)
            return
        if status in ('unhealthy', 'exited', 'dead'):
            compose(root, 'logs', '--tail=100', 'qsc-node')
            raise SystemExit('qsc-node is %s' % status)
        time.sleep(2)
    compose(root, 'logs', '--tail=100', 'qsc-node')
    raise SystemExit('timed out waiting for qsc-node')


def status(root):
    compose(root, 'ps')
    current = container_status(root)
    if current:
        print('health: %s' % current)
    print('p2p:        localhost:19001')
    print('public API: localhost:19009')
    print('metrics:    localhost:9101')


def set_testnet(root):
    env = ensure_env(root)
    lines = env.read_text().splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if line.startswith('QSC_NETWORK='):
            lines[index] = 'QSC_NETWORK=testnet'
            replaced = True
    if not replaced:
        lines.append('QSC_NETWORK=testnet')
    env.write_text('\n'.join(lines) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='qsc-deploy',
                                     description='Build, start and inspect the QSC Docker node.')
    parser.add_argument('command', nargs='?', default='up',
                        choices=('up', 'start', 'stop', 'down', 'restart', 'reset',
                                 'status', 'logs', 'build', 'config', 'testnet', 'help'))
    args = parser.parse_args(argv)
    root = repo_root()

    if args.command == 'help':
        parser.print_help()
        return
    if args.command in ('up', 'start'):
        ensure_env(root)
        running = compose(root, 'ps', '-q', 'qsc-node', capture=True).stdout.strip()
        compose(root, 'up', '-d', *( [] if running else ['--build'] ))
        wait_healthy(root)
        status(root)
    elif args.command == 'stop':
        compose(root, 'stop')
    elif args.command == 'down':
        compose(root, 'down')
    elif args.command == 'restart':
        compose(root, 'restart')
        wait_healthy(root)
        status(root)
    elif args.command == 'reset':
        compose(root, 'down', '-v')
        print('containers and qsc-data volume removed')
    elif args.command == 'status':
        status(root)
    elif args.command == 'logs':
        compose(root, 'logs', '-f', '--tail=200')
    elif args.command == 'build':
        compose(root, 'build')
    elif args.command == 'config':
        compose(root, 'config')
    elif args.command == 'testnet':
        set_testnet(root)
        return main(['up'])


if __name__ == '__main__':
    main()
