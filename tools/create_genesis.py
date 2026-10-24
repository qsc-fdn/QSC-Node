# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Regenerate the genesis block with stateless SLH-DSA keys (critical tier).

Mainnet: a fresh treasury key receives the 40M genesis coinbase and sends 30M
to 10 founder keys (3M each); the treasury keeps 10M. The remaining 60M is the
miner emission pool, represented by the 100M max-supply account. Testnet uses
the daily ML-DSA-44 treasury key and no founder transfer.

The secret keys are written OUTSIDE the repository (default
~/.qsc/genesis_keys.json, mode 0600) - it is the operator's responsibility to
back them up.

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


def _key_record(key):
    return {
        'scheme': key.hash_function,
        'qaddress': key.qaddress,
        'pk': key.pk.hex(),
        'sk': key.sk.hex(),
    }


def _dump_keys(treasury, founders, amounts, path):
    supplied = int(config.dev.supplied_coins)
    payload = {
        'scheme': treasury.hash_function,
        'warning': 'GENESIS SECRET KEYS - never commit or share.',
        'treasury': _key_record(treasury),
        'founders': [dict(_key_record(k), amount=amount)
                     for k, amount in zip(founders, amounts)],
        'allocation': {
            'max_supply_qrl': str(int(config.dev.max_coin_supply)),
            'genesis_qrl': str(supplied // 10 ** 9),
            'founders_qrl': str(sum(amounts) // 10 ** 9),
            'treasury_qrl': str((supplied - sum(amounts)) // 10 ** 9),
            'emission_qrl': str(int(config.dev.coin_remaining_at_genesis)),
        },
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


def _set_max_supply_account(block, total_shor):
    """The 32-byte zero account holds max supply; the genesis coinbase debits it."""
    block._data.ClearField('genesis_balance')
    entry = block._data.genesis_balance.add()
    entry.address = b'\x00' * 32
    entry.balance = int(total_shor)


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
    treasury = slhdsa.KeyPair.generate(scheme)
    prev_headerhash = base64.b64decode(existing['header']['hashHeaderPrev'])
    timestamp = int(existing['header']['timestampSeconds'])

    block = _build_block(prev_headerhash, timestamp, [], treasury.address)
    _set_max_supply_account(block, int(config.dev.max_coin_supply * config.dev.shor_per_quanta))

    print('network:     testnet')
    print('scheme:      ', treasury.hash_function)
    print('treasury:    ', treasury.qaddress)
    print('genesis hash:', base64.b64encode(block.headerhash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_yaml(TESTNET_GENESIS, block)
    _dump_keys(treasury, [], [], args.keys_path)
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

    supplied = int(config.dev.supplied_coins)
    founders_total = supplied * 3 // 4
    amounts = [founders_total // 10] * 10
    if sum(amounts) >= supplied:
        raise SystemExit('Premine must be smaller than the genesis allocation')

    treasury = slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME)
    founders = [slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME) for _ in amounts]

    transfer_tx = TransferTransaction.create(addrs_to=[k.address for k in founders],
                                             amounts=amounts,
                                             message_data=None,
                                             fee=0,
                                             xmss_pk=treasury.pk)
    transfer_tx.sign(treasury)

    block = _build_block(config.user.genesis_prev_headerhash,
                         config.user.genesis_timestamp,
                         [transfer_tx],
                         treasury.address)
    _set_max_supply_account(block, int(config.dev.max_coin_supply * config.dev.shor_per_quanta))

    header_hash = block.headerhash
    print('scheme:      ', slhdsa.CRITICAL_SCHEME)
    print('treasury:    ', treasury.qaddress,
          '(holds %s QRL after the premine transfer)' % ((supplied - sum(amounts)) // 10 ** 9))
    for key, amount in zip(founders, amounts):
        print('founder:     ', key.qaddress, amount // 10 ** 9, 'QRL')
    print('emission:    ', config.dev.coin_remaining_at_genesis, 'QRL to miners over %s years' %
          config.dev.complete_emission_time_span_in_years)
    print('genesis hash:', base64.b64encode(header_hash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_yaml(MAIN_GENESIS, block)
    _write_yaml(TEST_GENESIS, block)
    new_b64 = _update_config_hash(header_hash)
    _dump_keys(treasury, founders, amounts, args.keys_path)
    print('wrote:       ', MAIN_GENESIS)
    print('wrote:       ', TEST_GENESIS)
    print('updated:     ', CONFIG_PY, '(base64_string = %s)' % new_b64)
    print('keys:        ', args.keys_path)


if __name__ == '__main__':
    main()
