#!/usr/bin/env python3
"""Run vote-split recovery scenarios on a local N-validator devnet.

Every ordered pair of validators is joined by its own TCP bridge proxy, so any
partition or restart can be made from the test code.  Use --nodes to pick the
validator count (one value or a comma list) and --scenario to pick a scenario.
Each scenario creates a real split or outage, heals it, and checks that every
node finalizes the same block hash past the split.
"""
import argparse
import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback

REPO = os.environ.get('QSC_REPO', r'C:\Project\QSC\QSC_node')
SHOR = 10 ** 9


def add_repo_to_path(repo=None):
    root = os.path.abspath(repo or REPO)
    src = os.path.join(root, 'src')
    if src not in sys.path:
        sys.path.insert(0, src)
    return root


def free_ports(count):
    sockets = []
    ports = []
    try:
        for _ in range(count):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('127.0.0.1', 0))
            sockets.append(sock)
            ports.append(sock.getsockname()[1])
    finally:
        for sock in sockets:
            sock.close()
    return ports


class Proxy:
    """One TCP bridge. Disabling it closes every live connection and refuses new ones."""

    def __init__(self, listen_port, target_port):
        self.listen_port = int(listen_port)
        self.target_port = int(target_port)
        self.enabled = True
        self.stopped = False
        self._sockets = []
        self._lock = threading.Lock()
        self._listener = None
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', self.listen_port))
        listener.listen(16)
        listener.settimeout(0.25)
        self._listener = listener
        while not self.stopped:
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.enabled:
                self._close(client)
                continue
            try:
                server = socket.create_connection(('127.0.0.1', self.target_port), timeout=2.0)
            except OSError:
                self._close(client)
                continue
            with self._lock:
                self._sockets.extend([client, server])
            threading.Thread(target=self._relay, args=(client, server), daemon=True).start()
            threading.Thread(target=self._relay, args=(server, client), daemon=True).start()

    @staticmethod
    def _close(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _relay(self, source, dest):
        try:
            while not self.stopped:
                data = source.recv(65536)
                if not data:
                    break
                dest.sendall(data)
        except OSError:
            pass
        finally:
            self._close(source)
            self._close(dest)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            with self._lock:
                sockets = list(self._sockets)
                self._sockets = []
            for sock in sockets:
                self._close(sock)

    def close(self):
        self.stopped = True
        self.set_enabled(False)
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass


def write_key_file(path, key, key_id, mode=0o600):
    payload = {'key_id': key_id,
               'algorithm': key.scheme,
               'public_key': key.pk.hex(),
               'secret_key': key.sk.hex()}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w') as handle:
        json.dump(payload, handle, indent=2)
    os.chmod(path, mode)


def build_devnet(workdir, count=4):
    add_repo_to_path()
    import simplejson
    import yaml
    from google.protobuf.json_format import MessageToJson
    from qsc.core import config, pos
    from qsc.core.Block import Block
    from qsc.core.genesis_state import compute_genesis_state_root
    from qsc.crypto import slhdsa

    keys = [slhdsa.KeyPair.generate('ml_dsa_44') for _ in range(count)]
    records = [{'key_id': 'v%d' % i,
                'algorithm': key.scheme,
                'public_key': key.pk.hex()} for i, key in enumerate(keys)]

    config.user.qsc_dir = workdir
    config.user.network_type = 'mainnet'
    config.user.pos_validators = records

    block = Block.create(config.dev,
                         block_number=0,
                         prev_headerhash=b'QSC Vote Split Devnet',
                         prev_timestamp=int(time.time()),
                         transactions=[],
                         miner_address=keys[0].address,
                         seed_height=None,
                         seed_hash=None)
    block._data.ClearField('genesis_balance')
    max_supply = block._data.genesis_balance.add()
    max_supply.address = b'\x00' * 32
    max_supply.balance = int(config.dev.max_coin_supply * config.dev.shor_per_quanta)
    for key in keys:
        entry = block._data.genesis_balance.add()
        entry.address = bytes(key.address)
        entry.balance = SHOR
        entry.staked_balance = pos.MIN_STAKE
        max_supply.balance -= entry.balance + entry.staked_balance
    block.set_state_root(config.dev, compute_genesis_state_root(block))

    genesis_data = simplejson.loads(MessageToJson(block.pbdata))
    genesis_yaml = yaml.safe_dump(genesis_data, sort_keys=False)

    keys_dir = os.path.join(workdir, 'keys')
    os.makedirs(keys_dir, exist_ok=True)
    key_paths = []
    for i, key in enumerate(keys):
        path = os.path.join(keys_dir, 'v%d.json' % i)
        write_key_file(path, key, 'v%d' % i)
        key_paths.append(path)
    keyring = {r['key_id']: {'algorithm': r['algorithm'], 'public_key': r['public_key']}
               for r in records}
    keyring_path = os.path.join(workdir, 'finality_keyring.json')
    with open(keyring_path, 'w') as handle:
        json.dump(keyring, handle, indent=2)

    return {'keys': keys, 'records': records, 'key_paths': key_paths,
            'keyring_path': keyring_path, 'genesis_yaml': genesis_yaml}


def write_node_config(node_dir, index, actual_port, api_port, peer_list,
                      key_path, keyring_path, records, genesis_yaml):
    import yaml
    os.makedirs(node_dir, exist_ok=True)
    with open(os.path.join(node_dir, 'genesis.yml'), 'w') as handle:
        handle.write(genesis_yaml)
    cfg = {
        'p2p_local_port': int(actual_port),
        'p2p_public_port': int(actual_port),
        'peer_list': list(peer_list),
        'enable_peer_discovery': False,
        'max_redundant_connections': 30,
        'max_peers_limit': 50,
        'monitor_connections_interval': 2,
        'public_api_enabled': True,
        'public_api_host': '127.0.0.1',
        'public_api_port': int(api_port),
        'admin_api_enabled': False,
        'mining_api_enabled': False,
        'debug_api_enabled': False,
        'p2p_pq_enabled': True,
        'p2p_pq_required': True,
        'p2p_pq_handshake_timeout': 5.0,
        'pos_enabled': True,
        'pos_proposer_id': 'v%d' % index,
        'pos_proposer_key': key_path,
        'pos_block_interval': 6,
        'chain_state_broadcast_period': 2,
        'pos_validators': list(records),
        'finality_key_file': key_path,
        'finality_keyring_file': keyring_path,
        'state_root_retention_blocks': 200,
        'state_prune_interval_blocks': 100,
        'prune_state_history_on_load': True,
    }
    with open(os.path.join(node_dir, 'config.yml'), 'w') as handle:
        yaml.safe_dump(cfg, handle, sort_keys=False)


def node_state(api_port):
    import grpc
    from qsc.generated import qsc_pb2, qsc_pb2_grpc
    stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('127.0.0.1:%d' % api_port))
    info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=2).info
    return {'height': int(info.block_height),
            'finalized': int(info.finalized_height),
            'hash': bytes(info.block_last_hash).hex(),
            'connections': int(info.num_connections),
            'state': qsc_pb2.NodeInfo.State.Name(info.state)}


def all_states(api_ports):
    result = []
    for port in api_ports:
        try:
            result.append(node_state(port))
        except Exception as exc:
            result.append({'error': str(exc)})
    return result


def stop_processes(processes):
    for process in processes:
        if process.poll() is None:
            process.terminate()
    deadline = time.time() + 10
    for process in processes:
        while process.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if process.poll() is None:
            process.kill()
    for process in processes:
        try:
            process.wait(timeout=5)
        except Exception:
            pass


def run_node(argv):
    root = add_repo_to_path(os.environ.get('QSC_REPO', REPO))
    directory = os.path.abspath(argv.dir)
    devnet_root = os.path.dirname(directory)
    # Windows has no Unix group/other mode bits: chmod 0600 still reports 0666,
    # so the node's 0600 key-file check rejects the generated devnet keys. Mask
    # those bits for the devnet files only, in this child process.
    real_stat = os.stat

    class StatProxy:
        def __init__(self, wrapped):
            self._wrapped = wrapped
        def __getattr__(self, name):
            return getattr(self._wrapped, name)

    def devnet_stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        try:
            in_dir = os.path.abspath(os.fspath(path)).startswith(devnet_root + os.sep)
        except Exception:
            in_dir = False
        if in_dir:
            proxy = StatProxy(st)
            proxy.st_mode = st.st_mode & ~0o077
            return proxy
        return st

    os.stat = devnet_stat
    from qsc.core import pos
    # The devnet is a fresh 6-second chain. Use vote rounds from genesis and
    # match the devnet block interval instead of the production fork height.
    # Set QSC_DEVNET_LEGACY_VOTES=1 to keep the old single-vote rule.
    if os.environ.get('QSC_DEVNET_LEGACY_VOTES') != '1':
        pos.VOTE_ROUNDS_ACTIVATION_HEIGHT = 0
        pos.FINALITY_SPLIT_FIX_ACTIVATION_HEIGHT = 0
        pos.LIVENESS_PENALTY_FIX_ACTIVATION_HEIGHT = 0
    pos.VOTE_ROUND_INTERVAL_SECONDS = 6
    if os.environ.get('QSC_DEVNET_ROUND0_FIX') == '1':
        pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT = 0
        pos.ROUND_BOUNDARY_GRACE_SECONDS_V2 = int(
            os.environ.get('QSC_DEVNET_ROUND0_GRACE', '2'))
    fault = os.environ.get('QSC_DEVNET_FAULT_LOCK', '')
    if fault:
        install_lock_fault(fault)
    slow = os.environ.get('QSC_DEVNET_FAULT_SLOW_ROUND0', '')
    if slow:
        install_slow_round0_fault(slow)
    from qsc.core.GenesisBlock import GenesisBlock
    import qsc.main as node
    GenesisBlock.allow_custom_genesis(True)
    sys.argv = [sys.argv[0], '--qscdir', directory, '--network-type', 'mainnet',
                '--mining', '--miningAddress', 'Q' + argv.address, '--loglevel', 'INFO']
    return 0 if node.main() is not False else 1


def install_lock_fault(spec):
    """Test-only fault: lock this node on one block at a given height.

    The node signs a real precommit for the target block, broadcasts it, and
    starts locked on it. This makes the state that needs a losing-block lock:
    the rest of the network moves to the other block at that height.
    """
    try:
        height_text, hash_text = spec.split(':', 1)
        height = int(height_text)
        target = bytes.fromhex(hash_text)
    except ValueError:
        return
    from qsc.core.finality import FinalityManager, make_vote
    original = FinalityManager.vote_tip
    state = {'armed': True}

    def vote_tip(self, block):
        if (state['armed'] and self._key is not None and block is not None
                and int(block.block_number) >= height
                and height > self._last_voted_height):
            state['armed'] = False
            vote = make_vote(self._key['key_id'], self._key['algorithm'],
                             self._key['secret_key'], height, target)
            self._lock = (height, target, 0)
            self._last_voted = (height, target)
            self._last_voted_height = height
            self._last_voted_round = 0
            self._voted_this_run = True
            self._last_vote_message = vote
            self._remember_last_vote(height, target, 0)
            self.on_vote(vote)
            if self._broadcast is not None:
                self._broadcast(vote)
        return original(self, block)

    FinalityManager.vote_tip = vote_tip


def parse_slow_proposal_spec(spec):
    delays = {}
    for entry in str(spec or '').split(','):
        parts = [part.strip() for part in entry.split(':')]
        try:
            if len(parts) == 2:
                target_height = int(parts[0])
                target_round = 0
                delay = max(0.0, float(parts[1]))
            elif len(parts) == 3:
                target_height = int(parts[0])
                target_round = int(parts[1])
                delay = max(0.0, float(parts[2]))
            else:
                continue
        except ValueError:
            continue
        delays[(target_height, target_round)] = delay
    return delays


def install_slow_round0_fault(spec):
    """Delay selected proposal rounds past the next round boundary.

    The proposer keeps the block at first. At the delayed time the normal
    broadcast path must drop the stale local block. The fault then sends the
    same late block to peers to check that they reject it too.
    """
    delays = parse_slow_proposal_spec(spec)
    if not delays:
        return
    from twisted.internet import reactor
    from qsc.core import pos
    from qsc.core.node import BlockProcessor
    original = BlockProcessor.broadcast_block
    fired = set()

    def broadcast_block(self, block):
        try:
            round_number = pos.proposal_round(block.blockheader)
            key = (int(block.block_number), int(round_number))
            if key in delays and key not in fired:
                fired.add(key)
                delay = delays[key]

                def delayed():
                    original(self, block)
                    try:
                        p2p = getattr(self, 'p2p_factory', None)
                        if p2p is not None:
                            p2p.broadcast_block(block)
                    except Exception as exc:
                        print('late block rebroadcast failed: %s' % exc,
                              flush=True)

                reactor.callLater(delay, delayed)
                return
        except Exception:
            pass
        return original(self, block)

    BlockProcessor.broadcast_block = broadcast_block


def read_log(path):
    try:
        with open(path, 'r', errors='replace') as handle:
            return handle.read()
    except OSError:
        return ''


def main_run(args):
    root = add_repo_to_path(args.repo)
    workdir = tempfile.mkdtemp(prefix='qsc-vote-split-')
    print('workdir: %s' % workdir)
    info = build_devnet(workdir)
    actual_ports = free_ports(4)
    api_ports = free_ports(4)
    proxy13_port, proxy31_port = free_ports(2)

    proxies = {
        '13': Proxy(proxy13_port, actual_ports[3]),
        '31': Proxy(proxy31_port, actual_ports[1]),
    }
    peer_lists = [
        ['127.0.0.1:%d' % actual_ports[1]],
        ['127.0.0.1:%d' % actual_ports[0], '127.0.0.1:%d' % proxy13_port],
        ['127.0.0.1:%d' % actual_ports[3]],
        ['127.0.0.1:%d' % actual_ports[2], '127.0.0.1:%d' % proxy31_port],
    ]
    node_dirs = []
    log_paths = []
    for i in range(4):
        node_dir = os.path.join(workdir, 'node-%d' % i)
        node_dirs.append(node_dir)
        log_paths.append(os.path.join(node_dir, 'node.log'))
        write_node_config(node_dir, i, actual_ports[i], api_ports[i], peer_lists[i],
                          info['key_paths'][i], info['keyring_path'],
                          info['records'], info['genesis_yaml'])

    processes = []
    env = os.environ.copy()
    env['PYTHONPATH'] = os.path.join(root, 'src') + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['PYTHONUNBUFFERED'] = '1'
    env['QSC_REPO'] = root
    try:
        for i in range(4):
            log_handle = open(log_paths[i], 'wb')
            cmd = [sys.executable, os.path.abspath(__file__), 'node',
                   '--dir', node_dirs[i], '--address', info['keys'][i].address.hex()]
            process = subprocess.Popen(cmd, cwd=root, env=env,
                                       stdout=log_handle, stderr=subprocess.STDOUT)
            log_handle.close()
            processes.append(process)

        deadline = time.time() + 90
        while time.time() < deadline:
            for process in processes:
                if process.poll() is not None:
                    raise RuntimeError('node exited early rc=%s' % process.returncode)
            states = all_states(api_ports)
            heights = [s.get('height') for s in states]
            finals = [s.get('finalized') for s in states]
            if all(isinstance(h, int) and h >= 2 for h in heights):
                if len(set(heights)) == 1 and all(f is not None and f >= h
                                                  for f, h in zip(finals, heights)):
                    break
            time.sleep(0.25)
        else:
            raise TimeoutError('nodes did not converge to a finalized common tip: %s'
                               % all_states(api_ports))
        common_tip = heights[0]
        split_height = common_tip + 1
        print('common finalized tip before partition: #%d states=%s' % (common_tip, states))

        proxies['13'].set_enabled(False)
        proxies['31'].set_enabled(False)
        print('partition: closed bridges 1->3 and 3->1')

        deadline = time.time() + 120
        while time.time() < deadline:
            for process in processes:
                if process.poll() is not None:
                    raise RuntimeError('node exited during partition rc=%s' % process.returncode)
            states = all_states(api_ports)
            if all(s.get('height', 0) >= split_height for s in states):
                break
            time.sleep(0.25)
        else:
            raise TimeoutError('both sides did not produce height %d: %s'
                               % (split_height, all_states(api_ports)))
        split_states = states
        time.sleep(1.5)
        print('after partition both groups produced #%d: %s' % (split_height, split_states))

        block_hashes = {}
        pattern = re.compile(r'>>>Received block from .*? (\d+) ([0-9a-fA-F]+)')
        for i, path in enumerate(log_paths):
            for height_text, hash_text in pattern.findall(read_log(path)):
                if int(height_text) == split_height:
                    block_hashes.setdefault(hash_text, []).append(i)
        print('height-%d block hashes seen in logs: %s' % (split_height, block_hashes))

        proxies['13'].set_enabled(True)
        proxies['31'].set_enabled(True)
        print('reconnected bridges 1->3 and 3->1; waiting for peer reconnection')

        deadline = time.time() + 60
        reconnected = False
        while time.time() < deadline:
            states = all_states(api_ports)
            if (states[0].get('connections', 0) >= 1 and states[1].get('connections', 0) >= 2
                    and states[2].get('connections', 0) >= 1
                    and states[3].get('connections', 0) >= 2):
                reconnected = True
                break
            time.sleep(0.5)
        print('reconnected=%s states=%s' % (reconnected, all_states(api_ports)))
        time.sleep(3.0)

        started = time.time()
        samples = []
        while time.time() - started < 40:
            samples.append(all_states(api_ports))
            time.sleep(1.0)
        final_states = all_states(api_ports)
        print('after %ds observation: %s' % (40, final_states))

        max_height = max(s.get('height', -1) for s in final_states)
        max_finalized = max(s.get('finalized', -1) for s in final_states)
        split_ok = len(block_hashes) >= 2
        recovered = (max_height > split_height and max_finalized >= split_height)

        print('--- result ---')
        print('partition tip: #%d, split height: #%d' % (common_tip, split_height))
        print('distinct blocks at split height: %d %s' % (len(block_hashes), split_ok))
        print('chain recovered past #%d with finalized >= #%d: %s'
              % (split_height, split_height, recovered))
        for i in range(4):
            print('node-%d api=127.0.0.1:%d log=%s' % (i, api_ports[i], log_paths[i]))
        if not (split_ok and recovered):
            for i, path in enumerate(log_paths):
                print('--- node-%d last log ---' % i)
                print('\n'.join(read_log(path).splitlines()[-40:]))
            return 1
        return 0
    finally:
        stop_processes(processes)
        for proxy in proxies.values():
            proxy.close()


class Harness:
    def __init__(self, repo, name, count=4):
        self.repo = add_repo_to_path(repo)
        self.name = name
        self.count = int(count)
        self.workdir = tempfile.mkdtemp(prefix='qsc-split-%s-n%d-' % (name, self.count))
        print('[%s] workdir: %s' % (self.name, self.workdir), flush=True)
        self.info = build_devnet(self.workdir, self.count)
        self.actual_ports = free_ports(self.count)
        self.api_ports = free_ports(self.count)
        self.proxies = {}
        self.proxy_ports = {}
        self.link_keys = {}
        for i in range(self.count):
            for j in range(self.count):
                if i == j:
                    continue
                key = '%d>%d' % (i, j)
                port = free_ports(1)[0]
                self.proxy_ports[key] = port
                self.proxies[key] = Proxy(port, self.actual_ports[j])
                self.link_keys[(i, j)] = key
        self.peer_lists = [
            ['127.0.0.1:%d' % self.proxy_ports[self.link_keys[(i, j)]]
             for j in range(self.count) if j != i]
            for i in range(self.count)]
        self.node_dirs = []
        self.log_paths = []
        for i in range(self.count):
            node_dir = os.path.join(self.workdir, 'node-%d' % i)
            self.node_dirs.append(node_dir)
            self.log_paths.append(os.path.join(node_dir, 'node.log'))
            write_node_config(node_dir, i, self.actual_ports[i], self.api_ports[i],
                              self.peer_lists[i], self.info['key_paths'][i],
                              self.info['keyring_path'], self.info['records'],
                              self.info['genesis_yaml'])
        self.procs = [None] * self.count
        self.env = os.environ.copy()
        self.env['PYTHONPATH'] = os.path.join(self.repo, 'src') + (
            os.pathsep + self.env['PYTHONPATH'] if self.env.get('PYTHONPATH') else '')
        self.env['PYTHONUNBUFFERED'] = '1'
        self.env['QSC_REPO'] = self.repo
        self.split_height = None

    def timeout(self, base=120):
        return max(base, 25 * self.count)

    def start_node(self, i, mode='wb', extra_env=None):
        handle = open(self.log_paths[i], mode)
        cmd = [sys.executable, os.path.abspath(__file__), 'node',
               '--dir', self.node_dirs[i], '--address', self.info['keys'][i].address.hex()]
        env = dict(self.env)
        env.pop('QSC_DEVNET_FAULT_LOCK', None)
        if extra_env:
            env.update(extra_env)
        proc = subprocess.Popen(cmd, cwd=self.repo, env=env,
                                stdout=handle, stderr=subprocess.STDOUT)
        handle.close()
        self.procs[i] = proc

    def stop_node(self, i):
        proc = self.procs[i]
        if proc is not None:
            stop_processes([proc])
            self.procs[i] = None

    def check_alive(self):
        for i, proc in enumerate(self.procs):
            if proc is not None and proc.poll() is not None:
                raise RuntimeError('node %d exited rc=%s' % (i, proc.returncode))

    def states(self):
        return all_states(self.api_ports)

    def wait_for(self, predicate, timeout, label):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.check_alive()
            states = self.states()
            try:
                if predicate(states):
                    return states
            except (KeyError, TypeError, IndexError):
                pass
            time.sleep(0.25)
        raise TimeoutError('%s (states=%s)' % (label, self.states()))

    def set_links(self, keys, enabled):
        for key in keys:
            self.proxies[key].set_enabled(enabled)

    def set_partition(self, group_a, group_b=None):
        group_a = set(group_a)
        if group_b is None:
            group_b = set(range(self.count)) - group_a
        group_b = set(group_b)
        for (i, j), key in self.link_keys.items():
            cross = ((i in group_a and j in group_b)
                     or (i in group_b and j in group_a))
            self.proxies[key].set_enabled(not cross)

    def enable_all(self):
        for proxy in self.proxies.values():
            proxy.set_enabled(True)

    def close(self):
        stop_processes([p for p in self.procs if p is not None])
        self.procs = [None] * self.count
        for proxy in self.proxies.values():
            proxy.close()

    def block_hashes_at(self, height):
        result = {}
        for i, path in enumerate(self.log_paths):
            for line in read_log(path).splitlines():
                if 'Received block' not in line and 'Added Block' not in line:
                    continue
                match = re.search(r'#?(\d+) ([0-9a-fA-F]{64})\b', line)
                if match and int(match.group(1)) == int(height):
                    result.setdefault(match.group(2), set()).add(i)
        return result

    def mechanism_counts(self):
        text = '\n'.join(read_log(path) for path in self.log_paths)
        return {'unlock': len(re.findall(r'Unlocking vote at #', text)),
                'finalized': len(re.findall(r'Finalized block #', text)),
                'refused': len(re.findall(r'Refusing to vote for a different block', text))}

    def start_cluster(self):
        for i in range(self.count):
            self.start_node(i, 'wb')
        states = self.wait_for(
            lambda s: all(isinstance(x.get('height'), int) and x['height'] >= 2 for x in s)
            and len(set(x['height'] for x in s)) == 1
            and all(x.get('finalized', -1) >= x['height'] for x in s),
            self.timeout(120), 'nodes did not converge to a finalized common tip')
        self.common_tip = states[0]['height']
        self.split_height = self.common_tip + 1
        print('[%s] common finalized tip #%d split=#%d'
              % (self.name, self.common_tip, self.split_height), flush=True)
        return states

    def finality_hash(self, port, height):
        try:
            import grpc
            from qsc.generated import qsc_pb2, qsc_pb2_grpc
            stub = qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel('127.0.0.1:%d' % port))
            resp = stub.GetFinalityCertificate(
                qsc_pb2.GetFinalityCertificateReq(height=int(height)), timeout=2)
            return bytes(resp.header_hash).hex()
        except Exception:
            return ''

    def wait_converged(self, target_finalized, timeout=None):
        if timeout is None:
            timeout = self.timeout(120)
        states = self.wait_for(
            lambda s: all(isinstance(x.get('finalized'), int) and x['finalized'] >= target_finalized
                          for x in s),
            timeout, 'did not finalize #%d on all nodes' % target_finalized)
        deadline = time.time() + 20
        while time.time() < deadline:
            hashes = [self.finality_hash(port, target_finalized) for port in self.api_ports]
            if all(hashes) and len(set(hashes)) == 1:
                print('[%s] converged at #%d hash=%s states=%s'
                      % (self.name, target_finalized, hashes[0][:16], states), flush=True)
                print('[%s] mechanisms=%s' % (self.name, self.mechanism_counts()), flush=True)
                return True
            time.sleep(0.5)
        print('[%s] finalized hash mismatch at #%d: %s'
              % (self.name, target_finalized,
                 [self.finality_hash(port, target_finalized)[:16] for port in self.api_ports]))
        return False


def balanced_groups(count):
    a = list(range(count // 2))
    b = [i for i in range(count) if i not in a]
    return a, b


def split_evidence(h, height, group_a, group_b):
    hashes = h.block_hashes_at(height)
    a_set = set(group_a)
    b_set = set(group_b)
    a_hashes = {k for k, nodes in hashes.items() if nodes & a_set}
    b_hashes = {k for k, nodes in hashes.items() if nodes & b_set}
    conflict = bool(a_hashes - b_hashes and b_hashes - a_hashes)
    print('[%s] split at #%d groups=%s/%s hashes=%s'
          % (h.name, height, list(group_a), list(group_b),
             {k[:12]: sorted(v) for k, v in hashes.items()}), flush=True)
    return conflict


def wait_split(h, split, group_a, group_b):
    h.wait_for(lambda s: all(s[i].get('height', 0) >= split
                             for i in group_a + group_b),
               h.timeout(180), 'split sides did not both produce #%d' % split)
    time.sleep(1.5)
    return split_evidence(h, split, group_a, group_b)


def run_balanced_split(h, hold_after=0):
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    if hold_after:
        print('[%s] balanced split held for %ds' % (h.name, hold_after), flush=True)
        time.sleep(hold_after)
        h.check_alive()
    heal_max = max(x.get('height', 0) for x in h.states())
    h.enable_all()
    return conflict and h.wait_converged(max(split, heal_max) + 1)


def scenario_balanced(h):
    return run_balanced_split(h)


def scenario_balanced_long(h):
    return run_balanced_split(h, hold_after=25)


def scenario_balanced_restart(h):
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    victims = (a[-1], b[-1])
    for idx in victims:
        h.stop_node(idx)
    time.sleep(1.0)
    for idx in victims:
        h.start_node(idx, 'ab')
    h.wait_for(lambda s: all(isinstance(x.get('height'), int) and x['height'] >= 2
                             for x in s), 60, 'restarted nodes did not come up')
    time.sleep(5.0)
    heal_max = max(x.get('height', 0) for x in h.states())
    h.enable_all()
    return conflict and h.wait_converged(max(split, heal_max) + 1)


def scenario_split_4_1(h):
    """Leave four nodes on one block and one on the other, then heal."""
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    hashes = h.block_hashes_at(split)
    a_hash = next((k for k, nodes in hashes.items()
                   if set(nodes) & set(a)), '')
    b_hash = next((k for k, nodes in hashes.items()
                   if set(nodes) & set(b)), '')
    if not a_hash or not b_hash or a_hash == b_hash:
        return False
    if a_hash < b_hash:
        isolate = a[0]
    else:
        isolate = b[0]
    others = [i for i in range(h.count) if i != isolate]
    higher = max(a_hash, b_hash)
    lower = min(a_hash, b_hash)
    h.set_partition([isolate], others)
    h.wait_for(lambda s: all(s[i].get('height', 0) >= split
                             and s[i].get('hash') == higher for i in others),
               h.timeout(120), 'four nodes did not converge on the higher block')
    time.sleep(1.5)
    states = h.states()
    four_same = all(states[i].get('hash') == higher for i in others)
    one_other = states[isolate].get('hash') == lower
    print('[%s] 4-1 shape at #%d: isolate=%d four_same=%s one_other=%s states=%s'
          % (h.name, split, isolate, four_same, one_other, states), flush=True)
    h.enable_all()
    return conflict and four_same and one_other and h.wait_converged(split + 1)


def scenario_balanced_twice(h):
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    h.enable_all()
    if not (conflict and h.wait_converged(split + 1)):
        return False
    h.wait_for(lambda s: len(set(x.get('height') for x in s)) == 1
               and all(x.get('finalized', -1) >= split + 1 for x in s),
               h.timeout(120), 'nodes did not settle before second split')
    second = max(x.get('height', 0) for x in h.states()) + 1
    print('[%s] second split at #%d' % (h.name, second), flush=True)
    h.set_partition(a, b)
    conflict2 = wait_split(h, second, a, b)
    h.enable_all()
    return conflict2 and h.wait_converged(second + 1)


def minority_groups(count):
    threshold = (2 * count + 2) // 3
    minority_size = max(1, count - threshold)
    minority = list(range(count - minority_size, count))
    majority = [i for i in range(count) if i not in minority]
    return minority, majority


def scenario_minority(h, restart_minority=False):
    h.start_cluster()
    split = h.split_height
    minority, majority = minority_groups(h.count)
    h.set_partition(minority, majority)
    h.wait_for(lambda s: all(s[i].get('height', 0) >= split + 2 for i in majority),
               h.timeout(180), 'majority did not advance two blocks')
    h.wait_for(lambda s: all(s[i].get('height', 0) >= split for i in minority),
               h.timeout(240), 'minority did not produce #%d' % split)
    time.sleep(1.0)
    conflict = split_evidence(h, split, minority, majority)
    if restart_minority:
        for idx in minority:
            h.stop_node(idx)
        time.sleep(1.0)
        for idx in minority:
            h.start_node(idx, 'ab')
        h.wait_for(lambda s: all(isinstance(s[idx].get('height'), int)
                                 for idx in minority),
                   60, 'restarted isolated nodes did not come up')
        time.sleep(4.0)
    heal_max = max(x.get('height', 0) for x in h.states())
    h.enable_all()
    return conflict and h.wait_converged(max(split, heal_max) + 1)


def scenario_minority_restart(h):
    return scenario_minority(h, restart_minority=True)


def scenario_restart_voter_any(h):
    h.start_cluster()
    base = h.common_tip
    victim = 1
    print('[%s] stopping node-%d for 5s at #%d' % (h.name, victim, base), flush=True)
    h.stop_node(victim)
    time.sleep(5.0)
    h.start_node(victim, 'ab')
    h.wait_for(lambda s: all(isinstance(x.get('height'), int) and x['height'] >= base
                             for x in s), 60, 'restarted node did not come up')
    time.sleep(3.0)
    return h.wait_converged(base + 3)


def quorum_loss_nodes(count):
    threshold = (2 * count + 2) // 3
    count_down = count - threshold + 1
    return list(range(1, 1 + count_down))


def scenario_quorum_loss(h):
    h.start_cluster()
    base = h.common_tip
    down = quorum_loss_nodes(h.count)
    print('[%s] stopping nodes %s for 8s at #%d' % (h.name, down, base), flush=True)
    for idx in down:
        h.stop_node(idx)
    time.sleep(8.0)
    states = h.states()
    print('[%s] states with quorum down: %s' % (h.name, states), flush=True)
    for idx in down:
        h.start_node(idx, 'ab')
    h.wait_for(lambda s: all(isinstance(x.get('height'), int) for x in s),
               60, 'restarted nodes did not come up')
    time.sleep(3.0)
    return h.wait_converged(base + 3)


def scenario_sync_after_outage(h):
    """Stop one node, let the others advance, then restart it and sync."""
    h.start_cluster()
    base = h.common_tip
    victim = 0
    others = [i for i in range(h.count) if i != victim]
    print('[%s] stopping node-%d at #%d for sync test'
          % (h.name, victim, base), flush=True)
    h.stop_node(victim)
    h.wait_for(lambda s: all(isinstance(s[i].get('height'), int)
                             and s[i]['height'] >= base + 3 for i in others),
               h.timeout(180), 'remaining nodes did not advance during outage')
    h.start_node(victim, 'ab')
    h.wait_for(lambda s: isinstance(s[victim].get('height'), int)
               and s[victim]['height'] >= base + 3,
               h.timeout(180), 'restarted node did not sync past outage')
    return h.wait_converged(base + 4)


def scenario_slow_round0_proposer(h):
    """Delay a round-0 proposal past round 1 and check all nodes reject it."""
    h.env['QSC_DEVNET_ROUND0_FIX'] = '1'
    h.env['QSC_DEVNET_ROUND0_GRACE'] = '2'
    h.start_cluster()
    base = h.common_tip
    target = base + 2
    print('[%s] restarting cluster to delay round-0 #%d by 4s'
          % (h.name, target), flush=True)
    for idx in range(h.count):
        h.stop_node(idx)
    time.sleep(0.5)
    for idx in range(h.count):
        h.start_node(idx, 'ab', extra_env={
            'QSC_DEVNET_FAULT_SLOW_ROUND0': '%d:4' % target})
    h.wait_for(lambda s: all(isinstance(x.get('height'), int)
                             and x['height'] >= base + 1
                             and x.get('finalized', -1) >= base + 1 for x in s),
               h.timeout(120), 'restarted nodes did not settle at #%d' % (base + 1))
    time.sleep(2.0)
    states = h.wait_for(lambda s: all(isinstance(x.get('finalized'), int)
                                      and x['finalized'] >= target + 1 for x in s),
                        h.timeout(120),
                        'late round-0 block prevented finality past #%d' % target)
    deadline = time.time() + 15
    peer_drops = 0
    while time.time() < deadline:
        logs = [read_log(path) for path in h.log_paths]
        peer_drops = sum(text.count('Dropping stale proposal') for text in logs)
        if peer_drops >= 1:
            break
        time.sleep(0.25)
    local_drops = any('Not broadcasting stale local proposal' in text
                      or 'Discarded stale local block' in text
                      for text in logs)
    print('[%s] slow round-0 #%d result: peer_drops=%d local_drops=%s states=%s'
          % (h.name, target, peer_drops, local_drops, states), flush=True)
    return (peer_drops >= 1 or local_drops) and h.wait_converged(target + 1)


def scenario_slow_round0_and_1_proposer(h):
    """Delay rounds 0 and 1 so round 2 must produce and finalize the height."""
    h.env['QSC_DEVNET_ROUND0_FIX'] = '1'
    h.env['QSC_DEVNET_ROUND0_GRACE'] = '2'
    h.start_cluster()
    base = h.common_tip
    target = base + 2
    print('[%s] restarting cluster to delay rounds 0 and 1 at #%d'
          % (h.name, target), flush=True)
    for idx in range(h.count):
        h.stop_node(idx)
    time.sleep(0.5)
    spec = '%d:4,%d:1:9' % (target, target)
    for idx in range(h.count):
        h.start_node(idx, 'ab', extra_env={
            'QSC_DEVNET_FAULT_SLOW_ROUND0': spec})
    h.wait_for(lambda s: all(isinstance(x.get('height'), int)
                             and x['height'] >= base + 1
                             and x.get('finalized', -1) >= base + 1 for x in s),
               h.timeout(120), 'restarted nodes did not settle at #%d' % (base + 1))
    time.sleep(2.0)
    states = h.wait_for(lambda s: all(isinstance(x.get('finalized'), int)
                                      and x['finalized'] >= target + 1 for x in s),
                        h.timeout(120),
                        'slow rounds 0 and 1 prevented finality past #%d' % target)
    time.sleep(4.0)
    logs = [read_log(path) for path in h.log_paths]
    peer_drops = sum(text.count('Dropping stale proposal') for text in logs)
    local_drops = any('Not broadcasting stale local proposal' in text
                      or 'Discarded stale local block' in text
                      for text in logs)
    print('[%s] slow rounds 0 and 1 #%d result: peer_drops=%d local_drops=%s states=%s'
          % (h.name, target, peer_drops, local_drops, states), flush=True)
    return (peer_drops >= 1 or local_drops) and h.wait_converged(target + 1)


def scenario_deadlock_split(h):
    """Make a real 2-2 precommit split, then heal and verify recovery."""
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    if not conflict:
        return False
    hashes = h.block_hashes_at(split)

    def side_hash(group):
        for block_hash, nodes in hashes.items():
            if set(nodes) & set(group):
                return block_hash
        return ''

    a_hash, b_hash = side_hash(a), side_hash(b)
    if not a_hash or not b_hash or a_hash == b_hash:
        return False
    print('[%s] locking both sides at #%d: %s=%s %s=%s'
          % (h.name, split, a, a_hash[:12], b, b_hash[:12]), flush=True)
    for idx in a + b:
        h.stop_node(idx)
    time.sleep(0.5)
    targets = {idx: a_hash for idx in a}
    targets.update({idx: b_hash for idx in b})
    for idx in a + b:
        h.start_node(idx, 'ab', extra_env={
            'QSC_DEVNET_FAULT_LOCK': '%d:%s' % (split, targets[idx])})
    h.wait_for(lambda s: all(isinstance(x.get('height'), int)
                             and x['height'] >= split for x in s),
               h.timeout(120), 'faulted split nodes did not come up')
    time.sleep(2.0)
    h.enable_all()
    return h.wait_converged(split + 1)


def scenario_short_partition_any(h):
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    h.wait_for(lambda s: any(x.get('height', 0) >= split for x in s),
               h.timeout(120), 'no side produced #%d' % split)
    time.sleep(0.5)
    hashes = h.block_hashes_at(split)
    h.enable_all()
    print('[%s] short partition healed at #%d hashes=%s'
          % (h.name, split, {k[:12]: sorted(v) for k, v in hashes.items()}), flush=True)
    time.sleep(1.0)
    heal_max = max(x.get('height', 0) for x in h.states())
    return h.wait_converged(max(split, heal_max) + 1)


def run_lock_losing(h, locked_count):
    """Lock ``locked_count`` nodes on the block that loses fork choice."""
    h.start_cluster()
    split = h.split_height
    a, b = balanced_groups(h.count)
    h.set_partition(a, b)
    conflict = wait_split(h, split, a, b)
    if not conflict:
        return False
    hashes = h.block_hashes_at(split)

    def side_hash(group):
        for block_hash, nodes in hashes.items():
            if set(nodes) & set(group):
                return block_hash
        return ''

    a_hash, b_hash = side_hash(a), side_hash(b)
    if not a_hash or not b_hash or a_hash == b_hash:
        return False
    if a_hash < b_hash:
        losing_hash, losing_side = a_hash, a
    else:
        losing_hash, losing_side = b_hash, b
    victims = list(losing_side)[:locked_count]
    if len(victims) < locked_count:
        return False
    print('[%s] locking nodes %s on losing #%d %s'
          % (h.name, victims, split, losing_hash[:12]), flush=True)
    for idx in victims:
        h.stop_node(idx)
    time.sleep(0.5)
    for idx in victims:
        h.start_node(idx, 'ab', extra_env={
            'QSC_DEVNET_FAULT_LOCK': '%d:%s' % (split, losing_hash)})
    h.wait_for(lambda s: all(isinstance(s[i].get('height'), int)
                             and s[i]['height'] >= split for i in victims),
               90, 'faulted nodes did not come up')
    time.sleep(2.0)
    h.enable_all()
    return h.wait_converged(split + 1)


def scenario_lock_losing(h):
    """Lock more than one third of stake on the block that loses fork choice."""
    return run_lock_losing(h, h.count // 3 + 1)


def scenario_lock_losing_one(h):
    """Lock one node, less than one third, on the block that loses fork choice."""
    return run_lock_losing(h, 1)


SCENARIOS = [('balanced', scenario_balanced),
             ('balanced_restart', scenario_balanced_restart),
             ('balanced_long', scenario_balanced_long),
             ('balanced_twice', scenario_balanced_twice),
             ('split_4_1', scenario_split_4_1),
             ('minority', scenario_minority),
             ('minority_restart', scenario_minority_restart),
             ('restart_voter', scenario_restart_voter_any),
             ('quorum_loss', scenario_quorum_loss),
             ('short_partition', scenario_short_partition_any),
             ('lock_losing', scenario_lock_losing),
             ('lock_losing_one', scenario_lock_losing_one),
             ('sync_after_outage', scenario_sync_after_outage),
             ('slow_round0', scenario_slow_round0_proposer),
             ('slow_round0_and_1', scenario_slow_round0_and_1_proposer),
             ('deadlock_split', scenario_deadlock_split)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', default=REPO)
    parser.add_argument('--scenario', default='all')
    parser.add_argument('--nodes', default='4')
    sub = parser.add_subparsers(dest='command')
    sub.add_parser('run')
    node = sub.add_parser('node')
    node.add_argument('--dir', required=True)
    node.add_argument('--address', required=True)
    args = parser.parse_args()
    if args.command == 'node':
        return run_node(args)
    if args.command in (None, 'run'):
        selected = SCENARIOS if args.scenario == 'all' else [
            (k, v) for k, v in SCENARIOS if k == args.scenario]
        if not selected:
            print('unknown scenario: %s' % args.scenario)
            return 1
        counts = [int(x) for x in str(args.nodes).split(',') if x.strip()]
        results = {}
        for count in counts:
            for name, func in selected:
                label = '%s n=%d' % (name, count)
                h = None
                try:
                    h = Harness(args.repo, name, count)
                    ok = bool(func(h))
                except Exception as exc:
                    traceback.print_exc()
                    print('[%s] ERROR: %s' % (label, exc), flush=True)
                    ok = False
                finally:
                    if h is not None:
                        h.close()
                results[label] = ok
                print('=== SCENARIO %s: %s ==='
                      % (label, 'PASS' if ok else 'FAIL'), flush=True)
        print('SUMMARY:', flush=True)
        for name, ok in results.items():
            print('  %s: %s' % (name, 'PASS' if ok else 'FAIL'), flush=True)
        return 0 if all(results.values()) else 1
    return 1


if __name__ == '__main__':
    sys.exit(main())
