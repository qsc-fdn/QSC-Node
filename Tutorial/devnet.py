#!/usr/bin/env python3
"""Self-contained QSC devnet used by the tutorials in this folder.

The packaged mainnet chain is a three-validator network (validator-a,
validator-e, validator-f) whose signing keys belong to the foundation, so a
newcomer cannot use it to mine or stake. This helper builds a throwaway
single-validator chain in a local directory (``--dir``) that behaves exactly
like mainnet -- signed headers, finality certificates, two-mode rewards,
bonded staking -- but whose keys are generated on the spot.

Coins have no value. None of this touches a real network.

Typical use from the tutorials::

    python Tutorial/devnet.py init --dir /content/qsc-devnet
    python Tutorial/devnet.py run  --dir /content/qsc-devnet      # foreground node
    python Tutorial/devnet.py status --dir /content/qsc-devnet
    python Tutorial/devnet.py addr   --dir /content/qsc-devnet --address <hex>

``init`` writes four things into the directory: the validator key
(``pos-validator.json``), the chain's ``genesis.yml`` (with the validator
pre-staked at MIN_STAKE), the finality keyring, and ``config.yml``.
"""
import argparse
import base64
import json
import os
import stat
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

SHOR = 10 ** 9                      # 1 QSC
MIN_STAKE = 1_000 * SHOR            # protocol bond (pos.MIN_STAKE)
CHAIN_NAME = b'QSC Tutorial Devnet'
KEY_ID = 'validator-tutorial'
DEFAULT_RPC = '127.0.0.1:19009'
DEFAULT_TX_FEE = 0                   # fees are optional on QSC


# --------------------------------------------------------------------------- #
# Keys and chain identity
# --------------------------------------------------------------------------- #
def new_key(scheme='ml_dsa_44'):
    from qsc.crypto import slhdsa
    return slhdsa.KeyPair.generate(scheme)


def write_key_file(path, key, key_id, mode=0o600):
    """Write one signing key. ``pos``/``finality`` refuse group-readable keys."""
    payload = {'key_id': key_id,
               'algorithm': key.scheme,
               'public_key': key.pk.hex(),
               'secret_key': key.sk.hex()}
    tmp = path + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w') as handle:
        json.dump(payload, handle, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_key(path):
    from qsc.crypto import slhdsa
    with open(path) as handle:
        data = json.load(handle)
    return slhdsa.KeyPair.from_keys(bytes.fromhex(data['public_key']),
                                    bytes.fromhex(data['secret_key']),
                                    data['algorithm'])


def validator_record(key, key_id=KEY_ID):
    return {'key_id': key_id, 'algorithm': key.scheme, 'public_key': key.pk.hex()}


def read_meta(directory):
    with open(os.path.join(directory, 'devnet.json')) as handle:
        return json.load(handle)


def addr_bytes(text):
    """Address bytes from ``Q<hex>``, ``0x<hex>`` or bare hex.

    ``qsc-cli`` prints addresses with a leading ``Q``; the API and key files
    use the 64 raw bytes.
    """
    text = str(text).strip()
    if text[:1] in ('Q', 'q'):
        text = text[1:]
    elif text[:2].lower() == '0x':
        text = text[2:]
    text = text[:128]
    address = bytes.fromhex(text)
    if len(address) != 64:
        raise ValueError('address must be 64 bytes, got %d' % len(address))
    return address


def prepare_signing(directory):
    """Make in-process signing use this devnet's genesis, not the packaged one.

    The chain ID that transactions, proposer headers and votes commit to is
    derived from the genesis block the process loads (``chainid.py``). Tooling
    that signs outside a running node therefore has to point the loader at the
    devnet directory before the first ``GenesisBlock()`` call.
    """
    from qsc.core import config
    from qsc.core.GenesisBlock import GenesisBlock
    directory = os.path.abspath(directory)
    config.user.qsc_dir = directory
    config.user.network_type = 'mainnet'   # no '-testnet' suffix on --qscdir
    GenesisBlock.reset()
    GenesisBlock.allow_custom_genesis(True)
    return GenesisBlock()


# --------------------------------------------------------------------------- #
# Genesis, config and keyring
# --------------------------------------------------------------------------- #
def _build_genesis(validator, bond_shor, chain_name=CHAIN_NAME):
    from qsc.core import config
    from qsc.core.Block import Block
    from qsc.core.genesis_state import compute_genesis_state_root

    # The registry is committed by the genesis state root, so the same records
    # must be in config.yml (see ``_write_config``).
    config.user.pos_validators = [validator_record(validator)]

    block = Block.create(config.dev,
                         block_number=0,
                         prev_headerhash=chain_name,
                         prev_timestamp=int(time.time()),
                         transactions=[],
                         miner_address=validator.address,
                         seed_height=None,
                         seed_hash=None)

    # The 32-byte zero account holds the max supply; the genesis coinbase
    # debits it and pays the treasury (here: the validator, the faucet).
    block._data.ClearField('genesis_balance')
    # The max-supply account funds both the staked bond and the treasury.
    max_supply = block._data.genesis_balance.add()
    max_supply.address = b'\x00' * 32
    max_supply.balance = int(config.dev.max_coin_supply * config.dev.shor_per_quanta) - int(bond_shor)

    staked = block._data.genesis_balance.add()
    staked.address = bytes(validator.address)
    staked.balance = 0
    staked.staked_balance = int(bond_shor)

    block.set_state_root(config.dev, compute_genesis_state_root(block))
    return block


def _write_genesis_yaml(path, block):
    import simplejson
    import yaml
    from google.protobuf.json_format import MessageToJson
    data = simplejson.loads(MessageToJson(block.pbdata))
    with open(path, 'w') as handle:
        yaml.safe_dump(data, handle, sort_keys=False)


def _write_config(directory, key_path, keyring_path, block_interval, base_port):
    import yaml
    cfg = {
        'p2p_local_port': int(base_port),
        'p2p_public_port': int(base_port),
        'peer_list': [],
        'enable_peer_discovery': False,

        'public_api_enabled': True,
        'public_api_host': '127.0.0.1',
        'public_api_port': int(base_port) + 8,
        'admin_api_enabled': False,
        'mining_api_enabled': False,
        'debug_api_enabled': False,

        # Proof-of-stake production. ``pos_validators`` must match the records
        # the genesis state root committed, or the node computes a different
        # state root and refuses every block.
        'pos_enabled': True,
        'pos_proposer_id': KEY_ID,
        'pos_proposer_key': key_path,
        'pos_block_interval': int(block_interval),
        'pos_validators': [validator_record(load_key(key_path))],

        # Finality: the node signs votes with the same key and checks peers'
        # votes against the keyring.
        'finality_key_file': key_path,
        'finality_keyring_file': keyring_path,

                'state_root_retention_blocks': 200,
        'state_prune_interval_blocks': 100,
        'prune_state_history_on_load': True,
    }
    with open(os.path.join(directory, 'config.yml'), 'w') as handle:
        yaml.safe_dump(cfg, handle, sort_keys=False)


def init(directory, bond=1_000.0, block_interval=3, base_port=19001, force=False):
    """Create (or reuse) a one-validator devnet and return its metadata."""
    directory = os.path.abspath(os.path.expanduser(str(directory)))
    os.makedirs(directory, exist_ok=True)
    if os.path.exists(os.path.join(directory, 'genesis.yml')) and not force:
        return read_meta(directory)

    key = new_key()
    key_path = os.path.join(directory, 'pos-validator.json')
    write_key_file(key_path, key, KEY_ID)

    keyring_path = os.path.join(directory, 'finality_keyring.json')
    keyring = {KEY_ID: {'algorithm': key.scheme, 'public_key': key.pk.hex()}}
    with open(keyring_path, 'w') as handle:
        json.dump(keyring, handle, indent=2)

    bond_shor = int(bond * SHOR)
    if bond_shor < MIN_STAKE:
        bond_shor = MIN_STAKE

    prepare_signing(directory)
    block = _build_genesis(key, bond_shor)
    _write_genesis_yaml(os.path.join(directory, 'genesis.yml'), block)
    base_port = int(base_port)
    _write_config(directory, key_path, keyring_path, block_interval, base_port)

    meta = {'directory': directory,
            'key': key_path,
            'keyring': keyring_path,
            'key_id': KEY_ID,
            'address': key.address.hex(),
            'staked': bond_shor,
            'block_interval': int(block_interval),
            'p2p_port': base_port,
            'genesis_hash': base64.b64encode(block.headerhash).decode(),
            'rpc': '127.0.0.1:%d' % (base_port + 8)}
    with open(os.path.join(directory, 'devnet.json'), 'w') as handle:
        json.dump(meta, handle, indent=2)
    return meta


def start_node(directory, mining_address=None, log_path=None, loglevel='INFO'):
    """Run the node in a child process; the caller owns the returned Popen."""
    import subprocess
    cmd = [sys.executable, os.path.abspath(__file__), 'run', '--dir', directory,
           '--mining', '--loglevel', loglevel]
    if mining_address:
        cmd += ['--mining-address', str(mining_address)]
    handle = open(log_path, 'a') if log_path else subprocess.DEVNULL
    return subprocess.Popen(cmd, stdout=handle, stderr=subprocess.STDOUT,
                            start_new_session=True)


def stop_node(proc, timeout=20):
    """Stop a node started by ``start_node`` and report whether it exited."""
    if proc is None:
        return True
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
        proc.wait(timeout=timeout)
    return proc.poll() is not None


def cmd_init(args):
    meta = init(args.dir, bond=args.bond, block_interval=args.block_interval,
                base_port=args.base_port, force=args.force)
    print('devnet ready: %s' % meta['directory'])
    print('  validator   %s (%s, %s)' % (meta['key_id'], load_key(meta['key']).scheme,
                                        address_q(bytes.fromhex(meta['address']))))
    print('  address hex %s' % meta['address'])
    print('  bond        %.2f QSC (MIN_STAKE=%.0f)' % (meta['staked'] / SHOR, MIN_STAKE / SHOR))
    print('  genesis     %s' % meta['genesis_hash'])
    print('  interval    %ds' % meta['block_interval'])
    print('  api         %s' % meta['rpc'])
    return 0


def address_q(address):
    """Human-readable address: the 64 address bytes as hex."""
    return address.hex()


def cmd_keygen(args):
    """Create a signing key file (an account you can fund, stake or delegate)."""
    path = os.path.abspath(os.path.expanduser(args.out))
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    key = new_key()
    write_key_file(path, key, args.key_id)
    print('key         %s (%s)' % (path, key.scheme))
    print('key_id      %s' % args.key_id)
    print('address     %s' % address_q(key.address))
    print('address hex %s' % key.address.hex())
    return 0


# --------------------------------------------------------------------------- #
# Node process and read-only queries
# --------------------------------------------------------------------------- #
def cmd_run(args):
    """Start the devnet node in this process (foreground, Ctrl-C to stop)."""
    from qsc.core.GenesisBlock import GenesisBlock
    import qsc.main as node

    directory = os.path.abspath(os.path.expanduser(args.dir))
    meta = read_meta(directory)
    GenesisBlock.allow_custom_genesis(True)

    argv = [sys.argv[0], '--qscdir', directory, '--network-type', 'mainnet']
    if args.mining or args.mining_address:
        argv.append('--mining')
        reward = addr_bytes(args.mining_address or meta['address'])
        # main() parses this as "Q" + hex, the historic QRL address spelling.
        argv += ['--miningAddress', 'Q' + reward.hex()]
    if args.loglevel:
        argv += ['--loglevel', args.loglevel]
    sys.argv = argv
    print('starting node: %s' % ' '.join(argv[1:]))
    return 0 if node.main() is not False else 1


def _stub(rpc):
    import grpc
    from qsc.generated import qsc_pb2_grpc
    return qsc_pb2_grpc.PublicAPIStub(grpc.insecure_channel(rpc))


def status(directory=None, rpc=DEFAULT_RPC):
    """Node height/finality, as a plain dict."""
    from qsc.generated import qsc_pb2
    resp = _stub(rpc).GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=5)
    info = resp.info
    return {'state': qsc_pb2.NodeInfo.State.Name(info.state),
            'height': int(info.block_height),
            'finalized_height': int(info.finalized_height),
            'connections': int(info.num_connections),
            'network': info.network_id,
            'version': info.version}


def wait_for_height(height, rpc=DEFAULT_RPC, timeout=120.0):
    """Block until the node reports at least ``height`` (or raise TimeoutError)."""
    deadline = time.time() + float(timeout)
    last = None
    while time.time() < deadline:
        try:
            last = status(rpc=rpc)
            if last['height'] >= int(height):
                return last
        except Exception:
            pass
        time.sleep(1.0)
    raise TimeoutError('height %s not reached; last state: %s' % (height, last))


def address_state(address_hex, rpc=DEFAULT_RPC):
    """Spendable balance, nonce and bonded stake for one address."""
    from qsc.generated import qsc_pb2
    stub = _stub(rpc)
    address = addr_bytes(address_hex)
    resp = stub.GetAddressState(qsc_pb2.GetAddressStateReq(address=address), timeout=5)
    state = resp.state
    info = stub.GetStakingInfo(qsc_pb2.GetStakingInfoReq(address=address), timeout=5)
    return {'balance_qsc': state.balance / SHOR,
            'balance_shor': int(state.balance),
            'staked_qsc': int(state.staked_balance) / SHOR,
            'unbonding_qsc': int(state.unbonding_balance) / SHOR,
            'unbonding_height': int(state.unbonding_height),
            'nonce': int(state.nonce),
            'pending_reward_qsc': int(info.pending_reward) / SHOR,
            'pending_reward_shor': int(info.pending_reward),
            'min_stake_qsc': int(info.min_stake) / SHOR,
            'finalized_height': int(info.finalized_height)}


def rpc_for(args):
    """``--rpc`` if given, else the endpoint recorded by ``init``."""
    if getattr(args, 'rpc', None):
        return args.rpc
    directory = getattr(args, 'dir', None)
    if directory:
        try:
            return read_meta(os.path.abspath(os.path.expanduser(directory)))['rpc']
        except OSError:
            pass
    return DEFAULT_RPC


def cmd_status(args):
    print(json.dumps(status(rpc=rpc_for(args)), indent=2))
    return 0


def cmd_addr(args):
    print(json.dumps(address_state(args.address, rpc=rpc_for(args)), indent=2))
    return 0


# --------------------------------------------------------------------------- #
# Signed transactions (the shipped tools sign mainnet/testnet keys only)
# --------------------------------------------------------------------------- #
OK_CODES = ('SUBMITTED', 'OK', 'OKAY', 'SUCCESS')


def _push(tx, rpc):
    from qsc.generated import qsc_pb2
    resp = _stub(rpc).PushTransaction(
        qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), timeout=15)
    code = qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code)
    return code, resp.error_description


def _next_nonce(address, rpc):
    from qsc.generated import qsc_pb2
    state = _stub(rpc).GetAddressState(qsc_pb2.GetAddressStateReq(address=address),
                                       timeout=5).state
    return int(state.nonce) + 1


def send(directory, key_path, to_hex, amount_qsc, fee_qsc=0.0, rpc=DEFAULT_RPC):
    """Transfer QSC from an ML-DSA/SLH-DSA key to one address."""
    from qsc.core.txs.TransferTransaction import TransferTransaction
    prepare_signing(directory)
    key = load_key(key_path)
    tx = TransferTransaction.create(addrs_to=[addr_bytes(to_hex)],
                                    amounts=[int(round(amount_qsc * SHOR))],
                                    message_data=None,
                                    fee=int(round(fee_qsc * SHOR)),
                                    public_key=key.pk)
    tx._data.nonce = _next_nonce(key.address, rpc)
    tx.sign(key)
    return _push(tx, rpc)


def wallet_send(directory, wallet_path, to_hex, amount_qsc, index=0, fee_qsc=0.0,
                rpc=DEFAULT_RPC):
    """Transfer QSC from a ``qsc-cli`` wallet.

    ``qsc-cli tx_transfer`` derives the signing chain ID from the genesis in
    the default data directory, which is the packaged mainnet chain -- a devnet
    signature made that way is rejected. This loads the devnet genesis first.
    """
    from qsc.core.Wallet import Wallet
    from qsc.core.txs.TransferTransaction import TransferTransaction
    prepare_signing(directory)
    wallet_path = os.path.expanduser(wallet_path)
    if os.path.isdir(wallet_path):
        wallet_path = os.path.join(wallet_path, 'wallet.json')
    wallet = Wallet(wallet_path=wallet_path)
    key = wallet.get_key_by_index(int(index))
    tx = TransferTransaction.create(addrs_to=[addr_bytes(to_hex)],
                                    amounts=[int(round(amount_qsc * SHOR))],
                                    message_data=b'',
                                    fee=int(round(fee_qsc * SHOR)),
                                    public_key=key.pk)
    tx._data.nonce = _next_nonce(key.address, rpc)
    tx.sign(key)
    return _push(tx, rpc)


def delegate(directory, key_path, validator_hex, amount_qsc, fee_qsc=0.0,
             rpc=DEFAULT_RPC):
    """Back a registered validator with stake you own (delegation)."""
    from qsc.core.txs.DelegateTransaction import DelegateTransaction
    prepare_signing(directory)
    key = load_key(key_path)
    tx = DelegateTransaction.create(public_key=key.pk,
                                    validator=addr_bytes(validator_hex),
                                    amount=int(round(amount_qsc * SHOR)),
                                    fee=int(round(fee_qsc * SHOR)))
    tx._data.nonce = _next_nonce(key.address, rpc)
    tx.sign(key)
    return _push(tx, rpc)


def undelegate(directory, key_path, validator_hex, amount_qsc, fee_qsc=0.0,
               rpc=DEFAULT_RPC):
    """Take delegated stake back: it enters the unbonding queue, then withdraw."""
    from qsc.core.txs.UndelegateTransaction import UndelegateTransaction
    prepare_signing(directory)
    key = load_key(key_path)
    tx = UndelegateTransaction.create(public_key=key.pk,
                                      validator=addr_bytes(validator_hex),
                                      amount=int(round(amount_qsc * SHOR)),
                                      fee=int(round(fee_qsc * SHOR)))
    tx._data.nonce = _next_nonce(key.address, rpc)
    tx.sign(key)
    return _push(tx, rpc)


def withdraw_stake(directory, key_path, amount_qsc, fee_qsc=0.0, rpc=DEFAULT_RPC):
    """Move matured unbonding stake into the spendable balance."""
    from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
    prepare_signing(directory)
    key = load_key(key_path)
    tx = WithdrawStakeTransaction.create(public_key=key.pk,
                                         amount=int(round(amount_qsc * SHOR)),
                                         fee=int(round(fee_qsc * SHOR)))
    tx._data.nonce = _next_nonce(key.address, rpc)
    tx.sign(key)
    return _push(tx, rpc)


def cmd_send(args):
    code, detail = send(args.dir, args.key, args.to, args.amount,
                        fee_qsc=args.fee, rpc=rpc_for(args))
    print('push: %s (%s)' % (code, detail))
    return 0 if code in OK_CODES else 1


def cmd_wallet_send(args):
    code, detail = wallet_send(args.dir, args.wallet_dir, args.to, args.amount,
                               index=args.index, fee_qsc=args.fee, rpc=rpc_for(args))
    print('push: %s (%s)' % (code, detail))
    return 0 if code in OK_CODES else 1


def cmd_delegate(args):
    meta = read_meta(os.path.abspath(os.path.expanduser(args.dir)))
    validator = args.validator or meta['address']
    code, detail = delegate(args.dir, args.key, validator, args.amount,
                            fee_qsc=args.fee, rpc=rpc_for(args))
    print('push: %s (%s)' % (code, detail))
    return 0 if code in OK_CODES else 1


def cmd_undelegate(args):
    meta = read_meta(os.path.abspath(os.path.expanduser(args.dir)))
    validator = args.validator or meta['address']
    code, detail = undelegate(args.dir, args.key, validator, args.amount,
                              fee_qsc=args.fee, rpc=rpc_for(args))
    print('push: %s (%s)' % (code, detail))
    return 0 if code in OK_CODES else 1


def cmd_withdraw_stake(args):
    code, detail = withdraw_stake(args.dir, args.key, args.amount,
                                  fee_qsc=args.fee, rpc=rpc_for(args))
    print('push: %s (%s)' % (code, detail))
    return 0 if code in OK_CODES else 1


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest='command', required=True)

    init = subs.add_parser('init', help='create keys, genesis and config')
    init.add_argument('--dir', required=True)
    init.add_argument('--bond', type=float, default=1_000.0,
                      help='validator bond in QSC (at least 1000)')
    init.add_argument('--block-interval', type=int, default=3,
                      help='seconds between blocks (default: 3)')
    init.add_argument('--base-port', type=int, default=19001,
                      help='P2P port; the gRPC API uses base+8 (default: 19001)')
    init.add_argument('--force', action='store_true')
    init.set_defaults(func=cmd_init)

    run = subs.add_parser('run', help='run the node in the foreground')
    run.add_argument('--dir', required=True)
    run.add_argument('--mining', action='store_true', help='produce blocks')
    run.add_argument('--mining-address', default=None,
                     help='reward address (64-byte hex) instead of the validator')
    run.add_argument('--loglevel', default=None)
    run.set_defaults(func=cmd_run)

    keygen = subs.add_parser('keygen', help='create a signing key (staker account)')
    keygen.add_argument('--out', required=True, help='key file path (mode 0600)')
    keygen.add_argument('--key-id', default='account', help='label stored in the file')
    keygen.set_defaults(func=cmd_keygen)

    status_cmd = subs.add_parser('status', help='node height and finality')
    status_cmd.add_argument('--dir', default=None, help='devnet directory (for the port)')
    status_cmd.add_argument('--rpc', default=None)
    status_cmd.set_defaults(func=cmd_status)

    addr = subs.add_parser('addr', help='balance, stake and pending reward')
    addr.add_argument('--address', required=True, help='64-byte address hex')
    addr.add_argument('--dir', default=None)
    addr.add_argument('--rpc', default=None)
    addr.set_defaults(func=cmd_addr)

    tx_send = subs.add_parser('send', help='transfer QSC from a key file')
    tx_send.add_argument('--dir', required=True)
    tx_send.add_argument('--key', required=True)
    tx_send.add_argument('--to', required=True, help='destination address hex')
    tx_send.add_argument('--amount', type=float, required=True, help='QSC')
    tx_send.add_argument('--fee', type=float, default=0.0, help='QSC')
    tx_send.add_argument('--rpc', default=None)
    tx_send.set_defaults(func=cmd_send)

    wallet_tx = subs.add_parser('wallet-send', help='transfer QSC from a wallet')
    wallet_tx.add_argument('--dir', required=True)
    wallet_tx.add_argument('--wallet-dir', required=True,
                           help='directory holding wallet.json')
    wallet_tx.add_argument('--to', required=True, help='destination address')
    wallet_tx.add_argument('--amount', type=float, required=True, help='QSC')
    wallet_tx.add_argument('--index', type=int, default=0, help='wallet address index')
    wallet_tx.add_argument('--fee', type=float, default=0.0, help='QSC')
    wallet_tx.add_argument('--rpc', default=None)
    wallet_tx.set_defaults(func=cmd_wallet_send)

    tx_delegate = subs.add_parser('delegate', help='delegate stake to a validator')
    tx_delegate.add_argument('--dir', required=True)
    tx_delegate.add_argument('--key', required=True)
    tx_delegate.add_argument('--validator', default=None,
                             help='validator address hex (default: devnet validator)')
    tx_delegate.add_argument('--amount', type=float, required=True, help='QSC')
    tx_delegate.add_argument('--fee', type=float, default=0.0, help='QSC')
    tx_delegate.add_argument('--rpc', default=None)
    tx_delegate.set_defaults(func=cmd_delegate)

    tx_undelegate = subs.add_parser('undelegate', help='take delegated stake back')
    tx_undelegate.add_argument('--dir', required=True)
    tx_undelegate.add_argument('--key', required=True)
    tx_undelegate.add_argument('--validator', default=None,
                               help='validator address hex (default: devnet validator)')
    tx_undelegate.add_argument('--amount', type=float, required=True, help='QSC')
    tx_undelegate.add_argument('--fee', type=float, default=0.0, help='QSC')
    tx_undelegate.add_argument('--rpc', default=None)
    tx_undelegate.set_defaults(func=cmd_undelegate)

    tx_withdraw = subs.add_parser('withdraw-stake',
                                  help='move matured unbonding stake to balance')
    tx_withdraw.add_argument('--dir', required=True)
    tx_withdraw.add_argument('--key', required=True)
    tx_withdraw.add_argument('--amount', type=float, required=True, help='QSC')
    tx_withdraw.add_argument('--fee', type=float, default=0.0, help='QSC')
    tx_withdraw.add_argument('--rpc', default=None)
    tx_withdraw.set_defaults(func=cmd_withdraw_stake)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
