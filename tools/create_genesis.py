# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Regenerate the genesis block with stateless SLH-DSA keys (critical tier).

Mainnet: a fresh treasury key receives the 40M genesis coinbase and sends 30M
to 10 founder keys (3M each); the treasury keeps 10M. The remaining 60M is the
miner emission pool, represented by the 100M max-supply account. Testnet uses
the daily ML-DSA-44 treasury key and no founder transfer.

Secret keys are written OUTSIDE the repository, one file per key (mode 0600) in
a directory beside the key file (default ~/.qsc/genesis_keys.json.d/). The key
file itself carries public material only: a single file holding every premine
key turns one theft, or one leaked backup, into the whole premine.

Usage:
    PYTHONPATH=src python tools/create_genesis.py                    # mainnet
    PYTHONPATH=src python tools/create_genesis.py --dry-run          # preview
    PYTHONPATH=src python tools/create_genesis.py --network testnet  # testnet
    PYTHONPATH=src python tools/create_genesis.py \
        --founders-file founders.txt --treasury-key treasury.json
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

from qsc.core import chainid, config
from qsc.core.Block import Block
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.genesis_allocation import (GenesisAllocationError, load_founders,
                                         load_treasury_key)
from qsc.core.genesis_state import (compute_genesis_state_root,
                                    validate_genesis_transactions)
from qsc.core.misc.helper import parse_qaddress
from qsc.crypto import slhdsa

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_GENESIS = os.path.join(REPO_ROOT, 'src', 'qsc', 'core', 'genesis.pb')
TEST_GENESIS = os.path.join(REPO_ROOT, 'tests', 'data', 'core', 'genesis.yml')
TESTNET_GENESIS = os.path.join(REPO_ROOT, 'src', 'qsc', 'network', 'testnet', 'genesis.yml')
CONFIG_PY = os.path.join(REPO_ROOT, 'src', 'qsc', 'core', 'config.py')
DEFAULT_KEYS_PATH = os.path.expanduser(os.path.join('~', '.qsc', 'genesis_keys.json'))
DEFAULT_TESTNET_KEYS_PATH = os.path.expanduser(os.path.join('~', '.qsc', 'testnet_genesis_keys.json'))


def _write_key_file(path, key_id, key, amount=None):
    """Write one secret key, 0600, so no file has to hold the whole premine."""
    payload = {'key_id': key_id,
               'algorithm': key.hash_function,
               'public_key': key.pk.hex(),
               'secret_key': key.sk.hex()}
    if amount is not None:
        payload['amount'] = amount
    tmp_path = path + '.tmp'
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(payload, f, indent=2)
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp_path, path)


def _dump_keys(treasury, founders, path, treasury_imported=False, founders_imported=False):
    """Public key file plus one 0600 file per secret key; returns that directory."""
    supplied = int(config.dev.supplied_coins)
    founders_total = sum(founder['amount'] for founder in founders)
    treasury_record = {'scheme': treasury.hash_function,
                       'qaddress': treasury.qaddress,
                       'pk': treasury.pk.hex()}
    if treasury_imported:
        treasury_record['imported'] = True
    secrets = [] if treasury_imported else [('treasury', treasury, None)]

    founder_records = []
    for index, founder in enumerate(founders, 1):
        record = {'qaddress': founder['qaddress'], 'amount': founder['amount']}
        if founder.get('pk') is not None:
            record['pk'] = founder['pk'].hex()
        if founders_imported:
            record['imported'] = True
        else:
            record['scheme'] = founder['key'].hash_function
            secrets.append(('founder-%02d' % index, founder['key'], founder['amount']))
        founder_records.append(record)

    payload = {
        'scheme': treasury.hash_function,
        'warning': ('Public material only. Secret keys are written one per file, '
                    'mode 0600, into %s.d/ - never into this file.' % path),
        'treasury': treasury_record,
        'founders': founder_records,
        'allocation': {
            'max_supply_qrl': str(int(config.dev.max_coin_supply)),
            'genesis_qrl': str(supplied // 10 ** 9),
            'founders_qrl': str(founders_total // 10 ** 9),
            'treasury_qrl': str((supplied - founders_total) // 10 ** 9),
            'emission_qrl': str(int(config.dev.coin_remaining_at_genesis)),
        },
    }
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w') as f:
        json.dump(payload, f, indent=2)
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp_path, path)

    secrets_dir = path + '.d'
    if secrets:
        os.makedirs(secrets_dir, mode=0o700, exist_ok=True)
        os.chmod(secrets_dir, stat.S_IRWXU)
        for key_id, key, amount in secrets:
            _write_key_file(os.path.join(secrets_dir, key_id + '.json'), key_id, key, amount)
        return secrets_dir
    return None


def _write_yaml(path, block):
    data = simplejson.loads(MessageToJson(block.pbdata))
    with open(path, 'w') as f:
        yaml.safe_dump(data, f, sort_keys=False)


def _write_pb(path, block):
    """Write the serialized block: the packaged mainnet genesis is not YAML."""
    with open(path, 'wb') as f:
        f.write(block.pbdata.SerializeToString(deterministic=True))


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


def _add_staked_accounts(block, stake_entries):
    """Add genesis accounts that are funded and pre-staked (two-mode PoS).

    Their balances and stakes are debited from the max-supply account, so the
    total allocation stays equal to max_coin_supply.
    """
    extra = 0
    for entry in (stake_entries or []):
        address = entry.get('address') or entry.get('qaddress')
        if isinstance(address, str):
            address = parse_qaddress(address)
        balance = int(entry.get('balance', 0))
        staked = int(entry.get('staked_balance', 0))
        if balance < 0 or staked < 0:
            raise SystemExit('genesis stake entries must not be negative')
        extra += balance + staked
        g = block._data.genesis_balance.add()
        g.address = bytes(address)
        g.balance = balance
        g.staked_balance = staked
    if extra:
        zero = block._data.genesis_balance[0]
        if bytes(zero.address) != b'\x00' * 32 or int(zero.balance) < extra:
            raise SystemExit('genesis stakes exceed the max-supply account')
        zero.balance = int(zero.balance) - extra
    total = sum(int(e.balance) + int(e.staked_balance)
                for e in block._data.genesis_balance)
    cap = int(config.dev.max_coin_supply * config.dev.shor_per_quanta)
    if total > cap:
        raise SystemExit('genesis allocation exceeds max_coin_supply')


def _load_stake_file(path):
    if not path:
        return []
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise SystemExit('--stake-file must contain a JSON list')
    return data


def _load_validators_file(path):
    if not path:
        return []
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise SystemExit('--validators-file must contain a JSON list')
    return data


def _update_config_hash(header_hash: bytes):
    new_b64 = base64.b64encode(header_hash).decode()
    with open(CONFIG_PY) as f:
        source = f.read()
        pattern = re.compile(
        r'^base64_string = ".*?" # NOTE: needs change if genesis\.pb changed!$',
        re.MULTILINE)
    replacement = 'base64_string = "%s" # NOTE: needs change if genesis.pb changed!' % new_b64
    updated, count = pattern.subn(replacement, source)
    if count != 1:
        raise RuntimeError('Could not find the genesis base64_string in config.py')
    with open(CONFIG_PY, 'w') as f:
        f.write(updated)
    return new_b64


def _update_testnet_config_hash(header_hash: bytes):
    new_b64 = base64.b64encode(header_hash).decode()
    with open(CONFIG_PY) as f:
        source = f.read()
    pattern = re.compile(
        r'^testnet_base64_string = ".*?" # NOTE: needs change if testnet genesis\.yml changed!$',
        re.MULTILINE)
    replacement = ('testnet_base64_string = "%s" '
                   '# NOTE: needs change if testnet genesis.yml changed!' % new_b64)
    updated, count = pattern.subn(replacement, source)
    if count != 1:
        raise RuntimeError('Could not find the testnet genesis base64_string in config.py')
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
    if args.founders_file:
        raise SystemExit('--founders-file is only supported for mainnet')
    if args.treasury_key:
        try:
            treasury = load_treasury_key(args.treasury_key, allowed_schemes=(scheme,))
        except GenesisAllocationError as exc:
            raise SystemExit(str(exc))
        treasury_imported = True
    else:
        treasury = slhdsa.KeyPair.generate(scheme)
        treasury_imported = False
    prev_headerhash = base64.b64decode(existing['header']['hashHeaderPrev'])
    timestamp = int(existing['header']['timestampSeconds'])

    block = _build_block(prev_headerhash, timestamp, [], treasury.address)
    _set_max_supply_account(block, int(config.dev.max_coin_supply * config.dev.shor_per_quanta))
    _add_staked_accounts(block, _load_stake_file(args.stake_file))
    # The committed genesis state root includes the seeded validator registry, so
    # the genesis tool must seed the same ``pos_validators`` the nodes will use.
    config.user.pos_validators = _load_validators_file(args.validators_file)
    block.set_state_root(config.dev, compute_genesis_state_root(block))

    print('network:     testnet')
    print('scheme:      ', treasury.hash_function)
    print('treasury:    ', treasury.qaddress, '(imported)' if treasury_imported else '')
    print('genesis hash:', base64.b64encode(block.headerhash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_yaml(TESTNET_GENESIS, block)
    new_b64 = _update_testnet_config_hash(block.headerhash)
    secrets_dir = _dump_keys(treasury, [], args.keys_path, treasury_imported=treasury_imported)
    print('wrote:       ', TESTNET_GENESIS)
    print('updated:     ', CONFIG_PY, '(testnet_base64_string = %s)' % new_b64)
    print('keys:        ', args.keys_path)
    if secrets_dir:
        print('secrets:     ', secrets_dir, '(one file per key, mode 0600)')


def main():
    parser = argparse.ArgumentParser(description='Regenerate a QSC genesis block with SLH-DSA keys.')
    parser.add_argument('--network', choices=['mainnet', 'testnet'], default='mainnet')
    parser.add_argument('--founders-file', default=None,
                        help='Founder addresses/public keys (mainnet); one per line or JSON')
    parser.add_argument('--founders-count', type=int, default=10,
                        help='Expected number of founders (default: 10)')
    parser.add_argument('--treasury-key', default=None,
                        help='Key file for the treasury (it signs the founders transfer)')
    parser.add_argument('--keys-path', default=None,
                        help='where to store the new secret keys (default: ~/.qsc/<network>_genesis_keys.json)')
    parser.add_argument('--stake-file', default=None,
                        help='JSON list of {qaddress/address, balance, staked_balance} to pre-stake at genesis')
    parser.add_argument('--validators-file', default=None,
                        help='JSON list of {key_id, algorithm, public_key} to seed the on-chain registry')
    parser.add_argument('--force', action='store_true',
                        help='overwrite an existing keys file')
    parser.add_argument('--dry-run', action='store_true',
                        help='build and print, but do not write anything')
    args = parser.parse_args()

    if args.keys_path is None:
        args.keys_path = DEFAULT_KEYS_PATH if args.network == 'mainnet' else DEFAULT_TESTNET_KEYS_PATH
    args.keys_path = os.path.abspath(os.path.expanduser(args.keys_path))

    if (os.path.exists(args.keys_path) or os.path.exists(args.keys_path + '.d')) \
            and not args.force and not args.dry_run:
        raise SystemExit('Refusing to overwrite existing keys: %s (use --force)' % args.keys_path)

    if args.network == 'testnet':
        _regenerate_testnet(args)
        return

    supplied = int(config.dev.supplied_coins)
    founders_total = supplied * 3 // 4
    if args.founders_file:
        try:
            founders = load_founders(args.founders_file, founders_total, args.founders_count)
        except (GenesisAllocationError, OSError, ValueError) as exc:
            raise SystemExit(str(exc))
        founders_imported = True
    else:
        if args.founders_count <= 0 or founders_total % args.founders_count != 0:
            raise SystemExit('founder total does not divide evenly over %d founders' %
                             args.founders_count)
        founders = []
        for _ in range(args.founders_count):
            key = slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME)
            founders.append({'address': key.address,
                             'qaddress': key.qaddress,
                             'pk': key.pk,
                             'amount': founders_total // args.founders_count,
                             'key': key})
        founders_imported = False

    if args.treasury_key:
        try:
            treasury = load_treasury_key(args.treasury_key,
                                         allowed_schemes=(slhdsa.CRITICAL_SCHEME,))
        except (GenesisAllocationError, OSError, ValueError) as exc:
            raise SystemExit(str(exc))
        treasury_imported = True
    else:
        treasury = slhdsa.KeyPair.generate(slhdsa.CRITICAL_SCHEME)
        treasury_imported = False

    if treasury.address in {founder['address'] for founder in founders}:
        raise SystemExit('the treasury must not be one of the founder addresses')

    transfer_tx = TransferTransaction.create(addrs_to=[founder['address'] for founder in founders],
                                             amounts=[founder['amount'] for founder in founders],
                                             message_data=None,
                                             fee=0,
                                             public_key=treasury.pk)
    stake_entries = _load_stake_file(args.stake_file)
    # The committed genesis state root includes the seeded validator registry,
    # so the genesis tool must seed the same ``pos_validators`` the nodes use.
    config.user.pos_validators = _load_validators_file(args.validators_file)

    def _assemble(tx):
        candidate = _build_block(config.user.genesis_prev_headerhash,
                                 config.user.genesis_timestamp,
                                 [tx], treasury.address)
        _set_max_supply_account(candidate,
                                int(config.dev.max_coin_supply * config.dev.shor_per_quanta))
        _add_staked_accounts(candidate, stake_entries)
        return candidate

    # The genesis signature binds the state root (not the genesis header hash,
    # which would depend on the signature), so compute the root first, sign,
    # and then rebuild the block with the signed transfer.
    block = _assemble(transfer_tx)
    block.set_state_root(config.dev, compute_genesis_state_root(block))
    transfer_tx.sign(treasury, height=0,
                     chain_id=chainid.genesis_transfer_chain_id(block))
    block = _assemble(transfer_tx)
    block.set_state_root(config.dev, compute_genesis_state_root(block))
    if not validate_genesis_transactions(block):
        raise SystemExit('the genesis transfer failed validation')

    header_hash = block.headerhash
    print('scheme:      ', slhdsa.CRITICAL_SCHEME)
    print('treasury:    ', treasury.qaddress,
          ('(imported) ' if treasury_imported else '') +
          '(holds %s QSC after the premine transfer)' %
          ((supplied - founders_total) // 10 ** 9))
    for founder in founders:
        print('founder:     ', founder['qaddress'], founder['amount'] // 10 ** 9, 'QSC',
              '(imported)' if founders_imported else '')
    print('emission:    ', config.dev.coin_remaining_at_genesis, 'QSC to miners over %s years' %
          config.dev.complete_emission_time_span_in_years)
    print('genesis hash:', base64.b64encode(header_hash).decode())

    if args.dry_run:
        print('dry run: nothing written')
        return

    _write_pb(MAIN_GENESIS, block)
    _write_yaml(TEST_GENESIS, block)
    new_b64 = _update_config_hash(header_hash)
    secrets_dir = _dump_keys(treasury, founders, args.keys_path,
                             treasury_imported=treasury_imported,
                             founders_imported=founders_imported)
    print('wrote:       ', MAIN_GENESIS)
    print('wrote:       ', TEST_GENESIS)
    print('updated:     ', CONFIG_PY, '(base64_string = %s)' % new_b64)
    print('keys:        ', args.keys_path)
    if secrets_dir:
        print('secrets:     ', secrets_dir, '(one file per key, mode 0600)')


if __name__ == '__main__':
    main()
