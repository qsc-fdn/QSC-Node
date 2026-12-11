"""Run one QSC node in the role you name: validator, attester or follower.

    qsc-run-node --role validator
    qsc-run-node --role attester
    qsc-run-node --role follower

The command makes the node home, writes the key (when the role signs),
writes ``config.yml``, then starts the node. Run it again on the same home and
it reuses the key and the config. ``--name`` fixes the name; without it the
first free ``<role>-<n>`` is used, so names never collide.

Roles
  validator  bonded proposer: signs blocks and finality votes, mines. The
             address needs ``pos.REGISTRATION_BOND`` of spendable balance
             before ``--register`` moves it into staked balance.
  attester   free key: signs finality votes only. No bond, no balance, no
             block. The reward fills its pending pool until the bond.
  follower   no key at all: follows the chain and serves the public API.

The base directory comes from ``QSC_NET_DIR`` (default
``~/.qsc-mainnet-validators``). Ports are the first free pair from 19501 (p2p)
and port + 8 (API). A new node stays out of the mesh until its P2P identity
fingerprint is added to ``p2p_pq_trusted_identities`` on the peers.
"""
import argparse
import json
import os
import socket
import subprocess
import sys

import yaml

from qsc.core import pos
from qsc.core.p2p.pq_handshake import identity_fingerprint, load_or_create_identity
from qsc.crypto import slhdsa
from qsc.crypto.address import address_to_string
from qsc.crypto.misc import address_from_pk

ROLES = ('validator', 'attester', 'follower')
SIGNING_ROLES = ('validator', 'attester')
KEYRING_NAME = 'finality_keyring.3validators.json'
SHOR = 10 ** 9
# The directory that holds the package. A child process starts in the node home,
# so it needs this on PYTHONPATH when the package is not installed.
PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def base_dir():
    return os.path.expanduser(os.environ.get('QSC_NET_DIR', '~/.qsc-mainnet-validators'))


def qsc(amount):
    """Format shor as QSC without float rounding."""
    amount = int(amount)
    return '%d.%09d QSC' % (amount // SHOR, amount % SHOR)


def port_free(port):
    sock = socket.socket()
    try:
        sock.bind(('127.0.0.1', port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def next_name(base, role):
    """First free name for this role: <role>-1, <role>-2, ..."""
    index = 1
    while True:
        name = '%s-%d' % (role, index)
        if not os.path.exists(os.path.join(base, name)):
            return name
        index += 1


def used_ports(base):
    """Ports already written into a node config under the base directory."""
    ports = set()
    if not os.path.isdir(base):
        return ports
    for entry in os.listdir(base):
        path = os.path.join(base, entry, 'config.yml')
        if not os.path.isfile(path):
            continue
        try:
            with open(path) as config_file:
                data = yaml.safe_load(config_file) or {}
        except (OSError, yaml.YAMLError):
            continue
        for field in ('p2p_local_port', 'p2p_public_port', 'public_api_port'):
            if isinstance(data.get(field), int):
                ports.add(data[field])
    return ports


def free_ports(start=19501, taken=None):
    taken = taken or set()
    port = start
    while port + 8 < 65000:
        if (port not in taken and port + 8 not in taken
                and port_free(port) and port_free(port + 8)):
            return port, port + 8
        port += 100
    raise SystemExit('no free port pair above %d' % start)


def write_key(path, key_id, algorithm):
    """Write a key file with mode 0600 and return its KeyPair."""
    key = slhdsa.KeyPair.generate(algorithm)
    data = {'key_id': key_id, 'algorithm': algorithm,
            'public_key': key.pk.hex(), 'secret_key': key.sk.hex()}
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, 'w') as out:
        json.dump(data, out, indent=2)
        out.write('\n')
    return key


def node_config(role, name, key_path, keyring, peers, p2p_port, api_port, address):
    """Build config.yml for one role, in the order the docs read it."""
    config = {
        'p2p_local_port': p2p_port,
        'p2p_public_port': p2p_port,
        'peer_list': list(peers),
        'enable_peer_discovery': False,
        'public_api_enabled': True,
        'public_api_server': '127.0.0.1:%d' % api_port,
        'public_api_port': api_port,
        'admin_api_enabled': False,
        'mining_api_enabled': False,
        'debug_api_enabled': False,
        'p2p_pq_enabled': True,
        'p2p_pq_required': True,
        'p2p_pq_handshake_timeout': 5.0,
        'pos_enabled': True,
        'pos_block_interval': 60,
        'mining_enabled': role == 'validator',
    }
    if role == 'validator':
        config['pos_proposer_id'] = name
        config['pos_proposer_key'] = key_path
        config['mining_address'] = address
    if role in SIGNING_ROLES:
        config['finality_key_file'] = key_path
        if keyring:
            config['finality_keyring_file'] = keyring
    config['state_prune_interval_blocks'] = 100
    config['prune_state_history_on_load'] = True
    return config


def child_env():
    """Environment for a child node, which keeps the package importable."""
    env = dict(os.environ)
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = PACKAGE_PARENT + (os.pathsep + existing if existing else '')
    return env


def register(key_path, role, host, port):
    """Sign and push the registration through a running node."""
    command = [sys.executable, '-m', 'qsc.cli', '--host', host,
               '--port_pub', str(port), 'tx_register_validator',
               '--proposer-key', key_path]
    if role == 'attester':
        command.append('--attester')
    out = subprocess.run(command, capture_output=True, text=True, env=child_env())
    print(out.stdout.strip() or out.stderr.strip())
    return out.returncode == 0 and 'SUBMITTED' in (out.stdout + out.stderr)


def start(home):
    """Start the node detached, so it outlives this shell."""
    log = open(os.path.join(home, 'qsc.log'), 'ab', buffering=0)
    proc = subprocess.Popen(
        [sys.executable, '-m', 'qsc.main', '--qscdir', home], cwd=home,
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        env=child_env())
    with open(os.path.join(home, 'node.pid'), 'w') as pid_file:
        pid_file.write('%d\n' % proc.pid)
    return proc.pid


def run(args):
    base = base_dir()
    role = args.role
    auto_name = not args.name
    name = args.name or next_name(base, role)
    home = os.path.abspath(os.path.expanduser(args.home or os.path.join(base, name)))
    os.makedirs(home, exist_ok=True)

    key_path = os.path.join(home, name + '.json')
    address = ''
    if role in SIGNING_ROLES:
        if os.path.exists(key_path):
            with open(key_path) as key_file:
                public_key = bytes.fromhex(json.load(key_file)['public_key'])
            address = address_to_string(address_from_pk(public_key))
            print('key      %s (reused)' % key_path)
            print('warning  one key file, one host: two nodes with this key sign at')
            print('         the same height and the chain burns the stake for it')
        else:
            key = write_key(key_path, name, args.algorithm)
            address = key.qaddress
            print('key      %s (key_id %s)' % (key_path, name))
        print('address  %s' % address)

    keyring = os.path.expanduser(args.keyring or os.path.join(base, KEYRING_NAME))
    if not os.path.exists(keyring):
        keyring = ''

    p2p_port, api_port = args.p2p_port, args.api_port
    if p2p_port is None or api_port is None:
        auto_p2p, auto_api = free_ports(taken=used_ports(base))
        p2p_port = p2p_port or auto_p2p
        api_port = api_port or auto_api

    config = node_config(role, name, key_path, keyring, args.peer,
                         p2p_port, api_port, address)
    config_path = os.path.join(home, 'config.yml')
    if os.path.exists(config_path):
        if not args.force:
            raise SystemExit('%s exists; this node is set up. Use --force to rewrite '
                             'it, or another --name' % config_path)
        with open(config_path) as config_file:
            first_line = config_file.readline()
        if first_line.startswith('# Written by qsc-run-node: role '):
            old_role = first_line.split(' role ', 1)[1].split(',', 1)[0].strip()
            if old_role != role:
                raise SystemExit('%s is a %s home; --name %s is taken. Pick another '
                                 'name for a %s' % (home, old_role, name, role))
    with open(config_path, 'w') as out:
        out.write('# Written by qsc-run-node: role %s, key_id %s\n' % (role, name))
        yaml.safe_dump(config, out, sort_keys=False, default_flow_style=False)

    identity_path = os.path.join(home, 'p2p_identity.json')
    fingerprint = identity_fingerprint(load_or_create_identity(identity_path)['public_key'])

    print('role     %s' % role)
    print('name     %s%s' % (name, ' (auto)' if auto_name else ''))
    print('home     %s' % home)
    print('config   %s' % config_path)
    print('ports    p2p %d, api %d' % (p2p_port, api_port))
    print('identity %s' % fingerprint)
    print('trust    add that line under p2p_pq_trusted_identities on every peer,')
    print('         or the peers drop this node at the handshake')

    if role in SIGNING_ROLES:
        print('keyring  %s' % (keyring or '(none found; the registry decides the vote)'))
        if role == 'validator':
            print('fund     %s with at least %s before --register'
                  % (address, qsc(pos.REGISTRATION_BOND)))
        if args.register:
            ok = register(key_path, role, args.api_host, args.api_port_target)
            print('register %s' % ('accepted' if ok else 'FAILED'))
        else:
            print('register %s -m qsc.cli --host %s --port_pub %d '
                  'tx_register_validator --proposer-key %s%s'
                  % (sys.executable, args.api_host, args.api_port_target,
                     key_path, ' --attester' if role == 'attester' else ''))

    if args.start:
        pid = start(home)
        print('start    detached, pid %d, log %s' % (pid, os.path.join(home, 'qsc.log')))
    else:
        print('start    %s -m qsc.main --qscdir %s' % (sys.executable, home))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog='qsc-run-node',
        description='Run one QSC node in the role you name.')
    parser.add_argument('--role', required=True, choices=ROLES,
                        help='validator (bonded), attester (free key) or follower (no key)')
    parser.add_argument('--name', default='',
                        help='key id and home directory name (default: the first '
                             'free <role>-<n>)')
    parser.add_argument('--home', default='', help='node home (default: <base>/<name>)')
    parser.add_argument('--algorithm', default='ml_dsa_44', choices=sorted(slhdsa.SCHEMES))
    parser.add_argument('--peer', action='append', default=[],
                        help='peer address, repeatable (default: 127.0.0.1:19001)')
    parser.add_argument('--p2p-port', type=int, default=None)
    parser.add_argument('--api-port', type=int, default=None)
    parser.add_argument('--keyring', default='',
                        help='finality keyring file (default: <base>/%s)' % KEYRING_NAME)
    parser.add_argument('--register', action='store_true',
                        help='sign and push the registration now')
    parser.add_argument('--no-start', dest='start', action='store_false',
                        help='write the files only, do not start the node')
    parser.add_argument('--api-host', default='127.0.0.1',
                        help='node that accepts the registration')
    parser.add_argument('--api-port-target', type=int, default=19009,
                        help='public API port of that node')
    parser.add_argument('--force', action='store_true',
                        help='rewrite config.yml (never replaces a key)')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.peer:
        args.peer = ['127.0.0.1:19001']
    if args.register and args.role == 'follower':
        raise SystemExit('the follower role has no key, so it registers nothing')
    return run(args)


if __name__ == '__main__':
    sys.exit(main())
