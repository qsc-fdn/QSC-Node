#!/usr/bin/env python3
"""Sign and submit a QSC transfer from a wallet file.

The private key never leaves this machine: only the public key, the unsigned
transaction and the signature are sent to the dashboard. Use this for SLH-DSA
wallets, which cannot be signed in the browser (the node verifies SPHINCS+
SHA2-256s simple while the browser signer is FIPS-205 SLH-DSA).

Example:
  python tools/slh_transfer.py --wallet ~/wallet.json \
      --to Qrecipient... --amount 0.5 \
      --dashboard http://$QSC_ORACLE_HOST:8080
"""
import argparse
import getpass
import json
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from qsc.crypto.AESHelper import AESHelper
from qsc.crypto.slhdsa import SCHEMES, verify

ATOMIC = Decimal(10) ** 9
SIG_SCHEME = {2: 'slh_dsa_sha2_256s', 3: 'ml_dsa_44', 4: 'ml_dsa_65', 5: 'ml_dsa_87'}
PK_SCHEME = {64: 'slh_dsa_sha2_256s', 1312: 'ml_dsa_44', 1952: 'ml_dsa_65', 2592: 'ml_dsa_87'}


def scheme_of(item):
    pk = str(item.get('pk') or '').replace('0x', '')
    if len(pk) % 2 == 0 and (len(pk) // 2) in PK_SCHEME:
        return PK_SCHEME[len(pk) // 2]
    st = item.get('signatureType')
    if st in SIG_SCHEME:
        return SIG_SCHEME[st]
    return item.get('hashFunction') or item.get('hash_function') or ''


def post(url, payload):
    body = json.dumps(payload).encode('utf-8')
    req = request.Request(url, data=body, method='POST',
                          headers={'Content-Type': 'application/json'})
    try:
        with request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except error.HTTPError as exc:
        raw = exc.read().decode('utf-8', errors='replace')
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {'error': raw or str(exc)}


def wallet_items(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get('addresses'), list):
        return data['addresses']
    if isinstance(data, dict) and (data.get('address') or data.get('qaddress')):
        return [data]
    return []


def pick_item(data, address):
    items = wallet_items(data)
    if not items:
        raise SystemExit('wallet file has no addresses')
    if address:
        for item in items:
            if address in (item.get('address'), item.get('qaddress')):
                return item
        raise SystemExit('address %s not found in wallet' % address)
    if len(items) == 1:
        return items[0]
    raise SystemExit('wallet has multiple addresses; pass --from')


def secret_hex(data, item, passphrase):
    payload = item.get('hexseed') or ''
    if not payload:
        raise SystemExit('wallet entry has no secret key (hexseed)')
    encrypted = bool(data.get('encrypted')) if isinstance(data, dict) else False
    if not encrypted:
        return payload
    if passphrase is None:
        passphrase = getpass.getpass('Wallet passphrase: ')
    try:
        return AESHelper(passphrase).decrypt(payload).decode('utf-8')
    except Exception as exc:
        raise SystemExit('could not decrypt wallet: %s' % exc)


def qsc_to_atomic(value, label):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise SystemExit('%s is not a number' % label)
    if amount < 0:
        raise SystemExit('%s must be >= 0' % label)
    atomic = amount * ATOMIC
    if atomic != atomic.to_integral_value():
        raise SystemExit('%s has more than 9 decimal places' % label)
    return int(atomic)


def main():
    ap = argparse.ArgumentParser(description='Sign and submit a QSC transfer locally.')
    ap.add_argument('--wallet', required=True, help='wallet.json path')
    ap.add_argument('--from', dest='from_addr', help='source address (needed if several)')
    ap.add_argument('--to', required=True, help='recipient Q address')
    ap.add_argument('--amount', required=True, help='amount in QSC')
    ap.add_argument('--fee', default='0', help='fee in QSC (default 0; network minimum applied)')
    ap.add_argument('--dashboard', default='http://127.0.0.1:8080', help='explorer base URL')
    ap.add_argument('--passphrase', help='wallet passphrase (prompted if omitted)')
    args = ap.parse_args()

    path = Path(args.wallet).expanduser()
    try:
        data = json.loads(path.read_text())
    except Exception as exc:
        raise SystemExit('could not read wallet: %s' % exc)

    item = pick_item(data, args.from_addr)
    address = item.get('address') or item.get('qaddress')
    scheme = scheme_of(item)
    if scheme not in SCHEMES:
        raise SystemExit('unsupported signature scheme: %r' % scheme)
    pk_hex = item.get('pk') or ''
    if not pk_hex:
        raise SystemExit('wallet entry has no public key')
    sk_hex = secret_hex(data, item, args.passphrase)

    try:
        pk = bytes.fromhex(pk_hex)
        sk = bytes.fromhex(sk_hex)
    except ValueError:
        raise SystemExit('wallet key material is not valid hex')

    amount = qsc_to_atomic(args.amount, 'amount')
    fee = qsc_to_atomic(args.fee, 'fee')
    if amount <= 0:
        raise SystemExit('amount must be greater than 0')

    base = args.dashboard.rstrip('/')
    print('From   :', address)
    print('Scheme :', scheme)
    print('To     :', args.to)
    print('Amount :', args.amount, 'QSC')
    print('Fee    :', args.fee, 'QSC')
    print()

    for attempt in range(1, 4):
        status, prep = post(base + '/api/transfer/prepare', {
            'pk': pk_hex, 'from': address, 'to': args.to,
            'amount': amount, 'fee': fee,
        })
        if status != 200 or 'error' in prep:
            raise SystemExit('prepare failed: %s' % prep.get('error', prep))

        message = bytes.fromhex(prep['hash'])
        signature = SCHEMES[scheme].sign(sk, message)
        if not verify(pk, message, signature):
            raise SystemExit('local signature verification failed')

        status, result = post(base + '/api/transfer/submit', {
            'tx': prep['tx'], 'signature': signature.hex(),
        })
        if status == 200 and not result.get('error'):
            print('Fee used:', prep.get('fee', fee), 'atomic units')
            print('Submitted:', result.get('code'), result.get('description', ''))
            if result.get('txhash'):
                print('Tx hash :', result['txhash'])
            return

        reason = str(result.get('error') or result)
        if 'signature validation failed' in reason and attempt < 3:
            print('Chain height changed while signing; retrying (%d/3)...' % attempt)
            time.sleep(1.5)
            continue
        raise SystemExit('submit failed: %s' % reason)


if __name__ == '__main__':
    main()
