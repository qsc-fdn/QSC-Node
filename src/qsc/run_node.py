"""Run one QSC node in the role you name: validator, attester or follower.

    qsc-run-node --role validator
    qsc-run-node --role attester
    qsc-run-node --role follower

The command makes the node home, writes the key (when the role signs),
writes ``config.yml``, then starts the node. Run it again on the same home and
it reuses the key and the config. ``--name`` fixes the name; without it the
latest home written for that role is reused, or the first free ``<role>-<n>``
when there is none, so names never collide.

Roles
  validator  bonded proposer: signs blocks and finality votes, mines. The
             address needs ``pos.registration_bond_at(next height)`` of
             spendable balance before ``--register`` moves it into staked
             balance: 1,000 QSC below height 4,800 and 100,000 QSC from it.
  attester   free key: signs finality votes only. No bond, no balance, no
             block. An ordinary user joins with no QSC of its own.
  follower   no key at all: follows the chain and serves the public API.

The base directory comes from ``QSC_NET_DIR`` (default
``~/.qsc-mainnet-validators``). Ports are the first free pair from 19501 (p2p)
and port + 8 (API).

An attester joins the mainnet with one command, and needs no coin:

    qsc-run-node --role attester --register

A validator needs the registration bond (100,000 QSC from height 4,800):

    qsc-run-node --role validator --no-start
    (send the bond shown by the command to the printed address)
    qsc-run-node --role validator --register --force

Running the command again without ``--name`` reuses the role home already
under the base directory. With no ``--peer`` the node uses the mainnet seeds:
it trusts their P2P identities, imports the state snapshot at the checkpoint
the seeds serve, and claims the public address it serves on at registration
(found by the node itself), so the seeds trust it through the on-chain
registry and no peer needs an edit.
"""
import argparse
import ipaddress
import json
import os
import socket
import subprocess
import sys
import urllib.request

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

# Mainnet seed peers. Without --peer a new node dials these, trusts their P2P
# identities, and starts from the checkpoint snapshot they serve, so one
# command joins the live chain. A local testnet passes --peer instead and
# gets none of these defaults.
SEED_PEERS = ('151.145.54.229:19001', '34.41.7.29:19001', '148.116.65.134:19001')
SEED_API_HOSTS = ('151.145.54.229', '34.41.7.29')
SEED_API_PORT = 19009
SEED_TRUSTED = (
    'f03b80574dc2ca23c3cdb908849b1097d09f8e819ddcc77d28a00448cb584ac8',  # validator-f
    '11c8056082d260da83b76d4bf197d3d5bb3077a1ab330f87243c23849950d1cb',  # validator-e
    '240b53eab4f142ef4aed495bed49eb35ba784fcacc070b423baf522202c66467',  # validator-b
)
# A finalized block whose state snapshot the seed peers archive (the fleet tool
# tools/publish_checkpoint.sh writes it). The node imports that state and
# follows from the next block; the checkpoint's own certificate is exempt
# because the hash pins it.
DEFAULT_CHECKPOINTS = (
    {'height': 2315,
     'hash': '48f5749fc8d6bee926f9334cf2366b4ca00495bec2e043cebbdef2929b580499',
     'total_coin_supply': 40026167394851507},
    {'height': 21768,
     'hash': 'be9a76cb96ef0a58b5c8f84ebed84a93310e6ce2fe3822764fc3ae420d238b8527fc098bf702870861e527cb35c94ae52c23aa44a100a60bd3f9e12b4b73beca',
     'total_coin_supply': 40253180852975688},
)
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


def existing_role_home(base, role):
    """Latest existing home written for ``role``, or '' when there is none.

    A command that is run again without ``--name`` must use the same key and
    home, so the validator two-step and the attester one-step commands work as
    the site shows them.
    """
    prefix = '# Written by qsc-run-node: role %s,' % role
    found = []
    if not os.path.isdir(base):
        return ''
    for entry in os.listdir(base):
        path = os.path.join(base, entry, 'config.yml')
        if not os.path.isfile(path):
            continue
        try:
            with open(path) as config_file:
                first_line = config_file.readline()
            modified = os.path.getmtime(path)
        except OSError:
            continue
        if first_line.startswith(prefix):
            found.append((modified, entry))
    if not found:
        return ''
    found.sort()
    return found[-1][1]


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


def node_config(role, name, key_path, keyring, peers, p2p_port, api_port, address,
                default_peers=False):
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
    config['p2p_pq_trust_registry_claims'] = True
    if default_peers:
        config['p2p_pq_require_trusted'] = True
        config['p2p_pq_trusted_identities'] = list(SEED_TRUSTED)
        config['manifest_checkpoints'] = [dict(item) for item in DEFAULT_CHECKPOINTS]
    config['state_prune_interval_blocks'] = 100
    config['prune_state_history_on_load'] = True
    return config


def child_env():
    """Environment for a child node, which keeps the package importable."""
    env = dict(os.environ)
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = PACKAGE_PARENT + (os.pathsep + existing if existing else '')
    return env


def is_public_address(text: str) -> bool:
    """True when ``text`` is a routable unicast address the peers can dial."""
    try:
        address = ipaddress.ip_address(str(text).strip())
    except ValueError:
        return False
    return bool(address.is_global)


def public_ip() -> str:
    """The address this host serves on, found without an operator setting.

    A cloud host with a public address on its interface answers with its own
    address. Behind NAT the local address is private, so the host asks a
    public echo service, which returns the address the peers will see. An
    operator can still set ``QSC_PUBLIC_IP`` to skip both checks.
    """
    override = os.environ.get('QSC_PUBLIC_IP', '').strip()
    if is_public_address(override):
        return override

    # The source address of the default route: correct on a host that owns its
    # public address, private behind NAT.
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(('198.51.100.1', 9))
            local = probe.getsockname()[0]
        finally:
            probe.close()
        if is_public_address(local):
            return local
    except OSError:
        pass

    # Behind NAT: ask for the address the outside world sees. Registration is a
    # one-time event, so one short request is acceptable here.
    for url in ('https://api.ipify.org', 'https://ifconfig.me/ip'):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                found = response.read(64).decode('ascii', 'ignore').strip()
        except Exception:
            continue
        if is_public_address(found):
            return found
    return ''


def register(key_path, role, targets, public_ip=''):
    """Sign and push the registration through a running node.

    ``targets`` is a list of ``(host, port)`` APIs; the first one that takes
    the transaction wins. ``public_ip`` is the address this node serves on.
    The registry keeps one node per address, and the peers use that claim to
    trust an unknown P2P identity, so the node always names its address.
    """
    for host, port in targets:
        command = [sys.executable, '-m', 'qsc.cli', '--host', host,
                   '--port_pub', str(port), 'tx_register_validator',
                   '--proposer-key', key_path]
        if public_ip:
            command.extend(['--ip', public_ip])
        if role == 'attester':
            command.append('--attester')
        out = subprocess.run(command, capture_output=True, text=True, env=child_env())
        text = out.stdout + out.stderr
        print(text.strip())
        if out.returncode == 0 and 'SUBMITTED' in text:
            return True
    return False


def _stub(host, port):
    import grpc
    from qsc.generated import qsc_pb2_grpc
    return qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('%s:%d' % (host, port)))


def _first_state(targets, address_bytes):
    """Return ``(target, state)`` from the first reachable API, or (None, None)."""
    from qsc.generated import qsc_pb2
    for host, port in targets:
        try:
            stub = _stub(host, port)
            state = stub.GetAddressState(
                qsc_pb2.GetAddressStateReq(address=address_bytes), timeout=15).state
            return (host, port), state
        except Exception:
            continue
    return None, None


def registration_bond_from_targets(targets):
    """Registration bond for the next block, with a safe fallback.

    Reads the node height so the 1,000 QSC bond below height 4,800 changes to
    100,000 QSC at the cutover. The fallback is the cutover value.
    """
    from qsc.generated import qsc_pb2
    for host, port in targets:
        try:
            height = int(_stub(host, port).GetHeight(
                qsc_pb2.GetHeightReq(), timeout=5).height)
            return int(pos.registration_bond_at(height + 1))
        except Exception:
            continue
    return int(pos.MIN_STAKE_100K)


def ensure_validator_bond(targets, address_bytes):
    """Return an API target when the key holds the registration bond, or None."""
    target, state = _first_state(targets, address_bytes)
    if target is None:
        need = registration_bond_from_targets(targets)
        print('bond     no node API answered; check the network and run again')
        return None
    need = registration_bond_from_targets([target])
    if int(state.staked_balance) >= need:
        return target
    if int(state.balance) < need:
        print('bond     the address needs %s before registration.' % qsc(need))
        print('         send at least %s to this address, then run again.' % qsc(need))
        return None
    return target


def join(key_path, role, targets, address_bytes):
    """Get the key ready and register it. An attester needs no coin."""
    if role != 'attester':
        target = ensure_validator_bond(targets, address_bytes)
        if target is None:
            return False
        targets = [target]
    return register(key_path, role, targets, public_ip())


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
    if args.name:
        name = args.name
    elif args.home:
        name = ''
        config_path = os.path.join(
            os.path.abspath(os.path.expanduser(args.home)), 'config.yml')
        if os.path.isfile(config_path):
            with open(config_path) as config_file:
                first_line = config_file.readline()
            if first_line.startswith('# Written by qsc-run-node: role '):
                name = first_line.rsplit('key_id ', 1)[-1].strip()
        name = name or next_name(base, role)
    else:
        name = existing_role_home(base, role) or next_name(base, role)
    home = os.path.abspath(os.path.expanduser(args.home or os.path.join(base, name)))
    os.makedirs(home, exist_ok=True)

    key_path = os.path.join(home, name + '.json')
    address = ''
    public_key_bytes = b''
    if role in SIGNING_ROLES:
        if os.path.exists(key_path):
            with open(key_path) as key_file:
                public_key_bytes = bytes.fromhex(json.load(key_file)['public_key'])
            address = address_to_string(address_from_pk(public_key_bytes))
            print('key      %s (reused)' % key_path)
            print('warning  one key file, one host: two nodes with this key sign at')
            print('         the same height and the chain burns the stake for it')
        else:
            key = write_key(key_path, name, args.algorithm)
            public_key_bytes = bytes(key.pk)
            address = address_to_string(address_from_pk(public_key_bytes))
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

    default_peers = not args.peer
    peers = list(args.peer) if args.peer else list(SEED_PEERS)
    config = node_config(role, name, key_path, keyring, peers,
                         p2p_port, api_port, address, default_peers=default_peers)
    config_path = os.path.join(home, 'config.yml')
    keep_config = os.path.exists(config_path) and not args.force
    if keep_config:
        with open(config_path) as config_file:
            first_line = config_file.readline()
        if first_line.startswith('# Written by qsc-run-node: role '):
            old_role = first_line.split(' role ', 1)[1].split(',', 1)[0].strip()
            if old_role != role:
                raise SystemExit('%s is a %s home; --name %s is taken. Pick another '
                                 'name for a %s' % (home, old_role, name, role))
    else:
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
    if default_peers:
        print('peers    %s (mainnet seeds)' % ', '.join(peers))
        if role in SIGNING_ROLES:
            print('trust    the seeds accept this node through its on-chain address')
            print('         claim after registration; no edit on the peers is needed')
        else:
            print('trust    add the identity above under p2p_pq_trusted_identities on')
            print('         every peer, or the peers drop this node at the handshake')
    else:
        print('trust    add the identity above under p2p_pq_trusted_identities on')
        print('         every peer, or the peers drop this node at the handshake')

    if role in SIGNING_ROLES:
        print('keyring  %s' % (keyring or '(none found; the registry decides the vote)'))
        if args.register:
            if args.api_host:
                targets = [(args.api_host, args.api_port_target)]
            else:
                targets = [(host, SEED_API_PORT) for host in SEED_API_HOSTS]
            ok = join(key_path, role, targets, address_from_pk(public_key_bytes))
            print('register %s' % ('accepted' if ok else 'NOT DONE'))
            if not ok and args.start:
                print('start    skipped: the node is not registered yet')
                return 1
        elif role == 'validator':
            suffix = '' if auto_name else ' --name %s' % name
            targets = ([(args.api_host, args.api_port_target)] if args.api_host else
                       [(host, SEED_API_PORT) for host in SEED_API_HOSTS])
            print('join     send at least %s to %s, then run:'
                  % (qsc(registration_bond_from_targets(targets)), address))
            print('         qsc-run-node --role validator%s --register --force' % suffix)
        else:
            suffix = '' if auto_name else ' --name %s' % name
            print('join     no coin is needed; run again with:')
            print('         qsc-run-node --role attester%s --register' % suffix)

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
                        help='peer address, repeatable (default: the mainnet seeds)')
    parser.add_argument('--p2p-port', type=int, default=None)
    parser.add_argument('--api-port', type=int, default=None)
    parser.add_argument('--keyring', default='',
                        help='finality keyring file (default: <base>/%s)' % KEYRING_NAME)
    parser.add_argument('--register', action='store_true',
                        help='sign and push the registration now')
    parser.add_argument('--no-start', dest='start', action='store_false',
                        help='write the files only, do not start the node')
    parser.add_argument('--api-host', default='',
                        help='node that accepts the registration (default: a seed node)')
    parser.add_argument('--api-port-target', type=int, default=19009,
                        help='public API port of that node')
    parser.add_argument('--force', action='store_true',
                        help='rewrite config.yml (never replaces a key)')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.register and args.role == 'follower':
        raise SystemExit('the follower role has no key, so it registers nothing')
    return run(args)


if __name__ == '__main__':
    sys.exit(main())
