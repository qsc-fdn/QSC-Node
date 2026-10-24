# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Regenerate the genesis block with stateless SLH-DSA keys (critical tier).

The genesis transfer is re-signed by a fresh SLH-DSA master key, the premine
recipients and the coinbase address are fresh SLH-DSA keys, and the block
header hash is recomputed. The new secret keys are written OUTSIDE the
repository (default ~/.qsc/genesis_keys.json, mode 0600) - it is the
operator's responsibility to back them up.

Usage:
    PYTHONPATH=src python tools/create_genesis.py                    # mainnet
    PYTHONPATH=src python tools/create_genesis.py --dry-run          # preview
    PYTHONPATH=src python tools/create_genesis.py --network testnet  # testnet
"""
import argparse
import base64
import json
import os
import re
import stat

import simplejson
import yaml
from google.protobuf.json_format import MessageToJson

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_GENESIS = os.path.join(REPO_ROOT, 'src', 'qsc', 'core', 'genesis.yml')
TEST_GENESIS = os.path.join(REPO_ROOT, 'tests', 'data', 'core', 'genesis.yml')
TESTNET_GENESIS = os.path.join(REPO_ROOT, 'src', 'qsc', 'network', 'testnet', 'genesis.yml')
CONFIG_PY = os.path.join(REPO_ROOT, 'src', 'qsc', 'core', 'config.py')
DEFAULT_KEYS_PATH = os.path.expanduser(os.path.join('~', '.qsc', 'genesis_keys.json'))
DEFAULT_TESTNET_KEYS_PATH = os.path.expanduser(os.path.join('~', '.qsc', 'testnet_genesis_keys.json'))


def _load_existing_genesis():
    with open(MAIN_GENESIS) as f:
        return yaml.safe_load(f)


def _key_record(key):
    return {
        'scheme': key.hash_function,
        'qaddress': key.qaddress,
        'pk': key.pk.hex(),
        'sk': key.sk.hex(),
    }


def _dump_keys(master, coinbase, recipients, amounts, path):
    payload = {
        'scheme': coinbase.hash_function,
        'warning': 'GENESIS SECRET KEYS - never commit or share.',
        'master': _key_record(master) if master is not None else None,
        'coinbase': _key_record(coinbase),
        'premine': [dict(_key_record(k), amount=amount)
                    for k, amount in zip(recipients, amounts)],
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w') as f:
        json.dump(payload, f, indent=2)
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp_path, path)


def _write_yaml(path, block):
    data = simplejson.loads(MessageToJson(block.pbdata))
    with open(path, 'w') as f:
        yaml.safe_dump(data, f, sort_keys=False)


def _build_block(prev_headerhash, timestamp, transactions, coinbase_address, supplied_coins=None):
    previous = config.dev.supplied_coins
    if supplied_coins is not None:
        config.dev.supplied_coins = supplied_coins
    try:
        return Block.create(config.dev,
                            block_number=0,
                            prev_headerhash=prev_headerhash,
                            prev_timestamp=timestamp,
                            transactions=transactions,
                            miner_address=coinbase_address,
                            seed_height=None,
                            seed_hash=None)
    finally:
        config.dev.supplied_coins = previous


def _set_genesis_balance(block, genesis_balances):
    block._data.ClearField('genesis_balance')
    for balance in genesis_balances:
        entry = block._data.genesis_balance.add()
        entry.address = base64.b64decode(balance['address'])
        entry.balance = int(balance['balance'])


def _update_config_hash(header_hash: bytes):
    new_b64 = base64.b64encode(header_hash).decode()
    with open(CONFIG_PY) as f:
        source = f.read()
    pattern = re.compile(r'^base64_string = ".*?" # NOTE: needs change if genesis\.yml changed!$',
                         re.MULTILINE)
    replacement = 'base64_string = "%s" # NOTE: needs change if genesis.yml changed!' % new_b64
    updated, count = pattern.subn(replacement, source)
    if count != 1:
        raise RuntimeError('Could not find the genesis base64_string in config.py')
    with open(CONFIG_PY, 'w') as f:
        f.write(updated)
    return new_b64


def _regenerate_testnet(args):
    with open(TESTNET_GENESIS) as f:
        existing = yaml.safe_load(f)

    # Testnet follows the daily default (ML-DSA-44 unless configured otherwise).
    scheme = getattr(config.user, 'daily_signature_scheme', slhdsa.DAILY_SCHEME)
    if scheme not in slhdsa.SCHEMES:
        raise SystemExit('Testnet genesis requires a stateless daily scheme, got: %s' % scheme)
    coinbase = slhdsa.KeyPair.generate(scheme)
    amount = int(existing['transactions'][0]['coinbase']['amount'])
    prev_headerhash = base64.b64decode(existing['header']['hashHeaderPrev'])
    timestamp = int(existing['header']['timestampSeconds'])

    block = _build_block(prev_headerhash, timestamp, [], coinbase.address, supplied_coins=amount)
    _set_genesis_balance(block, existing['genesisBalance'])

    print('network:     testnet')
    print('scheme:      ', coinbase.hash_function)
    print('coinbase:    ', coinbase.qaddress)
    print('genesis hash:', base64.b64encode(block.headerhash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_yaml(TESTNET_GENESIS, block)
    _dump_keys(None, coinbase, [], [], args.keys_path)
    print('wrote:       ', TESTNET_GENESIS)
    print('keys:        ', args.keys_path)


def main():
    parser = argparse.ArgumentParser(description='Regenerate a QSC genesis block with SLH-DSA keys.')
    parser.add_argument('--network', choices=['mainnet', 'testnet'], default='mainnet')
    parser.add_argument('--keys-path', default=None,
                        help='where to store the new secret keys (default: ~/.qsc/<network>_genesis_keys.json)')
    parser.add_argument('--force', action='store_true',
                        help='overwrite an existing keys file')
    parser.add_argument('--dry-run', action='store_true',
                        help='build and print, but do not write anything')
    args = parser.parse_args()

    if args.keys_path is None:
        args.keys_path = DEFAULT_KEYS_PATH if args.network == 'mainnet' else DEFAULT_TESTNET_KEYS_PATH

    if os.path.exists(args.keys_path) and not args.force and not args.dry_run:
        raise SystemExit('Refusing to overwrite existing keys: %s (use --force)' % args.keys_path)

    if args.network == 'testnet':
        _regenerate_testnet(args)
        return

    existing = _load_existing_genesis()
    amounts = [int(a) for a in existing['transactions'][1]['transfer']['amounts']]
    genesis_balances = existing['genesisBalance']
    if len(genesis_balances) != 1:
        raise SystemExit('Unexpected genesisBalance layout: %d entries' % len(genesis_balances))

    master = slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME)
    coinbase = slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME)
    recipients = [slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME) for _ in amounts]

    transfer_tx = TransferTransaction.create(addrs_to=[k.address for k in recipients],
                                             amounts=amounts,
                                             message_data=None,
                                             fee=0,
                                             xmss_pk=master.pk)
    transfer_tx.sign(master)

    block = _build_block(config.user.genesis_prev_headerhash,
                         config.user.genesis_timestamp,
                         [transfer_tx],
                         coinbase.address)
    _set_genesis_balance(block, genesis_balances)

    header_hash = block.headerhash
    print('scheme:      ', slhdsa.CRITICAL_SCHEME)
    print('master:      ', master.qaddress)
    print('coinbase:    ', coinbase.qaddress)
    for key, amount in zip(recipients, amounts):
        print('premine:     ', key.qaddress, amount)
    print('genesis hash:', base64.b64encode(header_hash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_yaml(MAIN_GENESIS, block)
    _write_yaml(TEST_GENESIS, block)
    new_b64 = _update_config_hash(header_hash)
    _dump_keys(master, coinbase, recipients, amounts, args.keys_path)
    print('wrote:       ', MAIN_GENESIS)
    print('wrote:       ', TEST_GENESIS)
    print('updated:     ', CONFIG_PY, '(base64_string = %s)' % new_b64)
    print('keys:        ', args.keys_path)


if __name__ == '__main__':
    main()
