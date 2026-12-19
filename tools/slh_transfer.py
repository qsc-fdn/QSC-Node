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
import base64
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


def _check_dashboard_url(base):
    from urllib.parse import urlparse
    parsed = urlparse(base)
    if parsed.scheme != 'https' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        raise SystemExit('HTTPS is required for a remote dashboard')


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



def _parse_prepared_transaction(prep):
    """Decode the dashboard-prepared tx and compute its signable hash locally."""
    from google.protobuf.json_format import Parse
    from qsc.generated import qsc_pb2
    from qsc.core.txs.Transaction import Transaction
    raw = prep.get('tx')
    if isinstance(raw, dict):
        pb = qsc_pb2.Transaction()
        Parse(json.dumps(raw), pb)
        return Transaction.from_pbdata(pb)
    if isinstance(raw, str):
        text = raw.strip()
        try:
            data = bytes.fromhex(text)
        except ValueError:
            try:
                data = base64.b64decode(text, validate=True)
            except Exception:
                data = json.dumps(raw).encode('utf-8')
        pb = qsc_pb2.Transaction()
        pb.ParseFromString(data)
        return Transaction.from_pbdata(pb)
    raise SystemExit('prepared transaction is missing or malformed')


def _as_address(value):
    from qsc.crypto.qrllib_compat import hstr2bin
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    text = str(value)
    try:
        if text.startswith('Q'):
            return bytes(hstr2bin(text[1:]))
        return bytes.fromhex(text)
    except Exception:
        raise SystemExit('invalid address value in prepared transaction binding')


def _local_transfer_digest(tx, to_address: str, amount: int, fee: int, pk_hex: str,
                           expected_hash: str = '', expected_from=None,
                           expected_nonce=None, expected_version=None,
                           expected_scheme=None, expected_ots_key=None,
                           expected_master_addr=None):
    """Verify the prepared tx matches the request and return its local digest."""
    from qsc.crypto.qrllib_compat import hstr2bin
    from qsc.crypto.misc import address_from_pk
    from qsc.crypto.slhdsa import scheme_from_public_key, scheme_id
    from qsc.core import chainid, pos
    if tx.type != 'transfer':
        raise SystemExit('prepared transaction is not a transfer')
    expected_to = bytes(hstr2bin(to_address[1:])) if to_address.startswith('Q') else bytes.fromhex(to_address)
    if [bytes(a) for a in tx.addrs_to] != [expected_to]:
        raise SystemExit('prepared transaction recipient does not match --to')
    if [int(a) for a in tx.amounts] != [int(amount)]:
        raise SystemExit('prepared transaction amount does not match --amount')
    # The fee is user-authorised data: an increase is a drain to the proposer.
    if int(tx.fee) != int(fee):
        raise SystemExit('prepared transaction fee does not match --fee')
    if bytes(tx.PK).hex().lower() != pk_hex.lower():
        raise SystemExit('prepared transaction public key does not match wallet')
    sender_from_pk = bytes(address_from_pk(bytes(tx.PK)))
    expected_sender = _as_address(expected_from) if expected_from is not None else sender_from_pk
    if expected_sender != sender_from_pk:
        if bytes(tx.addr_from) != expected_sender:
            raise SystemExit('prepared transaction sender does not match the wallet')
    # A direct wallet transfer must not name a different master account.
    if bytes(tx.master_addr):
        if bytes(tx.master_addr) not in (sender_from_pk, expected_sender):
            raise SystemExit('prepared transaction master address does not match the wallet')
    if expected_master_addr is not None:
        if bytes(tx.master_addr) != (_as_address(expected_master_addr) or b''):
            raise SystemExit('prepared transaction master address does not match the request')
    if expected_nonce is not None:
        if int(tx.nonce) != int(expected_nonce):
            raise SystemExit('prepared transaction nonce does not match the request')
    elif int(tx.nonce) <= 0:
        raise SystemExit('prepared transaction nonce is missing or zero')
    allowed_versions = (1, 2)
    if expected_version is not None:
        if int(tx.version) != int(expected_version):
            raise SystemExit('prepared transaction version does not match the request')
    elif int(tx.version) not in allowed_versions:
        raise SystemExit('prepared transaction version is not supported')
    pk_scheme = scheme_from_public_key(bytes(tx.PK))
    expected_scheme_id = scheme_id(pk_scheme) if pk_scheme else None
    if expected_scheme:
        from qsc.crypto.slhdsa import scheme_from_id
        request_scheme = (scheme_from_id(int(expected_scheme))
                          if isinstance(expected_scheme, int) or str(expected_scheme).isdigit()
                          else str(expected_scheme))
        if request_scheme != pk_scheme:
            raise SystemExit('prepared transaction signature scheme does not match the request')
    if int(tx.signature_scheme) not in (0, expected_scheme_id):
        raise SystemExit('prepared transaction signature scheme does not match the wallet key')
    if expected_ots_key is not None and int(expected_ots_key) != 0:
        if tx.ots_key is None or int(tx.ots_key) != int(expected_ots_key):
            raise SystemExit('prepared transaction OTS key does not match the request')
    # Compute the signable digest from the parsed tx. Never trust the
    # dashboard-supplied hash as the message to sign.
    height = (int(pos.KECCAK512_ACTIVATION_HEIGHT) if int(getattr(tx, 'version', 1)) >= 2 else 0)
    candidates = []
    for candidate_height in (height, chainid.next_block_height()):
        try:
            cid = chainid.signing_chain_id(candidate_height)
        except Exception:
            continue
        if cid not in candidates:
            candidates.append(cid)
    try:
        legacy = chainid.legacy_chain_id()
        if legacy not in candidates:
            candidates.append(legacy)
    except Exception:
        pass
    digests = []
    for cid in candidates:
        digest = tx.get_signable_hash(cid)
        digests.append(digest)
    if expected_hash:
        expected = expected_hash.lower()
        for digest in digests:
            if digest.hex() == expected:
                return digest
    return digests[0]


def main():
    ap = argparse.ArgumentParser(description='Sign and submit a QSC transfer locally.')
    ap.add_argument('--wallet', required=True, help='wallet.json path')
    ap.add_argument('--from', dest='from_addr', help='source address (needed if several)')
    ap.add_argument('--to', required=True, help='recipient Q address')
    ap.add_argument('--amount', required=True, help='amount in QSC')
    ap.add_argument('--fee', default='0', help='fee in QSC (the prepared transaction must match it)')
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
    _check_dashboard_url(base)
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

        tx = _parse_prepared_transaction(prep)
        message = _local_transfer_digest(
            tx, args.to, amount, fee, pk_hex, prep.get('hash', ''),
            expected_from=address,
            expected_nonce=prep.get('nonce'),
            expected_version=prep.get('version'),
            expected_scheme=prep.get('signature_scheme', prep.get('scheme')),
            expected_ots_key=prep.get('ots_key'),
            expected_master_addr=prep.get('master_addr'))
        print('Prepared fee:', int(tx.fee), 'atomic units')
        signature = SCHEMES[scheme].sign(sk, message)
        if not verify(pk, message, signature):
            raise SystemExit('local signature verification failed')

        status, result = post(base + '/api/transfer/submit', {
            'tx': prep['tx'], 'signature': signature.hex(),
        })
        if status == 200 and not result.get('error'):
            print('Fee used:', int(tx.fee), 'atomic units')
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
