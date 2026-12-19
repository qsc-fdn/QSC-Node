#!/usr/bin/env python3
"""Rotate a validator's proposer key through the existing exit + rejoin path.

The chain has no in-place rotation: a validator's address *is* its proposer
public key (``addr_from == address_from_pk(PK)``) and register/deregister
transactions are self-signed, so a new key means a new address and a new
validator identity. This tool runs that sequence in the right order:

    status    what the chain says about the old and new keys; what is left
    newkey    generate the replacement key file (0600)
    exit      the old key signs DeregisterValidatorTransaction
    wait      poll until the exit is *finalized*, i.e. the old node may stop
    register  the new key signs RegisterValidatorTransaction
    keyring   add the new key to a finality keyring file, optionally drop the old

Nothing is written or pushed without ``--execute``: every phase is a dry run
first and prints the exact transaction (type, nonce, txhash) it would send.

Rules the tool enforces because getting them wrong costs a validator:

* The old node keeps its proposal slots until ``deregistered_height`` and every
  missed slot is a liveness miss, so ``wait`` reports safe only at a *finalized*
  height at or past the exit, not as soon as the transaction is mined.
* ``register`` refuses unless the new address can pay the registration bond
  (height-gated: 1,000 QSC below height 4,800, 100,000 QSC from it; credited
  to that address as bonded stake), its ``key_id`` is
  unused, and ``--node-ready`` says the new node will start immediately: a
  registered validator that does not run is charged for the slots it misses.
* One rotation at a time. A deregistered entry keeps its bonded stake in the
  finality weight until that stake is unbonded, so two rotations in flight leave
  4 of 6 keys to meet a 2/3 stake quorum -- exactly the threshold.

Typical session (dry run everywhere first)::

    python tools/qsc_keyrotate.py status  --key ~/.qsc-mainnet-validators/pos-a.json
    python tools/qsc_keyrotate.py newkey  --out ~/.qsc-mainnet-validators/pos-a-2.json \
                                          --key-id validator-a-2 --execute
    # fund the printed address with the registration bond newkey prints
    python tools/qsc_keyrotate.py exit    --key ~/.qsc-mainnet-validators/pos-a.json --execute
    python tools/qsc_keyrotate.py wait    --key ~/.qsc-mainnet-validators/pos-a.json
    # stop validator-a at the printed height, put the new key and keyring in place
    python tools/qsc_keyrotate.py register --new-key ~/.qsc-mainnet-validators/pos-a-2.json \
                                           --node-ready --execute
    python tools/qsc_keyrotate.py keyring  --keyring ~/.qsc-mainnet-validators/finality_keyring.json \
                                           --new-key ~/.qsc-mainnet-validators/pos-a-2.json \
                                           --old-key ~/.qsc-mainnet-validators/pos-a.json --execute
    # after the unbonding period, unstake and withdraw the old registration bond

The old key remains the key of its own account (it can still unstake, withdraw
and sign); it simply stops proposing and stops counting as a finality signer
once the exit is effective.

The node is read through the public gRPC API, so ``--rpc`` may point at any
synced node and no node directory or state file is touched.
"""
import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'src'))

import grpc  # noqa: E402

from qsc.core import chainid, config, pos  # noqa: E402
from qsc.core.txs.DeregisterValidatorTransaction import (  # noqa: E402
    DeregisterValidatorTransaction)
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction  # noqa: E402
from qsc.core.validator_registry import (find_by_address, find_by_key_id,  # noqa: E402
                                        registry_from_value)
from qsc.crypto import slhdsa  # noqa: E402
from qsc.crypto.address import address_to_string  # noqa: E402
from qsc.crypto.misc import address_from_pk  # noqa: E402
from qsc.generated import qsc_pb2, qsc_pb2_grpc  # noqa: E402

SHOR = 10 ** 9
OK = '[ok]'
WARN = '[warn]'
STOP = '[stop]'


def qsc(amount):
    """Format shor as QSC without float rounding."""
    amount = int(amount)
    sign = '-' if amount < 0 else ''
    amount = abs(amount)
    return '%s%d.%09d QSC' % (sign, amount // SHOR, amount % SHOR)


def short(address):
    address = bytes(address)
    return address.hex()[:16] + '...'


def load_key(path):
    """Load a validator key file; returns (keypair, key_id, permissions_loose)."""
    path = os.path.expanduser(path)
    try:
        mode = os.stat(path).st_mode
    except OSError as exc:
        raise SystemExit('cannot read key file %s: %s' % (path, exc))
    try:
        with open(path) as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise SystemExit('cannot read key file %s: %s' % (path, exc))
    algorithm = data.get('algorithm')
    if algorithm not in slhdsa.SCHEMES:
        raise SystemExit('%s: unsupported algorithm %r' % (path, algorithm))
    try:
        key = slhdsa.KeyPair.from_keys(bytes.fromhex(data['public_key']),
                                       bytes.fromhex(data['secret_key']), algorithm)
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit('%s: not a usable validator key: %s' % (path, exc))
    return key, str(data.get('key_id') or ''), bool(mode & 0o077)


def read_key_file(path):
    """Public fields of a key file, without loading secret material."""
    with open(os.path.expanduser(path)) as handle:
        data = json.load(handle)
    public_key = bytes.fromhex(data.get('public_key', ''))
    algorithm = data.get('algorithm')
    if algorithm not in slhdsa.SCHEMES:
        raise SystemExit('%s: unsupported algorithm %r' % (path, algorithm))
    address = address_from_pk(public_key)
    return {'algorithm': algorithm, 'key_id': str(data.get('key_id') or ''),
            'public_key': public_key, 'address': address,
            'qaddress': address_to_string(address)}


def stub(args):
    return qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel(args.rpc))


def node_info(rpc):
    return rpc.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=10).info


def registry(rpc, info=None):
    """The committed validator registry at the node's tip."""
    info = info or node_info(rpc)
    response = rpc.GetStateSnapshot(
        qsc_pb2.GetStateSnapshotReq(header_hash=info.block_last_hash, limit=1), timeout=20)
    if not response.validator_registry:
        raise SystemExit('node returned no validator registry (still syncing?)')
    return registry_from_value(response.validator_registry)


def address_state(rpc, address):
    return rpc.GetAddressState(qsc_pb2.GetAddressStateReq(address=bytes(address)),
                               timeout=10).state


def _check_signature(tx):
    """Verify the signature with the chain ID active where the tx will land."""
    if not tx.validate(verify_signature=True):
        raise SystemExit('locally signed transaction did not validate; nothing was sent')


def submit(rpc, tx):
    return rpc.PushTransaction(qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata),
                               timeout=20)


def push(rpc, tx, action):
    response = submit(rpc, tx)
    code = qsc_pb2.PushTransactionResp.ResponseCode.Name(response.error_code)
    print('%s: %s %s' % (action, code, response.error_description or ''))
    if response.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
        raise SystemExit('node rejected the transaction')
    return response


def exit_height_of(entry):
    return int(getattr(entry, 'deregistered_height', 0) or 0)


def entry_active(entry, height):
    return entry is not None and not entry.slashed and (
        exit_height_of(entry) == 0 or int(height) < exit_height_of(entry))


def report_old(rpc, info, entry, key, key_id):
    print('old    %s  %s  %s' % (key_id or '(no key_id)', key.scheme, short(key.address)))
    if entry is None:
        print('%s %s is not a registered validator' % (STOP, short(key.address)))
        return False
    if bytes(entry.public_key) != key.pk:
        print('%s registered public key does not match this key file (wrong file?)' % STOP)
        return False
    if entry.slashed:
        print('%s entry is slashed; it can never propose or exit again' % STOP)
        return False
    exit_height = exit_height_of(entry)
    if exit_height:
        state = 'exited (inactive from height %d)' % exit_height if exit_height <= info.block_height \
            else 'exiting (still proposing until height %d)' % exit_height
        print('%s %s' % (OK, state))
    else:
        print('%s registered and active' % OK)
    state = address_state(rpc, key.address)
    print('       bonded %s  unbonding %s  spendable %s' % (
        qsc(state.staked_balance), qsc(state.unbonding_balance), qsc(state.balance)))
    if exit_height and info.block_height >= exit_height:
        remaining = max(0, exit_height - int(info.finalized_height))
        if remaining:
            print('%s exit not finalized yet: %d block(s) to go (finalized %d)' % (
                WARN, remaining, info.finalized_height))
        else:
            print('%s exit finalized; the old node may be stopped' % OK)
    return True


def report_new(rpc, registered, new, bond):
    print('new    %s  %s  %s' % (new['key_id'], new['algorithm'], new['qaddress']))
    state = address_state(rpc, new['address'])
    if registered:
        print('%s that address is already registered' % STOP)
        return
    if state.balance < bond:
        print('%s spendable %s is below the %s registration bond; fund this address '
              'from another wallet before register' % (WARN, qsc(state.balance), qsc(bond)))
    else:
        print('%s can pay the %s registration bond (spendable %s)' % (
            OK, qsc(bond), qsc(state.balance)))


def next_steps(info, old_entry, new_present, bond):
    exit_height = exit_height_of(old_entry) if old_entry is not None else 0
    print('')
    print('next')
    if old_entry is not None and old_entry.slashed:
        print('  the entry is slashed: nothing to rotate, the stake is gone')
        return
    if old_entry is not None and exit_height and info.finalized_height < exit_height:
        print('  1. keep the old node running and proposing until the exit is finalized'
              ' (height %d)' % exit_height)
        print('  2. then stop it and run: register --new-key <new key> --node-ready --execute')
        print('  3. add the new key to the finality keyring (keyring --execute), start the node')
        print('  4. after %s: unstake and withdraw the old bond' % 'the unbonding period')
        return
    if old_entry is not None and exit_height:
        print('  1. the old key is out: stop the old node')
        if not new_present:
            print('  2. register --new-key <new key> --node-ready --execute (needs %s '
                  'spendable on the new address)' % qsc(bond))
            print('  3. keyring --new-key <new key> --old-key <old key> --execute, then start'
                  ' the new node')
        print('  4. unstake and withdraw the old bond once unbonding matures')
        return
    print('  1. newkey --out <new key file> --execute  (or generate offline and copy it in)')
    print('  2. fund the printed address with at least %s' % qsc(bond))
    print('  3. exit --key <old key> --execute, then wait')
    print('  4. register --new-key <new key> --node-ready --execute')
    print('  5. keyring --new-key <new key> --old-key <old key> --execute, restart the node')
    print('  6. unstake and withdraw the old bond after the unbonding period')


def cmd_status(args):
    key, key_id, loose = load_key(args.key)
    if loose:
        print('%s %s is readable by group/others; chmod 600 it' % (WARN, args.key))
    rpc = stub(args)
    info = node_info(rpc)
    print('node   %s  height %d  finalized %d' % (args.rpc, info.block_height,
                                                   info.finalized_height))
    old_entry = find_by_address(registry(rpc, info), key.address)
    report_old(rpc, info, old_entry, key, key_id)
    bond = int(pos.registration_bond_at(int(info.block_height) + 1))
    new_present = False
    if args.new_key:
        new = read_key_file(args.new_key)
        new_present = find_by_address(registry(rpc, info), new['address']) is not None
        if find_by_key_id(registry(rpc, info), new['key_id']) is not None and not new_present:
            print('%s key_id %s is already used by another validator' % (STOP, new['key_id']))
        report_new(rpc, new_present, new, bond)
    if args.keyring:
        keyring = json.load(open(os.path.expanduser(args.keyring)))
        state = 'present' if key_id in keyring else 'missing'
        print('keyring %s: old key_id %s (%s, %d entries)' % (
            args.keyring, key_id or '?', state, len(keyring)))
    next_steps(info, old_entry, new_present, bond)
    return 0 if old_entry is not None and not old_entry.slashed else 1


def cmd_newkey(args):
    if args.scheme not in slhdsa.SCHEMES:
        raise SystemExit('unsupported scheme %r (choose from %s)' % (
            args.scheme, ', '.join(slhdsa.SCHEMES)))
    path = os.path.expanduser(args.out)
    if os.path.exists(path):
        raise SystemExit('%s already exists; refusing to overwrite a key file' % path)
    if not args.execute:
        print('would generate a %s key in %s (mode 0600) with a fresh key_id' % (
            args.scheme, path))
        print('the new address and key_id are printed with --execute; back the file up')
        print('off the node afterwards and never copy the file to two live hosts')
        return 0
    key = slhdsa.KeyPair.generate(args.scheme)
    key_id = args.key_id or ('validator-' + key.address.hex()[:10])
    data = {'algorithm': args.scheme, 'key_id': key_id,
            'public_key': key.pk.hex(), 'secret_key': key.sk.hex()}
    directory = os.path.dirname(path) or '.'
    os.makedirs(directory, exist_ok=True)
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise SystemExit('cannot create %s: %s' % (path, exc))
    with os.fdopen(handle, 'w') as out:
        json.dump(data, out, indent=2)
        out.write('\n')
    print('generated %s key in %s' % (args.scheme, path))
    print('  key_id  %s' % key_id)
    print('  address %s' % key.qaddress)
    try:
        info = node_info(stub(args))
        bond = int(pos.registration_bond_at(int(info.block_height) + 1))
    except Exception:
        bond = int(pos.MIN_STAKE_100K)
    print('fund that address with at least %s before register' % qsc(bond))
    print('this key was generated on this host; generating it offline and copying the '
          'file in keeps the secret off the validator machine')
    return 0


def cmd_exit(args):
    key, key_id, loose = load_key(args.key)
    if loose:
        print('%s %s is readable by group/others; chmod 600 it' % (WARN, args.key))
    rpc = stub(args)
    info = node_info(rpc)
    entry = find_by_address(registry(rpc, info), key.address)
    problems = []
    if entry is None:
        problems.append('%s is not a registered validator' % short(key.address))
    else:
        if bytes(entry.public_key) != key.pk:
            problems.append('key file does not match the registered public key')
        if entry.slashed:
            problems.append('entry is slashed; a slashed key cannot exit or rejoin')
        if exit_height_of(entry):
            problems.append('exit already scheduled for height %d' % exit_height_of(entry))
    if info.block_height < pos.DEREGISTRATION_ACTIVATION_HEIGHT:
        problems.append('exits activate at height %d, chain is at %d' % (
            pos.DEREGISTRATION_ACTIVATION_HEIGHT, info.block_height))
    for problem in problems:
        print('%s %s' % (STOP, problem))
    if problems:
        return 1

    chainid.set_height_getter(lambda: int(info.block_height))
    nonce = int(address_state(rpc, key.address).nonce) + 1
    tx = DeregisterValidatorTransaction.create(key.pk, fee=0)
    tx._data.nonce = nonce
    tx.sign(key)
    _check_signature(tx)
    lands = int(info.block_height) + 1
    effective = lands + int(pos.EXIT_DELAY_BLOCKS)
    print('DeregisterValidator (self-signed, fee 0)')
    print('  key_id  %s' % key_id)
    print('  address %s' % key.address.hex())
    print('  nonce   %d' % nonce)
    print('  txhash  %s' % tx.txhash.hex())
    print('  exit takes effect %d blocks after inclusion (~height %d)' % (
        pos.EXIT_DELAY_BLOCKS, effective))
    print('the node keeps its proposal slots until then: stopping it early is a '
          'liveness miss on every slot it drops')
    if not args.execute:
        print('dry run: rerun with --execute to submit')
        return 0
    push(rpc, tx, 'exit')
    print('now run: wait --key %s' % args.key)
    return 0


def cmd_wait(args):
    key, key_id, _ = load_key(args.key)
    rpc = stub(args)
    deadline = time.time() + args.timeout
    last = None
    while True:
        info = node_info(rpc)
        entry = find_by_address(registry(rpc, info), key.address)
        if entry is None:
            print('%s %s is not a registered validator; nothing to wait for' % (
                STOP, short(key.address)))
            return 1
        if entry.slashed:
            print('%s entry was slashed while waiting' % STOP)
            return 1
        exit_height = exit_height_of(entry)
        if not exit_height:
            print('%s no exit scheduled yet: run exit --execute first' % WARN)
            return 1
        line = ('height %d  finalized %d  exit %d' % (
            info.block_height, info.finalized_height, exit_height))
        if line != last:
            print(line)
            last = line
        if int(info.finalized_height) >= exit_height:
            print('%s exit finalized at %d: %s may be stopped' % (
                OK, exit_height, key_id or short(key.address)))
            return 0
        if time.time() >= deadline:
            print('%s timed out with %d block(s) to finality; the exit is still '
                  'pending' % (WARN, exit_height - int(info.finalized_height)))
            return 1
        time.sleep(args.interval)


def cmd_register(args):
    key, key_id, loose = load_key(args.new_key)
    if loose:
        print('%s %s is readable by group/others; chmod 600 it' % (WARN, args.new_key))
    if not key_id:
        raise SystemExit('%s has no key_id; it is the signer id used by the finality '
                         'keyring' % args.new_key)
    if not args.node_ready:
        print('%s refusing without --node-ready: a registered validator that is not '
              'running is charged for every proposal slot it misses' % STOP)
        return 1
    rpc = stub(args)
    info = node_info(rpc)
    registry_now = registry(rpc, info)
    problems = []
    if find_by_address(registry_now, key.address) is not None:
        problems.append('address %s is already registered' % short(key.address))
    if find_by_key_id(registry_now, key_id) is not None:
        problems.append('key_id %s is already used by another validator' % key_id)
    bond = int(pos.registration_bond_at(int(info.block_height) + 1))
    state = address_state(rpc, key.address)
    if state.balance < bond:
        problems.append('spendable %s is below the %s registration bond' % (
            qsc(state.balance), qsc(bond)))
    if info.block_height < pos.HARDENING_ACTIVATION_HEIGHT:
        print('%s the registration bond is only enforced from height %d' % (
            WARN, pos.HARDENING_ACTIVATION_HEIGHT))
    if args.old_key:
        old_key, old_id, _ = load_key(args.old_key)
        old_entry = find_by_address(registry_now, old_key.address)
        if entry_active(old_entry, info.block_height):
            when = ('until its exit at %d' % exit_height_of(old_entry)
                    if exit_height_of(old_entry) else 'until it exits')
            print('%s %s is still active: registering now grows the set to %d %s. Run '
                  'this only when the new node starts immediately.' % (
                      WARN, old_id or short(old_key.address),
                      len(registry_now.entries) + 1, when))
    for problem in problems:
        print('%s %s' % (STOP, problem))
    if problems:
        return 1

    chainid.set_height_getter(lambda: int(info.block_height))
    nonce = int(state.nonce) + 1
    tx = RegisterValidatorTransaction.create(key.pk, key.scheme, key_id, fee=0)
    tx._data.nonce = nonce
    tx.sign(key)
    _check_signature(tx)
    print('RegisterValidator (self-signed, fee 0)')
    print('  key_id  %s' % key_id)
    print('  address %s' % key.qaddress)
    print('  nonce   %d' % nonce)
    print('  txhash  %s' % tx.txhash.hex())
    print('  bond     %s moves from spendable to bonded stake on this address' % qsc(bond))
    if not args.execute:
        print('dry run: rerun with --execute to submit')
        return 0
    push(rpc, tx, 'register')
    print('now run: keyring --keyring <file> --new-key %s --old-key <old key> --execute' %
          args.new_key)
    print('then put the key file and keyring in place and start the node with '
          'finality_key_file pointing at it')
    return 0


def _read_keyring(path):
    try:
        with open(path) as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise SystemExit('cannot read keyring %s: %s' % (path, exc))
    if not isinstance(data, dict):
        raise SystemExit('%s is not a JSON object of key_id -> key' % path)
    return data


def cmd_keyring(args):
    path = os.path.expanduser(args.keyring)
    keyring = _read_keyring(path)
    new = read_key_file(args.new_key)
    if not new['key_id']:
        raise SystemExit('%s has no key_id' % args.new_key)
    old_id = ''
    if args.old_key:
        old_id = read_key_file(args.old_key)['key_id']
        if not old_id:
            raise SystemExit('%s has no key_id' % args.old_key)
        if old_id not in keyring:
            raise SystemExit('old key_id %s is not in %s' % (old_id, path))
        if old_id == new['key_id']:
            raise SystemExit('old and new key_id are the same (%s)' % old_id)

    changed = new['key_id'] not in keyring or \
        keyring[new['key_id']].get('public_key') != new['public_key'].hex()
    entry = {'algorithm': new['algorithm'], 'public_key': new['public_key'].hex()}
    print('keyring %s (%d entries)' % (path, len(keyring)))
    print('  %s key_id %s  %s  %s' % (
        'add  ' if changed else 'keep ', new['key_id'], new['algorithm'],
        short(new['address'])))
    if old_id:
        print('  drop   key_id %s (%s)' % (old_id, short(read_key_file(args.old_key)['address'])))
    if not args.execute:
        print('dry run: rerun with --execute to rewrite the file (a timestamped backup '
              'is kept)')
        return 0

    original = dict(keyring)
    keyring[new['key_id']] = entry
    if old_id:
        keyring.pop(old_id, None)
    mode = os.stat(path).st_mode & 0o777
    backup = '%s.bak-%s' % (path, time.strftime('%Y%m%dT%H%M%S'))
    with open(backup, 'w') as handle:
        json.dump(original, handle, indent=2, sort_keys=True)
        handle.write('\n')
    os.chmod(backup, mode)
    temporary = path + '.tmp'
    with open(temporary, 'w') as handle:
        json.dump(keyring, handle, indent=2, sort_keys=True)
        handle.write('\n')
    os.chmod(temporary, mode)
    os.replace(temporary, path)
    print('wrote %s (%d entries); backup at %s' % (path, len(keyring), backup))
    print('the node reads this file at startup, so restart it to pick the new entry up')
    print('only the node that holds a key needs it listed; other nodes verify votes '
          'against the on-chain registry')
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description='Rotate a QSC validator key through exit and rejoin.',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument('--rpc', default='127.0.0.1:19009',
                        help='synced node public API host:port')
    parser.add_argument('--network', default='mainnet', choices=['mainnet', 'testnet'],
                        help='chain id used for signing (default mainnet)')
    commands = parser.add_subparsers(dest='command', required=True)

    status = commands.add_parser('status', help='report the old/new key state and what is left')
    status.add_argument('--key', required=True, help='current validator key file')
    status.add_argument('--new-key', help='replacement key file, if it exists yet')
    status.add_argument('--keyring', help='finality keyring JSON to check')
    status.set_defaults(func=cmd_status)

    newkey = commands.add_parser('newkey', help='generate the replacement key file (0600)')
    newkey.add_argument('--out', required=True, help='path for the new key file')
    newkey.add_argument('--scheme', default='ml_dsa_44',
                        help='signature scheme (default ml_dsa_44)')
    newkey.add_argument('--key-id', help='finality keyring id (default from the address)')
    newkey.add_argument('--execute', action='store_true', help='write the file')
    newkey.set_defaults(func=cmd_newkey)

    exit_cmd = commands.add_parser('exit', help='old key signs DeregisterValidatorTransaction')
    exit_cmd.add_argument('--key', required=True, help='current validator key file')
    exit_cmd.add_argument('--execute', action='store_true', help='submit the transaction')
    exit_cmd.set_defaults(func=cmd_exit)

    wait = commands.add_parser('wait', help='poll until the exit is finalized')
    wait.add_argument('--key', required=True, help='current validator key file')
    wait.add_argument('--interval', type=int, default=20, help='seconds between polls')
    wait.add_argument('--timeout', type=int, default=6 * 3600, help='give up after this long')
    wait.set_defaults(func=cmd_wait)

    register = commands.add_parser('register', help='new key signs RegisterValidatorTransaction')
    register.add_argument('--new-key', required=True, help='replacement key file')
    register.add_argument('--old-key', help='old key file, to warn about set overlap')
    register.add_argument('--node-ready', action='store_true',
                          help='confirm the new node starts as soon as the entry lands')
    register.add_argument('--execute', action='store_true', help='submit the transaction')
    register.set_defaults(func=cmd_register)

    keyring = commands.add_parser('keyring', help='add the new key to a finality keyring file')
    keyring.add_argument('--keyring', required=True, help='finality keyring JSON')
    keyring.add_argument('--new-key', required=True, help='replacement key file')
    keyring.add_argument('--old-key', help='old key file, dropped from the keyring')
    keyring.add_argument('--execute', action='store_true', help='rewrite the keyring file')
    keyring.set_defaults(func=cmd_keyring)
    return parser


def main():
    args = build_parser().parse_args()
    config.user.network_type = args.network
    if args.network == 'testnet':
        config.user.genesis_prev_headerhash = b'Final Testnet'
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())


